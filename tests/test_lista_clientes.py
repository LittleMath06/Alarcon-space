"""Lista de Clientes já cotados (razão social + CNPJ do sistema de cotação) — somente dados fictícios.

Os CNPJs são gerados aqui, com dígitos verificadores corretos, a partir de raízes inventadas."""

import io

import pytest
from openpyxl import Workbook

from espaco_alarcon.db import conectar, migrar, versao_atual
from espaco_alarcon.domain import referencia as R
from espaco_alarcon.domain.busca import Filtros, buscar

from conftest import criar_usuario, csrf, fazer_login, novo_cliente
from test_referencia import EMPRESAS, conn  # noqa: F401  (fixture com empresas fictícias na base)

ORIGEM = R.ORIGEM_CLIENTES


def cnpj_ficticio(raiz: str, ordem: str = "0001") -> str:
    """CNPJ (numérico ou alfanumérico) com dígitos verificadores corretos: valor do caractere = ASCII − 48."""
    base = (raiz + ordem).upper()
    valores = [ord(c) - 48 for c in base]
    for pesos in ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]):
        resto = sum(v * p for v, p in zip(valores, pesos)) % 11
        valores.append(0 if resto < 2 else 11 - resto)
    return base + f"{valores[12]}{valores[13]}"


def fmt(cnpj: str) -> str:
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


def planilha(tmp_path, linhas, nome="clientes.xlsx", aba="cliente já cotados", titulos=("Razão Social", "CNPJ")):
    """Planilha no formato do sistema de cotação: coluna A = razão social, coluna B = CNPJ (formatado)."""
    wb = Workbook()
    ws = wb.active
    ws.title = aba
    ws.append(list(titulos))
    for linha in linhas:
        ws.append(list(linha))
    wb.save(tmp_path / nome)
    return tmp_path / nome


def importar(conn, cfg, arquivo, origem=ORIGEM):
    return R.importar(conn, cfg.import_dir, arquivo, arquivo.name, origem)


def linha_de(conn, nome):
    return conn.execute("SELECT * FROM referencia WHERE nome_original = ?", (nome,)).fetchone()


def excluidas(conn):
    return {x[0] for x in conn.execute("SELECT cnpj_basico FROM referencia_empresa")}


def conferir(conn):
    return {x[0] for x in conn.execute("SELECT cnpj_basico FROM referencia_conferir")}


# ---- regras por linha ----------------------------------------------------------------------------------------

def test_cnpj_valido_invalido_vazio_e_cpf(cfg, conn, tmp_path):
    fora = cnpj_ficticio("01234567")
    alfa = cnpj_ficticio("12ABC345", "01DE")
    arq = planilha(tmp_path, [
        ("ACME FICTICIA COMPONENTES ELETRICOS LTDA", fmt(cnpj_ficticio("10000001"))),   # válido, na base
        ("EMPRESA FICTICIA FORA DA BASE LTDA", fmt(fora)),                             # válido, fora da base
        ("EMPRESA FICTICIA ALFANUMERICA LTDA", fmt(alfa)),                             # alfanumérico, fora da base
        ("SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", "12.345.678/9"),         # inválido
        ("ZETA FICTICIA PECAS PARA VEICULOS LTDA", None),                              # vazio
        ("JOAO FICTICIO DE SOUZA", "123.456.789-09"),                                  # CPF: nunca gravado
    ])
    importar(conn, cfg, arq)

    acme = linha_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")
    assert (acme["status"], acme["cnpj_basico"], acme["forma_confirmacao"], acme["alerta"]) == \
        ("confirmado", "10000001", "cnpj_planilha", None)
    for nome, cnpj in (("EMPRESA FICTICIA FORA DA BASE LTDA", fora), ("EMPRESA FICTICIA ALFANUMERICA LTDA", alfa)):
        r = linha_de(conn, nome)
        assert (r["status"], r["cnpj_basico"], r["cnpj_planilha"], r["forma_confirmacao"]) == \
            ("confirmado", None, cnpj, "cnpj_planilha")
    assert {"10000001", "01234567", "12ABC345"} <= excluidas(conn)

    sigma = linha_de(conn, "SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA")
    assert sigma["cnpj_planilha"] is None and sigma["forma_confirmacao"] == "nome"
    assert (sigma["status"], sigma["cnpj_basico"]) == ("confirmado", "10000010")      # achado pelo nome
    assert sigma["alerta"] == R.ALERTA_CNPJ_INVALIDO
    assert "10000010" in conferir(conn) and "10000010" not in excluidas(conn)

    zeta = linha_de(conn, "ZETA FICTICIA PECAS PARA VEICULOS LTDA")
    assert (zeta["status"], zeta["forma_confirmacao"], zeta["alerta"]) == ("confirmado", "nome", None)

    pessoa = linha_de(conn, "JOAO FICTICIO DE SOUZA")
    assert pessoa["cnpj_planilha"] is None and pessoa["pessoa_fisica_provavel"] == 1 and pessoa["alerta"] is None
    assert "12345678909" not in " ".join(str(v) for v in dict(pessoa).values())

    rel = R.relatorio(conn)
    assert rel["por_forma"] == {"cnpj_planilha": 3, "nome": 3}
    assert (rel["cnpj_invalido"], rel["alerta_conferir"], rel["com_alerta"]) == (1, 0, 1)
    erros = conn.execute("SELECT erros FROM referencia_arquivo").fetchone()[0]
    assert "3 linhas com CNPJ válido" in erros and "1 linhas com CPF" in erros and "inválido" in erros


