"""Lista de referência (empresas já atendidas/cotadas) e conciliação com a base da Receita (seção 6 do prompt).

Regras principais:
- o arquivo original nunca é alterado: o sistema trabalha sobre uma cópia em DATA_DIR/import/copias;
- o nome original é sempre preservado; a comparação usa um "núcleo" normalizado;
- nenhuma associação automática quando há mais de uma correspondência plausível;
- CNPJ válido da planilha confirma a linha direto (forma "cnpj_planilha") e vence decisões manuais anteriores;
- decisões manuais (escolha, CNPJ informado, "não é esta empresa") sobrevivem a reimportações nas linhas sem CNPJ;
- linha com alerta (CNPJ inválido, nome que não bate com o CNPJ, decisão substituída) ou pendente não tira a
  empresa da busca: ela aparece com a etiqueta "conferir" até alguém revisar.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import sqlite3
import time
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz

from espaco_alarcon.db import transacao

ORIGEM_CLIENTES = "Lista de Clientes já cotados"
ORIGENS = (ORIGEM_CLIENTES, "apresentação")

# ---- títulos das colunas aceitos (edite aqui se o sistema de cotação mudar os cabeçalhos) -------------------
# Comparação sem acento, sem diferença de maiúsculas/minúsculas e sem espaços extras.
# Lista de Clientes já cotados (sistema de cotação): coluna A = razão social, coluna B = CNPJ.
COLUNA_RAZAO_SOCIAL = "Razão Social"
COLUNA_CNPJ = "CNPJ"
COLUNA_PLANILHA = "Cliente que já tiveram cotação"   # planilha antiga (só nome)
ABA_PLANILHA = "Planilha1"                          # aba da planilha antiga; nas demais vale a 1ª aba reconhecida
COLUNAS = {
    "nome": (COLUNA_RAZAO_SOCIAL, COLUNA_PLANILHA, "Nome PN", "Nome do cliente", "Cliente", "Empresa"),
    "fantasia": ("Nome fantasia",),
    "documento": (COLUNA_CNPJ, "CNPJ/CPF - Padrão", "CNPJ/CPF", "CPF/CNPJ"),
    "uf": ("Estado", "UF"),
    "cidade": ("Cidade", "Município"),
    "codigo": ("Cód PN", "Código PN", "Código do cliente"),
}
UFS = {
    "ACRE": "AC", "ALAGOAS": "AL", "AMAPA": "AP", "AMAZONAS": "AM", "BAHIA": "BA", "CEARA": "CE",
    "DISTRITO FEDERAL": "DF", "ESPIRITO SANTO": "ES", "GOIAS": "GO", "MARANHAO": "MA", "MATO GROSSO": "MT",
    "MATO GROSSO DO SUL": "MS", "MINAS GERAIS": "MG", "PARA": "PA", "PARAIBA": "PB", "PARANA": "PR",
    "PERNAMBUCO": "PE", "PIAUI": "PI", "RIO DE JANEIRO": "RJ", "RIO GRANDE DO NORTE": "RN",
    "RIO GRANDE DO SUL": "RS", "RONDONIA": "RO", "RORAIMA": "RR", "SANTA CATARINA": "SC", "SAO PAULO": "SP",
    "SERGIPE": "SE", "TOCANTINS": "TO",
}
TAMANHO_MAXIMO = 5 * 1024 * 1024

# Limiares da conciliação (pontuação 0–100). Escolhidos para errar para o lado da revisão manual.
CONFIRMA = 93
PROVAVEL = 80
EMPATE = 3          # dois candidatos a até 3 pontos um do outro = ambíguo
CANDIDATO_MINIMO = 60
# CNPJ válido e na base, mas razão social e nome fantasia com nota abaixo disto contra o nome da lista: alerta.
CORTE_CONFERIR = 60

# Textos de alerta (a migração 0014 repete ALERTA_CONFERIR; mantenha iguais).
ALERTA_CNPJ_INVALIDO = "CNPJ inválido na planilha: conciliado pelo nome."
ALERTA_CONFERIR = ("Conferir: o nome na lista é bem diferente da razão social e do nome fantasia deste CNPJ "
                   "na Receita.")
ALERTA_MANUAL_SUBSTITUIDA = "O CNPJ da planilha substituiu uma decisão manual anterior ({antes})."
ALERTA_REJEITADO_SUBSTITUIDO = ("Este CNPJ tinha sido marcado como \"Não é esta empresa\"; o CNPJ da planilha "
                                "prevaleceu.")

ABREVIACOES = {
    "IND": "INDUSTRIA", "INDS": "INDUSTRIAS", "INDL": "INDUSTRIAL", "COM": "COMERCIO", "COML": "COMERCIAL",
    "MAT": "MATERIAIS", "MATS": "MATERIAIS", "ELET": "ELETRICOS", "ELETS": "ELETRICOS",
    "ELETRON": "ELETRONICOS", "ELETRONS": "ELETRONICOS", "COMPON": "COMPONENTES", "COMP": "COMPONENTES",
    "REFR": "REFRIGERACAO", "REFRIG": "REFRIGERACAO", "INSTAL": "INSTALACOES", "CONSTR": "CONSTRUCAO",
    "SIST": "SISTEMAS", "ASSIST": "ASSISTENCIA", "EQUIP": "EQUIPAMENTOS", "EQUIPS": "EQUIPAMENTOS",
    "DISTRIB": "DISTRIBUIDORA", "DIST": "DISTRIBUIDORA", "SERV": "SERVICOS", "SERVS": "SERVICOS",
    "ADM": "ADMINISTRACAO", "ADMIN": "ADMINISTRACAO", "ENG": "ENGENHARIA", "TEC": "TECNOLOGIA",
    "RASTREAM": "RASTREAMENTO", "MONITORAM": "MONITORAMENTO", "IMP": "IMPORTACAO", "EXP": "EXPORTACAO",
    "CIA": "COMPANHIA", "PROD": "PRODUTOS", "PRODS": "PRODUTOS", "FAB": "FABRICACAO", "TRANSP": "TRANSPORTES",
    "EMPREEND": "EMPREENDIMENTOS", "PART": "PARTICIPACOES", "PARTS": "PARTICIPACOES", "BRAS": "BRASILEIRA",
}
# Sufixos societários e restos de truncamento, removidos só do FIM do nome.
SUFIXOS = {"LTDA", "LTD", "LIMITADA", "SA", "S", "A", "EIRELI", "EIRE", "EIREL", "EIR", "ME", "EPP", "SPE", "L",
           "LT", "M", "E", "LIMITAD", "LIMIT", "LIM", "MEI"}
STOPWORDS = {"E", "DE", "DA", "DO", "DAS", "DOS", "EM", "PARA", "A", "O"}
# Palavras genéricas que não servem para achar candidatos na busca textual.
GENERICAS = STOPWORDS | set(ABREVIACOES) | set(ABREVIACOES.values()) | SUFIXOS | {
    "BRASIL", "BRAZIL", "COMERCIAL", "INDUSTRIAL", "ELETRICA", "ELETRICO", "ELETRICAS", "MATERIAL", "SOLUCOES",
    "GRUPO", "NOVA", "NOVO", "SAO", "SANTA", "SANTO", "PECAS", "MAQUINAS", "LOJA", "CASA", "RECUPERACAO",
    "JUDICIAL", "INCORPORADORA", "IMOBILIARIO", "IMOBILIARIOS", "EMPREENDIMENTO", "INVESTIMENTOS", "LOGISTICA",
    "CONSTRUCOES", "CONSTRUTORA", "COOPERATIVA", "CONSORCIO", "SOLUTIONS", "ELETRO",
}
PALAVRAS_EMPRESA = GENERICAS - STOPWORDS - SUFIXOS | {
    "ILUMINACAO", "ENERGIA", "AUTOMACAO", "METALURGICA", "TEXTEIS", "TECELAGEM", "ROBOTICA", "AGRICOLA",
    "AGROINDUSTRIAL", "ELEVADORES", "FERRAGENS", "FERRAMENTAS", "PAINEIS", "SUPRIMENTOS", "RESIDENCIAL",
    "VENTILADORES", "AUTO", "MOTORES", "SOLAR", "PROJETOS", "OBRAS", "RESTAURANTE", "MUNICIPIO", "INSTITUTO",
    "FUNDO", "CENTRAL", "TELECOMUNICACOES", "REFRIGERACAO", "CABOS", "COMPONENTES", "EQUIPAMENTOS",
}
NATUREZAS_PESSOA = {"2135", "4014", "4120"}   # empresário individual, autônomo, contribuinte individual
# Prenomes brasileiros frequentes (lista genérica). Nome que começa com um deles e tem no máximo uma palavra
# típica de empresa provavelmente contém o nome de uma pessoa (dado pessoal).
PRENOMES = set("""
ADRIANA ADRIANO ALAN ALESSANDRA ALEXANDRE ALINE ALVARO AMANDA ANA ANDERSON ANDRE ANDREA ANDREIA ANGELA ANTONIO
ARTHUR BEATRIZ BENEDITO BRUNA BRUNO CAIO CAMILA CARLA CARLOS CAROLINA CASSIO CELSO CESAR CINTIA CLAUDIA CLAUDIO
CRISTIANE CRISTIANO DANIEL DANIELA DANILO DAVI DEBORA DENISE DIEGO DOUGLAS EDSON EDUARDO ELAINE ELIANE ELISA
EMERSON ERICA ERIK EVANDRO FABIANA FABIO FABRICIO FATIMA FELIPE FERNANDA FERNANDO FLAVIA FLAVIO FRANCISCO GABRIEL
GABRIELA GERALDO GILBERTO GILSON GIOVANA GISELE GUILHERME GUSTAVO HELENA HELIO HENRIQUE HUGO IGOR ISABEL ISABELA
IVAN JAIR JANAINA JEFFERSON JESSICA JOANA JOAO JOAQUIM JORGE JOSE JOSEFA JULIA JULIANA JULIANO JULIO KARINA KATIA
LARISSA LAURA LEANDRO LEONARDO LETICIA LUANA LUCAS LUCIA LUCIANA LUCIANO LUIS LUIZ LUIZA MANOEL MANUEL MARCELA
MARCELO MARCIA MARCIO MARCO MARCOS MARIA MARIANA MARINA MARIO MARLENE MATEUS MATHEUS MAURICIO MAURO MICHEL MICHELE
MILTON MIRIAM MOISES MONICA MURILO NATALIA NELSON OSVALDO OTAVIO PATRICIA PAULA PAULO PEDRO PRISCILA RAFAEL RAFAELA
RAIMUNDO RAQUEL REGINA REGINALDO RENATA RENATO RICARDO RITA ROBERTA ROBERTO RODRIGO ROGERIO ROSA ROSANA ROSANGELA
SANDRA SAMUEL SEBASTIAO SERGIO SILVANA SILVIA SIMONE SONIA SUELI TATIANA TERESA THIAGO TIAGO VALDIR VALERIA
VANESSA VERA VICTOR VINICIUS VITOR VIVIANE WAGNER WALTER WELLINGTON WESLEY WILLIAM WILSON
""".split())


def sem_acentos(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().upper()


def tokens_basicos(nome: str) -> list[str]:
    t = sem_acentos(nome)
    t = re.sub(r"\bP\s*/\s*", " PARA ", t)          # P/VEICULOS -> PARA VEICULOS
    t = t.replace("&", " E ")
    t = re.sub(r"\bEM RECUPERACAO JUDICIAL\b", " ", t)
    t = re.sub(r"[^A-Z0-9]+", " ", t)
    return t.split()


def normalizar(nome: str) -> str:
    """Núcleo comparável: sem acento/pontuação/caixa, abreviações expandidas, sem sufixos e sem conectivos."""
    partes = tokens_basicos(nome)
    while partes and partes[-1] in SUFIXOS:
        partes.pop()
    partes = [_singular(ABREVIACOES.get(p, p)) for p in partes]
    # A primeira palavra fica mesmo se for conectivo: em "PARA SOLAR ..." ela é parte da marca.
    return " ".join(p for i, p in enumerate(partes) if i == 0 or p not in STOPWORDS)


def _singular(palavra: str) -> str:
    """EQUIPAMENTOS -> EQUIPAMENTO, ELETRICOS -> ELETRICO (só palavras longas; siglas ficam como estão)."""
    return palavra[:-1] if len(palavra) > 5 and palavra.endswith("S") and not palavra.endswith("SS") else palavra


def termos_de_busca(nome: str) -> list[str]:
    partes = tokens_basicos(nome)
    while partes and partes[-1] in SUFIXOS:
        partes.pop()
    vistos: list[str] = []
    for p in partes:
        if p not in GENERICAS and (len(p) >= 3 or p.isdigit()) and p not in vistos:
            vistos.append(p)
    return vistos


def parece_pessoa(nome: str) -> bool:
    """Heurística para nomes que contêm o nome de uma pessoa (ex.: 'NOME SOBRENOME - ME', 'N. SOBRENOME').
    Complementada depois pela natureza jurídica da empresa conciliada (empresário individual)."""
    partes = tokens_basicos(nome)
    while partes and partes[-1] in SUFIXOS:
        partes.pop()
    partes = [p for p in partes if p not in STOPWORDS or len(partes) <= 2]
    if not partes or any(p.isdigit() for p in partes):
        return False
    de_empresa = sum(1 for p in partes if ABREVIACOES.get(p, p) in PALAVRAS_EMPRESA)
    if partes[0] in PRENOMES and de_empresa <= 1:
        return True
    return len(partes[0]) == 1 and len(partes) <= 3 and de_empresa == 0 and len(partes[-1]) >= 3


def validar_cnpj(cnpj: str) -> bool:
    """Dígitos verificadores do CNPJ numérico e alfanumérico (valor do caractere = código ASCII − 48)."""
    cnpj = re.sub(r"[^0-9A-Za-z]", "", cnpj).upper()
    if not re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}", cnpj) or len(set(cnpj)) == 1:
        return False
    valores = [ord(c) - 48 for c in cnpj[:12]]
    for pesos in ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]):
        resto = sum(v * p for v, p in zip(valores, pesos)) % 11
        valores.append(0 if resto < 2 else 11 - resto)
    return cnpj[12:] == f"{valores[12]}{valores[13]}"


# ---- leitura dos arquivos ------------------------------------------------------------------------

@dataclass
class Registro:
    linha: int
    nome: str
    cnpj: str | None = None          # 14 caracteres, validado; CPF nunca é guardado
    uf: str | None = None
    cidade: str | None = None
    fantasia: str | None = None
    codigo: str | None = None
    cpf: bool = False                # o documento era um CPF (pessoa física)
    cnpj_invalido: bool = False      # havia algo na coluna de CNPJ, mas não é um CNPJ válido


@dataclass
class Leitura:
    registros: list[Registro]
    codificacao: str
    erros: list[str]

    @property
    def nomes(self) -> list[tuple[int, str]]:
        return [(r.linha, r.nome) for r in self.registros]


class ArquivoInvalido(ValueError):
    pass


def ler_txt(caminho: Path) -> Leitura:
    bruto = caminho.read_bytes()
    if b"\x00" in bruto[:4096]:
        raise ArquivoInvalido("O arquivo parece binário, não é um texto com um nome por linha.")
    erros: list[str] = []
    try:
        texto, cod = bruto.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        texto, cod = bruto.decode("cp1252", errors="replace"), "cp1252"
        erros.append("Arquivo não estava em UTF-8; lido como Windows-1252 (Latin-1). Confira os acentos.")
    registros = [Registro(i, l.strip()) for i, l in enumerate(texto.splitlines(), start=1) if l.strip()]
    if "�" in texto:
        erros.append("Há caracteres ilegíveis no arquivo.")
    return Leitura(registros, cod, erros)


def _chave_coluna(titulo: str) -> str:
    return re.sub(r"\s+", " ", sem_acentos(titulo)).strip()


def _mapear_colunas(titulos: list[str]) -> dict[str, int]:
    chaves = [_chave_coluna(t) for t in titulos]
    mapa: dict[str, int] = {}
    for campo, aceitos in COLUNAS.items():
        for aceito in aceitos:
            alvo = _chave_coluna(aceito)
            if alvo in chaves and chaves.index(alvo) not in mapa.values():
                mapa[campo] = chaves.index(alvo)
                break
    return mapa


def sigla_uf(valor: str | None) -> str | None:
    if not valor:
        return None
    t = _chave_coluna(str(valor))
    if t in UFS.values():
        return t
    return UFS.get(t)


def _texto(valor) -> str | None:
    if valor is None:
        return None
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)                     # CNPJ/código gravado como número no Excel
    t = str(valor).strip()
    return t or None


def _documento(valor: str | None) -> tuple[str | None, str]:
    """Classifica o conteúdo da coluna de CNPJ: ('<14 caracteres>', 'cnpj') | (None, 'cpf'|'invalido'|'vazio').
    O CPF nunca é devolvido (LGPD)."""
    doc = re.sub(r"[^0-9A-Za-z]", "", valor or "").upper()
    if not doc:
        return None, "vazio"
    if len(doc) == 11 and doc.isdigit():
        return None, "cpf"
    if len(doc) == 14 and validar_cnpj(doc):
        return doc, "cnpj"                         # numérico ou alfanumérico
    if doc.isdigit() and len(doc) < 14 and validar_cnpj(doc.zfill(14)):
        return doc.zfill(14), "cnpj"               # Excel costuma comer os zeros à esquerda
    return None, "invalido"


def _registros(titulos: list[str], linhas, erros: list[str]) -> list[Registro]:
    """Converte as linhas de uma tabela (xlsx ou csv; a 1ª linha é o cabeçalho) em registros."""
    mapa = _mapear_colunas(titulos)

    def campo(linha, nome):
        i = mapa.get(nome)
        return _texto(linha[i]) if i is not None and i < len(linha) else None

    registros: list[Registro] = []
    contagem = {"cpf": 0, "invalido": 0, "vazio": 0}
    for n, linha in enumerate(linhas, start=2):
        nome = campo(linha, "nome")
        if not nome:
            continue
        r = Registro(n, nome, uf=sigla_uf(campo(linha, "uf")), cidade=campo(linha, "cidade"),
                     fantasia=campo(linha, "fantasia"), codigo=campo(linha, "codigo"))
        if "documento" in mapa:
            r.cnpj, tipo = _documento(campo(linha, "documento"))
            r.cpf = tipo == "cpf"
            r.cnpj_invalido = tipo == "invalido"
            if tipo in contagem:
                contagem[tipo] += 1
        registros.append(r)
    if "documento" not in mapa:
        aceitas = ", ".join(f"'{c}'" for c in COLUNAS["documento"])
        erros.append(f"Coluna de CNPJ não encontrada (aceitas: {aceitas}): a lista foi importada só pelo nome.")
    else:
        com_cnpj = sum(1 for r in registros if r.cnpj)
        erros.append(f"{com_cnpj} linhas com CNPJ válido: confirmadas pelo CNPJ, sem depender do nome.")
        if contagem["cpf"]:
            erros.append(f"{contagem['cpf']} linhas com CPF (pessoa física): o CPF não é guardado; conciliadas pelo nome.")
        if contagem["invalido"]:
            erros.append(f"{contagem['invalido']} linhas com CNPJ inválido (dígitos não conferem): conciliadas pelo "
                         "nome e marcadas com alerta.")
        if contagem["vazio"]:
            erros.append(f"{contagem['vazio']} linhas sem CNPJ: conciliadas pelo nome.")
    return registros


def _coluna_nome_ausente(titulos: list[str]) -> ArquivoInvalido:
    aceitas = ", ".join(f"'{c}'" for c in COLUNAS["nome"])
    return ArquivoInvalido(f"Coluna com a razão social / nome do cliente não encontrada (aceitas: {aceitas}). "
                           "Colunas no arquivo: " + ", ".join(t for t in titulos if t))


def ler_xlsx(caminho: Path) -> Leitura:
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        wb = load_workbook(caminho, read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, OSError, KeyError, ValueError) as exc:
        raise ArquivoInvalido("Não foi possível abrir a planilha: o arquivo não é um .xlsx válido.") from exc
    erros: list[str] = []
    try:
        # "Planilha1" primeiro (formato antigo); senão, a primeira aba com uma coluna de nome reconhecida.
        abas = sorted(wb.worksheets, key=lambda w: w.title != ABA_PLANILHA)
        ws, vistos = None, []
        for aba in abas:
            cabecalho = next(aba.iter_rows(values_only=True, max_row=1), None)
            titulos = [str(c).strip() if c is not None else "" for c in (cabecalho or ())]
            vistos.append(titulos)
            if "nome" in _mapear_colunas(titulos):
                ws = aba
                break
        if ws is None:
            if not any(any(t for t in v) for v in vistos):
                raise ArquivoInvalido("A planilha está vazia.")
            raise _coluna_nome_ausente(vistos[0])
        registros = _registros(titulos, ws.iter_rows(values_only=True, min_row=2), erros)
    finally:
        wb.close()
    return Leitura(registros, "xlsx", erros)


def ler_csv(caminho: Path) -> Leitura:
    """CSV com cabeçalho. Separador ';' (padrão do Excel em português) ou ','; UTF-8 (com ou sem BOM) ou
    Windows-1252."""
    bruto = caminho.read_bytes()
    if b"\x00" in bruto[:4096]:
        raise ArquivoInvalido("O arquivo parece binário, não é um CSV.")
    erros: list[str] = []
    try:
        texto, cod = bruto.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        texto, cod = bruto.decode("cp1252", errors="replace"), "cp1252"
        erros.append("Arquivo não estava em UTF-8; lido como Windows-1252 (Latin-1). Confira os acentos.")
    primeira = next((l for l in texto.splitlines() if l.strip()), "")
    if not primeira:
        raise ArquivoInvalido("O arquivo CSV está vazio.")
    separador = ";" if primeira.count(";") >= primeira.count(",") and ";" in primeira else ","
    leitor = csv.reader(io.StringIO(texto, newline=""), delimiter=separador)
    titulos = [t.strip() for t in next(leitor, [])]
    if "nome" not in _mapear_colunas(titulos):
        raise _coluna_nome_ausente(titulos)
    registros = _registros(titulos, leitor, erros)
    if "�" in texto:
        erros.append("Há caracteres ilegíveis no arquivo.")
    return Leitura(registros, cod, erros)


def ler_arquivo(caminho: Path) -> Leitura:
    if caminho.stat().st_size > TAMANHO_MAXIMO:
        raise ArquivoInvalido("Arquivo grande demais para uma lista de clientes (limite de 5 MB).")
    sufixo = caminho.suffix.lower()
    if sufixo == ".txt":
        leitura = ler_txt(caminho)
    elif sufixo == ".xlsx":
        leitura = ler_xlsx(caminho)
    elif sufixo == ".csv":
        leitura = ler_csv(caminho)
    else:
        raise ArquivoInvalido("Formato não aceito. Use .xlsx ou .csv (razão social + CNPJ) ou .txt (um nome por linha).")
    if not leitura.registros:
        raise ArquivoInvalido("Nenhum nome encontrado no arquivo.")
    return leitura


# ---- importação ----------------------------------------------------------------------------------

def _nome_seguro(nome: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(nome).name).strip() or "lista.txt"
    return base[:80]


def _decisao_anterior(m: dict) -> str:
    if m["status"] == "confirmado":
        return "estava associada a outra empresa"
    if m["status"] == "nao_encontrado":
        return "estava marcada como não encontrada"
    return "estava em revisão"


def _mesma_empresa(m: dict, cnpj: str) -> bool:
    return m["status"] == "confirmado" and cnpj[:8] in (m["cnpj_basico"], (m["cnpj_informado"] or "")[:8])


def importar(conn: sqlite3.Connection, pasta_import: Path, arquivo: Path, nome_original: str, origem: str) -> int:
    """Copia o arquivo para DATA_DIR/import/copias, lê, substitui a lista anterior da mesma origem e concilia.
    Retorna o id do arquivo importado.

    Prioridade: o CNPJ válido da planilha vence qualquer decisão manual anterior (com alerta quando a decisão era
    diferente). Linhas sem CNPJ válido mantêm as decisões manuais (pelo nome normalizado).

    Duplicidade: linhas com CNPJ são agrupadas pela raiz do CNPJ (matriz e filiais = mesma empresa); linhas sem
    CNPJ, pelo nome normalizado. Uma linha sem CNPJ cujo nome é o de uma única empresa com CNPJ na lista vira
    duplicada dela. Nomes iguais com CNPJs de raízes diferentes são empresas diferentes e ficam separados."""
    if origem not in ORIGENS:
        raise ValueError("Origem inválida.")
    leitura = ler_arquivo(arquivo)
    copias = pasta_import / "copias"
    copias.mkdir(parents=True, exist_ok=True)
    destino = copias / f"{time.strftime('%Y%m%d-%H%M%S')}_{_nome_seguro(nome_original)}"
    shutil.copy2(arquivo, destino)
    sha = hashlib.sha256(destino.read_bytes()).hexdigest()

    with transacao(conn):
        # Decisão manual / conferência numa linha com CNPJ vale para a mesma raiz; numa linha sem CNPJ, para o nome.
        manuais: dict[tuple[str, str], dict] = {}
        conferidos: dict[tuple[str, str], str] = {}
        for r in conn.execute(
                "SELECT nome_normalizado, cnpj_planilha, status, cnpj_basico, cnpj_informado, observacao, revisado_em, "
                "decisao, conferido_em FROM referencia WHERE origem = ? AND status != 'duplicado'", (origem,)):
            chave = ("c", r["cnpj_planilha"][:8]) if r["cnpj_planilha"] else ("n", r["nome_normalizado"])
            if r["decisao"] == "manual":
                manuais[chave] = dict(r)
            if r["conferido_em"]:
                conferidos[chave] = r["conferido_em"]
        rejeitadas = {(r[0], r[1]) for r in conn.execute("SELECT nome_normalizado, cnpj_basico FROM referencia_rejeitada")}
        conn.execute("DELETE FROM referencia WHERE origem = ?", (origem,))
        cur = conn.execute(
            "INSERT INTO referencia_arquivo (nome_arquivo, copia, origem, sha256, codificacao, linhas, erros) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_nome_seguro(nome_original), str(destino), origem, sha, leitura.codificacao, len(leitura.registros),
             json.dumps(leitura.erros, ensure_ascii=False)))
        arquivo_id = int(cur.lastrowid)

        itens = []
        for reg in leitura.registros:
            norm = normalizar(reg.nome)
            if norm:
                itens.append((reg, norm, reg.cnpj))
        raizes_por_nome: dict[str, set[str]] = {}
        for _, norm, cnpj in itens:
            if cnpj:
                raizes_por_nome.setdefault(norm, set()).add(cnpj[:8])

        primeiro: dict[str, int] = {}          # chave de duplicidade -> id da primeira linha
        # Linhas com CNPJ primeiro, para que as sem CNPJ possam apontar para elas.
        for reg, norm, cnpj in sorted(itens, key=lambda x: (x[2] is None, x[0].linha)):
            if cnpj:
                chave = "c:" + cnpj[:8]
            else:
                raizes = raizes_por_nome.get(norm, set())
                chave = "c:" + next(iter(raizes)) if len(raizes) == 1 else "n:" + norm
            dup = primeiro.get(chave)
            manual, alertas, conferido = None, [], None
            if dup is None:
                if cnpj:
                    # O CNPJ da planilha vence: decisões manuais e "não é esta empresa" anteriores só geram alerta.
                    anterior = manuais.get(("c", cnpj[:8])) or manuais.get(("n", norm))
                    if anterior and not _mesma_empresa(anterior, cnpj):
                        alertas.append(ALERTA_MANUAL_SUBSTITUIDA.format(antes=_decisao_anterior(anterior)))
                    if (norm, cnpj[:8]) in rejeitadas:
                        alertas.append(ALERTA_REJEITADO_SUBSTITUIDO)
                        conn.execute("DELETE FROM referencia_rejeitada WHERE nome_normalizado = ? AND cnpj_basico = ?",
                                     (norm, cnpj[:8]))
                    conferido = conferidos.get(("c", cnpj[:8]))
                else:
                    manual = manuais.get(("n", norm))
                    conferido = conferidos.get(("n", norm))
                    if reg.cnpj_invalido:
                        alertas.append(ALERTA_CNPJ_INVALIDO)
                if alertas and any(a != ALERTA_CNPJ_INVALIDO for a in alertas):
                    conferido = None          # informação nova: precisa ser conferida de novo
            cur = conn.execute(
                "INSERT INTO referencia (arquivo_id, linha, nome_original, nome_normalizado, origem, status, "
                "duplicado_de, cnpj_basico, cnpj_informado, decisao, pessoa_fisica_provavel, observacao, revisado_em, "
                "cnpj_planilha, uf_planilha, cidade_planilha, fantasia_planilha, codigo_planilha, alerta_importacao, "
                "conferido_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (arquivo_id, reg.linha, reg.nome, norm, origem,
                 "duplicado" if dup else (manual["status"] if manual else "nao_encontrado"), dup,
                 manual["cnpj_basico"] if manual else None, manual["cnpj_informado"] if manual else None,
                 "manual" if manual else "automatica", 1 if (reg.cpf or parece_pessoa(reg.nome)) else 0,
                 manual["observacao"] if manual else None, manual["revisado_em"] if manual else None,
                 cnpj, reg.uf, reg.cidade, reg.fantasia, reg.codigo, " ".join(alertas) or None, conferido))
            primeiro.setdefault(chave, int(cur.lastrowid))
    conciliar(conn)
    _indice_desatualizado(conn)
    return arquivo_id


# ---- conciliação ---------------------------------------------------------------------------------

def _consulta(termos: list[str], operador: str) -> str:
    return f" {operador} ".join(f'"{t}"*' for t in termos)


def candidatos(conn: sqlite3.Connection, nome: str, limite: int = 300) -> dict[str, dict]:
    """Empresas da base parecidas com o nome, agrupadas por CNPJ básico, com a melhor pontuação."""
    termos = termos_de_busca(nome)
    if not termos:
        termos = [t for t in tokens_basicos(nome) if len(t) >= 3 and t not in SUFIXOS][:4]
    if not termos:
        return {}
    cnpjs: list[str] = []
    for consulta in (_consulta(termos, "AND"), _consulta(termos, "OR") if len(termos) > 1 else None):
        if consulta is None:
            continue
        cnpjs = [r[0] for r in conn.execute(
            "SELECT cnpj FROM busca_fts WHERE busca_fts MATCH ? ORDER BY rank LIMIT ?", (consulta, limite))]
        if cnpjs:
            break
    if not cnpjs:
        return {}
    alvo = normalizar(nome)
    resultado: dict[str, dict] = {}
    marcadores = ",".join("?" * len(cnpjs))
    for r in conn.execute(
            "SELECT e.cnpj_basico, p.razao_social, e.nome_fantasia, e.uf, m.descricao AS cidade "
            "FROM estabelecimento e JOIN empresa p ON p.cnpj_basico = e.cnpj_basico "
            f"LEFT JOIN municipio m ON m.codigo = e.municipio WHERE e.cnpj IN ({marcadores})", cnpjs):
        atual = resultado.get(r["cnpj_basico"])
        for campo, texto in (("razao_social", r["razao_social"]), ("nome_fantasia", r["nome_fantasia"])):
            if not texto:
                continue
            score = pontuar(alvo, normalizar(texto))
            if atual is None or score > atual["score"]:
                atual = resultado[r["cnpj_basico"]] = {
                    "cnpj_basico": r["cnpj_basico"], "score": score, "campo": campo, "nome": texto,
                    "ufs": set(atual["ufs"]) if atual else set(), "cidades": set(atual["cidades"]) if atual else set()}
        if atual is not None:
            if r["uf"]:
                atual["ufs"].add(r["uf"])
            if r["cidade"]:
                atual["cidades"].add(_chave_coluna(r["cidade"]))
    return resultado


def distintivos(nome_normalizado: str) -> list[str]:
    return [t for t in nome_normalizado.split() if t not in GENERICAS and (len(t) >= 2 or t.isdigit())]


def pontuar(alvo: str, candidato: str) -> float:
    """0–100. Semelhança do texto, penalizada quando faltam no candidato as palavras distintivas do alvo
    (a "marca": TECAL ≠ TECALC; LC COMERCIO ≠ JL COMERCIO)."""
    if not alvo or not candidato:
        return 0.0
    if alvo == candidato:
        return 100.0
    score = max(fuzz.ratio(alvo, candidato), fuzz.token_sort_ratio(alvo, candidato))
    truncado = len(alvo) >= 15 and candidato.startswith(alvo)
    if truncado:
        score = max(score, 96.0)
    marcas = distintivos(alvo)
    if marcas and not truncado:
        tokens = candidato.split()
        presenca = []
        for m in marcas:
            if m in tokens:
                presenca.append(1.0)
            elif len(m) >= 5 and any(fuzz.ratio(m, t) >= 90 for t in tokens):
                presenca.append(0.5)     # provável erro de digitação em palavra longa
            else:
                presenca.append(0.0)
        fracao = sum(presenca) / len(presenca)
        if fracao < 1:
            score *= 0.6 + 0.4 * fracao
    return round(float(score), 1)


def classificar(lista: list[dict]) -> str:
    if not lista or lista[0]["score"] < PROVAVEL:
        return "nao_encontrado"
    melhor = lista[0]["score"]
    empatados = [c for c in lista[1:] if c["score"] >= PROVAVEL and c["score"] >= melhor - EMPATE]
    if empatados:
        return "ambiguo"
    return "confirmado" if melhor >= CONFIRMA else "provavel"


def por_local(lista: list[dict], uf: str | None, cidade: str | None) -> tuple[str, list[dict]]:
    """Classifica pelo nome e usa UF/cidade da planilha como desempate. Nunca promove por local sozinho:
    só resolve empates entre nomes plausíveis e rebaixa para revisão um nome achado só em outra UF."""
    status = classificar(lista)
    if not uf or not lista:
        return status, lista
    cidade = _chave_coluna(cidade) if cidade else None

    def no_local(c: dict) -> bool:
        return uf in c.get("ufs", ()) and (not cidade or not c.get("cidades") or cidade in c["cidades"])

    if status == "ambiguo":
        for filtro in (no_local, lambda c: uf in c.get("ufs", ())):
            locais = [c for c in lista if filtro(c)]
            if locais:
                novo = classificar(locais)
                if novo in ("confirmado", "provavel"):
                    return novo, locais + [c for c in lista if c not in locais]
    elif status == "confirmado" and lista[0].get("ufs") and uf not in lista[0]["ufs"]:
        return "provavel", lista       # mesmo nome, mas a empresa da base não tem estabelecimento nessa UF
    return status, lista


def _pela_planilha(conn: sqlite3.Connection, ref: sqlite3.Row) -> dict | None:
    """Empresa da base com a raiz do CNPJ da planilha, pontuada contra o nome da lista (para conferência)."""
    basico = ref["cnpj_planilha"][:8]
    alvo = normalizar(ref["nome_original"])
    melhor = None
    for r in conn.execute(
            "SELECT p.razao_social, e.nome_fantasia FROM empresa p LEFT JOIN estabelecimento e "
            "ON e.cnpj_basico = p.cnpj_basico WHERE p.cnpj_basico = ?", (basico,)):
        for campo, texto in (("razao_social", r["razao_social"]), ("nome_fantasia", r["nome_fantasia"])):
            if texto:
                score = pontuar(alvo, normalizar(texto))
                if melhor is None or score > melhor["score"]:
                    melhor = {"cnpj_basico": basico, "score": score, "campo": campo, "nome": texto}
    return melhor


def conciliar(conn: sqlite3.Connection, ids: list[int] | None = None) -> None:
    """Recalcula candidatos e status das referências automáticas (não mexe em decisões manuais).

    Linha com CNPJ da planilha: confirmada pelo CNPJ (identificação exata), esteja a empresa na base ou não.
    Linha sem CNPJ: conciliação pelo nome, com UF/cidade da planilha como desempate."""
    sql = ("SELECT id, nome_original, nome_normalizado, cnpj_planilha, uf_planilha, cidade_planilha, "
           "alerta_importacao, conferido_em FROM referencia WHERE status != 'duplicado'")
    params: list = []
    if ids:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        params = list(ids)
    refs = conn.execute(sql, params).fetchall()
    for ref in refs:
        if ref["cnpj_planilha"]:
            na_base = _pela_planilha(conn, ref)
            lista = [na_base] if na_base else []
            status = "confirmado"
            basico = na_base["cnpj_basico"] if na_base else None
        else:
            rejeitados = {r[0] for r in conn.execute(
                "SELECT cnpj_basico FROM referencia_rejeitada WHERE nome_normalizado = ?", (ref["nome_normalizado"],))}
            lista = sorted((c for c in candidatos(conn, ref["nome_original"]).values()
                            if c["cnpj_basico"] not in rejeitados), key=lambda c: -c["score"])
            status, lista = por_local(lista, ref["uf_planilha"], ref["cidade_planilha"])
            basico = lista[0]["cnpj_basico"] if status == "confirmado" else None
        guardar = [c for c in lista if c["score"] >= CANDIDATO_MINIMO or ref["cnpj_planilha"]][:10]
        with transacao(conn):
            conn.execute("DELETE FROM referencia_candidato WHERE referencia_id = ?", (ref["id"],))
            conn.executemany(
                "INSERT INTO referencia_candidato (referencia_id, cnpj_basico, score, campo, nome) VALUES (?,?,?,?,?)",
                [(ref["id"], c["cnpj_basico"], c["score"], c["campo"], c["nome"]) for c in guardar])
            atual = conn.execute("SELECT decisao, status FROM referencia WHERE id = ?", (ref["id"],)).fetchone()
            melhor = lista[0]["score"] if lista else None
            if atual["decisao"] == "automatica":
                forma = None
                if status == "confirmado":
                    forma = "cnpj_planilha" if ref["cnpj_planilha"] else "nome"
                alertas = [ref["alerta_importacao"]] if ref["alerta_importacao"] else []
                if ref["cnpj_planilha"] and basico and melhor is not None and melhor < CORTE_CONFERIR:
                    alertas.append(ALERTA_CONFERIR)
                alerta = None if ref["conferido_em"] else (" ".join(alertas) or None)
                conn.execute("UPDATE referencia SET status = ?, cnpj_basico = ?, melhor_score = ?, "
                             "forma_confirmacao = ?, alerta = ? WHERE id = ?",
                             (status, basico, melhor, forma, alerta, ref["id"]))
            else:
                # Decisão manual: a pessoa já revisou esta linha, então não há alerta a mostrar.
                conn.execute("UPDATE referencia SET melhor_score = ?, forma_confirmacao = ?, alerta = NULL WHERE id = ?",
                             (melhor, "manual" if atual["status"] == "confirmado" else None, ref["id"]))
        _marcar_pessoa_por_natureza(conn, ref["id"])


def _marcar_pessoa_por_natureza(conn: sqlite3.Connection, ref_id: int) -> None:
    row = conn.execute("SELECT p.natureza_juridica FROM referencia r JOIN empresa p ON p.cnpj_basico = r.cnpj_basico "
                       "WHERE r.id = ?", (ref_id,)).fetchone()
    if row and row[0] in NATUREZAS_PESSOA:
        conn.execute("UPDATE referencia SET pessoa_fisica_provavel = 1 WHERE id = ?", (ref_id,))


# ---- decisões manuais ----------------------------------------------------------------------------

def _agora() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def escolher(conn: sqlite3.Connection, ref_id: int, cnpj_basico: str) -> None:
    with transacao(conn):
        conn.execute("UPDATE referencia SET status = 'confirmado', cnpj_basico = ?, cnpj_informado = NULL, "
                     "decisao = 'manual', forma_confirmacao = 'manual', alerta = NULL, revisado_em = ? WHERE id = ?",
                     (cnpj_basico, _agora(), ref_id))
    _marcar_pessoa_por_natureza(conn, ref_id)
    _indice_desatualizado(conn)


def rejeitar(conn: sqlite3.Connection, ref_id: int, cnpj_basico: str) -> None:
    with transacao(conn):
        ref = conn.execute("SELECT nome_normalizado, cnpj_basico FROM referencia WHERE id = ?", (ref_id,)).fetchone()
        conn.execute("INSERT OR IGNORE INTO referencia_rejeitada (nome_normalizado, cnpj_basico) VALUES (?, ?)",
                     (ref["nome_normalizado"], cnpj_basico))
        if ref["cnpj_basico"] == cnpj_basico:
            conn.execute("UPDATE referencia SET cnpj_basico = NULL, decisao = 'automatica' WHERE id = ?", (ref_id,))
        # Se era o CNPJ vindo da planilha, deixa de usá-lo (volta para a conciliação pelo nome).
        conn.execute("UPDATE referencia SET cnpj_planilha = NULL WHERE id = ? AND substr(cnpj_planilha, 1, 8) = ?",
                     (ref_id, cnpj_basico))
    conciliar(conn, [ref_id])
    _indice_desatualizado(conn)


def informar_cnpj(conn: sqlite3.Connection, ref_id: int, cnpj: str) -> str:
    """Registra um CNPJ digitado pelo usuário. Retorna 'na_base' ou 'fora_da_base'."""
    cnpj = re.sub(r"[^0-9A-Za-z]", "", cnpj).upper()
    if not validar_cnpj(cnpj):
        raise ValueError("CNPJ inválido (dígitos verificadores não conferem).")
    na_base = conn.execute("SELECT 1 FROM empresa WHERE cnpj_basico = ?", (cnpj[:8],)).fetchone() is not None
    with transacao(conn):
        conn.execute("UPDATE referencia SET status = 'confirmado', cnpj_basico = ?, cnpj_informado = ?, "
                     "decisao = 'manual', forma_confirmacao = 'manual', alerta = NULL, revisado_em = ? WHERE id = ?",
                     (cnpj[:8] if na_base else None, cnpj, _agora(), ref_id))
    _indice_desatualizado(conn)
    return "na_base" if na_base else "fora_da_base"


def marcar_nao_encontrado(conn: sqlite3.Connection, ref_id: int, observacao: str = "") -> None:
    with transacao(conn):
        conn.execute("UPDATE referencia SET status = 'nao_encontrado', cnpj_basico = NULL, cnpj_informado = NULL, "
                     "decisao = 'manual', forma_confirmacao = NULL, alerta = NULL, observacao = ?, revisado_em = ? "
                     "WHERE id = ?",
                     (observacao[:300] or None, _agora(), ref_id))
    _indice_desatualizado(conn)


def desfazer(conn: sqlite3.Connection, ref_id: int) -> None:
    with transacao(conn):
        conn.execute("UPDATE referencia SET decisao = 'automatica', cnpj_informado = NULL, observacao = NULL, "
                     "revisado_em = NULL, conferido_em = NULL WHERE id = ?", (ref_id,))
    conciliar(conn, [ref_id])
    _indice_desatualizado(conn)


def marcar_conferido(conn: sqlite3.Connection, ref_id: int) -> None:
    """A pessoa conferiu a linha e a empresa ligada a ela está certa: o alerta some (e não volta ao reimportar a mesma lista).
    A empresa passa a ficar fora dos leads novos."""
    with transacao(conn):
        conn.execute("UPDATE referencia SET conferido_em = ?, alerta = NULL WHERE id = ?", (_agora(), ref_id))
    _indice_desatualizado(conn)


def _indice_desatualizado(conn: sqlite3.Connection) -> None:
    from espaco_alarcon.domain.indice import marcar_desatualizado
    marcar_desatualizado(conn)


# ---- relatório -----------------------------------------------------------------------------------

def relatorio(conn: sqlite3.Connection) -> dict:
    por_status = dict(conn.execute("SELECT status, COUNT(*) FROM referencia GROUP BY status").fetchall())
    arquivos = [dict(r) for r in conn.execute(
        "SELECT a.*, (SELECT COUNT(*) FROM referencia r WHERE r.arquivo_id = a.id) AS nomes FROM referencia_arquivo a "
        "WHERE a.id IN (SELECT MAX(id) FROM referencia_arquivo GROUP BY origem) ORDER BY a.id")]
    for a in arquivos:
        a["erros"] = json.loads(a["erros"] or "[]")
    total = sum(por_status.values())
    return {
        "linhas": total,
        "unicos": total - por_status.get("duplicado", 0),
        "por_status": por_status,
        "pendencias": por_status.get("provavel", 0) + por_status.get("ambiguo", 0) + por_status.get("nao_encontrado", 0),
        "manuais": conn.execute("SELECT COUNT(*) FROM referencia WHERE decisao = 'manual'").fetchone()[0],
        "pessoa_fisica": conn.execute("SELECT COUNT(*) FROM referencia WHERE pessoa_fisica_provavel = 1 "
                                      "AND status != 'duplicado'").fetchone()[0],
        "fora_da_base": conn.execute("SELECT COUNT(*) FROM referencia WHERE status = 'confirmado' "
                                     "AND cnpj_basico IS NULL AND (cnpj_informado IS NOT NULL OR "
                                     "(cnpj_planilha IS NOT NULL AND decisao = 'automatica'))").fetchone()[0],
        "por_forma": dict(conn.execute("SELECT forma_confirmacao, COUNT(*) FROM referencia WHERE status = 'confirmado' "
                                       "GROUP BY forma_confirmacao").fetchall()),
        "cnpj_invalido": conn.execute("SELECT COUNT(*) FROM referencia WHERE status != 'duplicado' "
                                      "AND instr(alerta_importacao, ?) > 0", (ALERTA_CNPJ_INVALIDO,)).fetchone()[0],
        "com_alerta": conn.execute("SELECT COUNT(*) FROM referencia WHERE alerta IS NOT NULL").fetchone()[0],
        "alerta_conferir": conn.execute("SELECT COUNT(*) FROM referencia WHERE instr(alerta, ?) > 0",
                                        (ALERTA_CONFERIR,)).fetchone()[0],
        "empresas_conferir": conn.execute("SELECT COUNT(*) FROM referencia_conferir").fetchone()[0],
        "leads_ja_clientes": [dict(r) for r in conn.execute(
            "SELECT l.id, l.cnpj, p.razao_social, t.nome AS etapa FROM lead l JOIN etapa t ON t.id = l.etapa_id "
            "LEFT JOIN empresa p ON p.cnpj_basico = l.cnpj_basico WHERE l.descartado = 0 AND t.cliente = 0 "
            "AND l.cnpj_basico IN (SELECT cnpj_basico FROM referencia_empresa) ORDER BY p.razao_social")],
        "empresas_excluidas": conn.execute("SELECT COUNT(*) FROM referencia_empresa").fetchone()[0],
        "arquivos": arquivos,
    }