def test_matriz_e_filial_sao_o_mesmo_cliente(cfg, conn, tmp_path):
    arq = planilha(tmp_path, [
        ("ACME FICTICIA COMPONENTES ELETRICOS LTDA", fmt(cnpj_ficticio("10000001"))),
        ("ACME FICTICIA FILIAL NORTE", fmt(cnpj_ficticio("10000001", "0002"))),
        ("ACME FICTICIA FILIAL SUL", cnpj_ficticio("10000001", "0003")),              # sem pontuação
    ])
    importar(conn, cfg, arq)
    matriz = linha_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")
    for nome in ("ACME FICTICIA FILIAL NORTE", "ACME FICTICIA FILIAL SUL"):
        r = linha_de(conn, nome)
        assert (r["status"], r["duplicado_de"]) == ("duplicado", matriz["id"])
    assert R.relatorio(conn)["unicos"] == 1


def test_alerta_conferir_quando_o_nome_nao_bate_com_o_cnpj(cfg, conn, tmp_path):
    arq = planilha(tmp_path, [
        ("NOME TOTALMENTE OUTRO FICTICIO LTDA", fmt(cnpj_ficticio("10000004"))),   # CNPJ da OMEGA
        ("ZETA FICTICIA REFRIGERACAO DE VEICULOS", fmt(cnpj_ficticio("10000003"))),  # nome bate
    ])
    importar(conn, cfg, arq)
    r = linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")
    assert (r["status"], r["cnpj_basico"], r["alerta"]) == ("confirmado", "10000004", R.ALERTA_CONFERIR)
    assert r["melhor_score"] < R.CORTE_CONFERIR
    assert linha_de(conn, "ZETA FICTICIA REFRIGERACAO DE VEICULOS")["alerta"] is None
    assert R.relatorio(conn)["alerta_conferir"] == 1


# ---- prioridade -----------------------------------------------------------------------------------------------

def test_cnpj_da_planilha_vence_decisao_manual(cfg, conn, tmp_path):
    nomes = ["OMEGA FICTICIA ENGENHARIA LTDA", "EMPRESA QUE NAO EXISTE NA BASE LTDA", "ZETA FICTICIA PECAS PARA VEICULOS LTDA"]
    (tmp_path / "antiga.txt").write_text("\n".join(nomes), encoding="utf-8")
    importar(conn, cfg, tmp_path / "antiga.txt")
    ids = {r["nome_original"]: r["id"] for r in conn.execute("SELECT id, nome_original FROM referencia")}
    R.escolher(conn, ids[nomes[0]], "10000005")                      # manual: a homônima 5
    R.marcar_nao_encontrado(conn, ids[nomes[1]], "teste")             # manual: não encontrada
    R.escolher(conn, ids[nomes[2]], "10000003")                      # manual em linha que virá sem CNPJ

    arq = planilha(tmp_path, [
        (nomes[0], fmt(cnpj_ficticio("10000004"))),     # CNPJ diferente da decisão manual -> vence, com alerta
        (nomes[1], fmt(cnpj_ficticio("01234567"))),     # estava "não encontrada" -> vence, com alerta
        (nomes[2], None),                               # sem CNPJ: a decisão manual continua valendo
    ])
    importar(conn, cfg, arq)
    omega = linha_de(conn, nomes[0])
    assert (omega["status"], omega["cnpj_basico"], omega["decisao"], omega["forma_confirmacao"]) == \
        ("confirmado", "10000004", "automatica", "cnpj_planilha")
    assert "substituiu uma decisão manual" in omega["alerta"]
    inexistente = linha_de(conn, nomes[1])
    assert inexistente["status"] == "confirmado" and "substituiu uma decisão manual" in inexistente["alerta"]
    zeta = linha_de(conn, nomes[2])
    assert (zeta["cnpj_basico"], zeta["decisao"], zeta["forma_confirmacao"], zeta["alerta"]) == \
        ("10000003", "manual", "manual", None)

    # Mesmo CNPJ da decisão manual anterior: sem alerta.
    R.escolher(conn, omega["id"], "10000004")
    importar(conn, cfg, arq)
    assert linha_de(conn, nomes[0])["alerta"] is None


def test_conferido_resolve_o_alerta_e_sobrevive_a_reimportacao(cfg, conn, tmp_path):
    arq = planilha(tmp_path, [("NOME TOTALMENTE OUTRO FICTICIO LTDA", fmt(cnpj_ficticio("10000004")))])
    importar(conn, cfg, arq)
    r = linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")
    assert "10000004" in conferir(conn) and "10000004" not in excluidas(conn)
    R.marcar_conferido(conn, r["id"])
    assert "10000004" in excluidas(conn) and "10000004" not in conferir(conn)
    importar(conn, cfg, arq)
    r = linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")
    assert r["alerta"] is None and r["conferido_em"] and "10000004" in excluidas(conn)
    R.desfazer(conn, r["id"])
    assert linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")["alerta"] == R.ALERTA_CONFERIR


# ---- busca: alerta e pendência continuam aparecendo ------------------------------------------------------------

def test_busca_mostra_empresas_com_alerta_ou_pendencia(cfg, conn, tmp_path):
    arq = planilha(tmp_path, [
        ("ACME FICTICIA COMPONENTES ELETRICOS LTDA", fmt(cnpj_ficticio("10000001"))),   # confirmado: some
        ("NOME TOTALMENTE OUTRO FICTICIO LTDA", fmt(cnpj_ficticio("10000008"))),        # alerta: aparece
        ("OMEGA FICTICIA ENGENHARIA LTDA", None),                                     # ambíguo: aparece
    ])
    importar(conn, cfg, arq)
    linhas = {l["cnpj"][:8]: l for l in buscar(conn, Filtros(uf="SP")).linhas}
    assert "10000001" not in linhas
    for basico in ("10000008", "10000004", "10000005"):
        assert linhas[basico]["referencia_conferir"] == 1 and linhas[basico]["referencia"] == 0
    assert linhas["10000002"]["referencia_conferir"] == 0


# ---- leitura: CSV, compatibilidade e avisos ------------------------------------------------------------------

def test_csv_ponto_e_virgula_utf8_com_bom(cfg, conn, tmp_path):
    texto = ("Razão Social;CNPJ\n"
             f"ACME FICTICIA COMPONENTES ELETRICOS LTDA;{fmt(cnpj_ficticio('10000001'))}\n"
             "\"ZETA FICTICIA; PECAS PARA VEICULOS LTDA\";\n")
    (tmp_path / "clientes.csv").write_bytes(b"\xef\xbb\xbf" + texto.encode("utf-8"))
    importar(conn, cfg, tmp_path / "clientes.csv")
    acme = linha_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")
    assert (acme["forma_confirmacao"], acme["cnpj_basico"]) == ("cnpj_planilha", "10000001")
    assert linha_de(conn, "ZETA FICTICIA; PECAS PARA VEICULOS LTDA") is not None
    assert conn.execute("SELECT codificacao FROM referencia_arquivo").fetchone()[0] == "utf-8"


def test_csv_virgula_cp1252_e_titulos_com_espacos(cfg, conn, tmp_path):
    texto = (" RAZAO  SOCIAL , cnpj \n"
             f"ZETA FICTICIA REFRIGERAÇÃO DE VEICULOS LTDA,{fmt(cnpj_ficticio('10000003'))}\n")
    (tmp_path / "clientes.csv").write_bytes(texto.encode("cp1252"))
    importar(conn, cfg, tmp_path / "clientes.csv")
    r = linha_de(conn, "ZETA FICTICIA REFRIGERAÇÃO DE VEICULOS LTDA")
    assert (r["cnpj_basico"], r["forma_confirmacao"]) == ("10000003", "cnpj_planilha")
    arq = conn.execute("SELECT codificacao, erros FROM referencia_arquivo").fetchone()
    assert arq["codificacao"] == "cp1252" and "Windows-1252" in arq["erros"]


def test_csv_sem_coluna_de_nome_e_invalido(cfg, conn, tmp_path):
    (tmp_path / "x.csv").write_text("Outra;CNPJ\nA;B\n", encoding="utf-8")
    with pytest.raises(R.ArquivoInvalido, match="razão social"):
        importar(conn, cfg, tmp_path / "x.csv")


def test_sem_coluna_cnpj_importa_por_nome_com_aviso(cfg, conn, tmp_path):
    arq = planilha(tmp_path, [("ACME FICTICIA COMPONENTES ELETRICOS LTDA",)], titulos=("Razão Social",))
    importar(conn, cfg, arq)
    acme = linha_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")
    assert (acme["status"], acme["forma_confirmacao"]) == ("confirmado", "nome")
    assert "Coluna de CNPJ não encontrada" in conn.execute("SELECT erros FROM referencia_arquivo").fetchone()[0]


def test_compatibilidade_txt_e_xlsx_antigo(cfg, conn, tmp_path):
    (tmp_path / "lista.txt").write_text("ACME FICTICIA COMPONENTES ELETRICOS LTDA\n", encoding="utf-8")
    importar(conn, cfg, tmp_path / "lista.txt")
    assert linha_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")["forma_confirmacao"] == "nome"
    antiga = planilha(tmp_path, [("x", "ZETA FICTICIA PECAS PARA VEICULOS LTDA")], nome="antiga.xlsx",
                      aba="Planilha1", titulos=("Outra coluna", "Cliente que já tiveram cotação"))
    importar(conn, cfg, antiga)                     # mesma origem: substitui a lista anterior
    assert conn.execute("SELECT COUNT(*) FROM referencia").fetchone()[0] == 1
    zeta = linha_de(conn, "ZETA FICTICIA PECAS PARA VEICULOS LTDA")
    assert (zeta["status"], zeta["forma_confirmacao"]) == ("confirmado", "nome")


# ---- migração: renomeia a origem sem perder dados e a lista nova substitui a antiga ------------------------------

def test_migracao_renomeia_origem_e_lista_nova_substitui_a_antiga(cfg, tmp_path):
    c = conectar(cfg.db_path)
    migrar(c, ate=13)
    assert versao_atual(c) == 13
    for basico, razao, fantasia, natureza in EMPRESAS:
        c.execute("INSERT INTO empresa (cnpj_basico, razao_social, natureza_juridica, porte, atualizado_em) "
                  "VALUES (?, ?, ?, '03', 'x')", (basico, razao, natureza))
        c.execute("INSERT INTO estabelecimento (cnpj, cnpj_basico, matriz_filial, nome_fantasia, situacao, uf, "
                  "cnae_principal, atualizado_em) VALUES (?, ?, '1', ?, '02', 'SP', '2945000', 'x')",
                  (basico + "000100", basico, fantasia or None))
        c.execute("INSERT INTO busca_fts (cnpj, razao_social, nome_fantasia) VALUES (?, ?, ?)",
                  (basico + "000100", razao, fantasia))
    # Lista antiga, como estava no banco em uso: origem "lista do Paulo", uma decisão manual e uma automática.
    c.execute("INSERT INTO referencia_arquivo (id, nome_arquivo, copia, origem, sha256, linhas) "
              "VALUES (1, 'antiga.txt', 'x', 'lista do Paulo', 'h', 3)")
    c.execute("INSERT INTO referencia (arquivo_id, linha, nome_original, nome_normalizado, origem, status, cnpj_basico, "
              "decisao, revisado_em) VALUES (1, 1, 'OMEGA FICTICIA ENGENHARIA LTDA', ?, 'lista do Paulo', 'confirmado', "
              "'10000005', 'manual', 'x')", (R.normalizar("OMEGA FICTICIA ENGENHARIA LTDA"),))
    c.execute("INSERT INTO referencia (arquivo_id, linha, nome_original, nome_normalizado, origem, status, cnpj_basico) "
              "VALUES (1, 2, 'ZETA FICTICIA PECAS PARA VEICULOS LTDA', ?, 'lista do Paulo', 'confirmado', '10000002')",
              (R.normalizar("ZETA FICTICIA PECAS PARA VEICULOS LTDA"),))
    c.execute("INSERT INTO referencia (arquivo_id, linha, nome_original, nome_normalizado, origem, status, cnpj_basico, "
              "decisao) VALUES (1, 3, 'SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA', ?, 'lista do Paulo', "
              "'confirmado', '10000010', 'manual')", (R.normalizar("SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA"),))
    estabs_antes = c.execute("SELECT COUNT(*) FROM estabelecimento").fetchone()[0]

    assert migrar(c) == ["0014_lista_clientes_cotados.sql"]
    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1          # religadas depois da migração
    assert c.execute("PRAGMA foreign_key_check").fetchone() is None
    assert c.execute("SELECT COUNT(*) FROM estabelecimento").fetchone()[0] == estabs_antes   # Receita intacta
    assert {r[0] for r in c.execute("SELECT origem FROM referencia_arquivo")} == {ORIGEM}
    linhas = c.execute("SELECT origem, forma_confirmacao FROM referencia ORDER BY linha").fetchall()
    assert [tuple(r) for r in linhas] == [(ORIGEM, "manual"), (ORIGEM, "nome"), (ORIGEM, "manual")]
    assert {"10000005", "10000002", "10000010"} <= {x[0] for x in c.execute("SELECT cnpj_basico FROM referencia_empresa")}
    with pytest.raises(Exception):                   # a origem antiga não é mais aceita
        c.execute("INSERT INTO referencia_arquivo (nome_arquivo, copia, origem, sha256, linhas) "
                  "VALUES ('a', 'b', 'lista do Paulo', 'h', 1)")

    # A lista nova (mesma origem) substitui a antiga; o CNPJ vence a decisão manual da OMEGA, com alerta;
    # a SIGMA vem sem CNPJ e mantém a decisão manual.
    arq = planilha(tmp_path, [("OMEGA FICTICIA ENGENHARIA LTDA", fmt(cnpj_ficticio("10000004"))),
                              ("SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", None)])
    R.importar(c, cfg.import_dir, arq, arq.name, ORIGEM)
    assert c.execute("SELECT COUNT(*) FROM referencia").fetchone()[0] == 2
    omega = linha_de(c, "OMEGA FICTICIA ENGENHARIA LTDA")
    assert (omega["cnpj_basico"], omega["forma_confirmacao"]) == ("10000004", "cnpj_planilha")
    assert "substituiu uma decisão manual" in omega["alerta"]
    sigma = linha_de(c, "SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA")
    assert (sigma["cnpj_basico"], sigma["decisao"]) == ("10000010", "manual")
    assert linha_de(c, "ZETA FICTICIA PECAS PARA VEICULOS LTDA") is None
    c.close()


# ---- telas ----------------------------------------------------------------------------------------------------

def test_telas_relatorio_filtro_alerta_revisao_e_busca(cfg, conn, tmp_path):
    c = novo_cliente(cfg)
    criar_usuario(c)
    fazer_login(c)
    pagina = c.get("/importacao").text
    token = csrf(pagina)
    assert f'<option value="{ORIGEM}">{ORIGEM}</option>' in pagina          # origem padrão = primeira opção
    arq = planilha(tmp_path, [
        ("ACME FICTICIA COMPONENTES ELETRICOS LTDA", fmt(cnpj_ficticio("10000001"))),
        ("NOME TOTALMENTE OUTRO FICTICIO LTDA", fmt(cnpj_ficticio("10000004"))),
        ("SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", "11.111.111/1111-11"),
    ])
    r = c.post("/importacao/enviar", data={"csrf_token": token},       # sem origem: usa a padrão
               files={"arquivo": ("CLIENTES JÁ COTADOS.xlsx", io.BytesIO(arq.read_bytes()), "application/octet-stream")})
    assert r.headers["location"].endswith("importado")
    assert {x[0] for x in conn.execute("SELECT origem FROM referencia")} == {ORIGEM}

    pagina = c.get("/importacao").text
    for rotulo in ("confirmados pelo CNPJ", "confirmados pelo nome", "CNPJs inválidos", 'alertas "conferir"'):
        assert rotulo in pagina
    com_alerta = c.get("/importacao?status=alerta").text
    assert "Com alerta (2)" in com_alerta
    assert "NOME TOTALMENTE OUTRO FICTICIO LTDA" in com_alerta and "SIGMA FICTICIA" in com_alerta
    assert "ACME FICTICIA COMPONENTES" not in com_alerta

    ref_id = linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")["id"]
    revisao = c.get(f"/importacao/revisar/{ref_id}").text
    assert fmt(cnpj_ficticio("10000004")) in revisao and "Conferir:" in revisao and "pelo CNPJ da planilha" in revisao
    busca = c.get("/busca?uf=SP").text
    assert "lista de clientes: conferir" in busca
    assert "Lista de Clientes já cotados: conferir" in c.get("/empresa/10000004000100").text

    r = c.post(f"/importacao/revisar/{ref_id}/conferido", data={"csrf_token": token})
    assert r.headers["location"].endswith("conferido")
    assert linha_de(conn, "NOME TOTALMENTE OUTRO FICTICIO LTDA")["alerta"] is None
    assert c.post(f"/importacao/revisar/{ref_id}/conferido", data={}).status_code == 403
    assert "Lista de Clientes já cotados: conferir" not in c.get("/empresa/10000004000100").text
