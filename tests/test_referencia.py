"""Lista de referência e conciliação — somente nomes fictícios (seção 6.6 do prompt)."""

import io

import pytest
from openpyxl import Workbook

from espaco_alarcon.db import conectar, migrar
from espaco_alarcon.domain import referencia as R
from espaco_alarcon.domain.busca import Filtros, buscar

from conftest import criar_usuario, csrf, fazer_login, novo_cliente

EMPRESAS = [
    # cnpj_basico, razão social, nome fantasia, natureza
    ("10000001", "ACME FICTICIA COMPONENTES ELETRICOS LTDA", "ACME", "2062"),
    ("10000002", "ZETA FICTICIA PECAS PARA VEICULOS LTDA", "", "2062"),
    ("10000003", "ZETA FICTICIA REFRIGERACAO DE VEICULOS LTDA", "", "2062"),
    ("10000004", "OMEGA FICTICIA ENGENHARIA LTDA", "", "2062"),
    ("10000005", "OMEGA FICTICIA ENGENHARIA LTDA", "", "2062"),       # homônima: ambíguo
    ("10000006", "JOAO FICTICIO DE SOUZA", "", "2135"),               # empresário individual
    ("10000007", "MUNICIPIO DE CIDADE FICTICIA", "", "1244"),
    ("10000008", "TECALFIC SISTEMAS LTDA", "", "2062"),
    ("10000009", "LUMEN FICTICIA INDUSTRIA E COMERCIO DE MATERIAIS ELETRICOS LTDA", "", "2062"),
    ("10000010", "SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", "", "2062"),
]


@pytest.fixture
def conn(cfg):
    c = conectar(cfg.db_path)
    migrar(c)
    for basico, razao, fantasia, natureza in EMPRESAS:
        cnpj = basico + "000100"
        c.execute("INSERT INTO empresa (cnpj_basico, razao_social, natureza_juridica, porte, atualizado_em) "
                  "VALUES (?, ?, ?, '03', 'x')", (basico, razao, natureza))
        c.execute("INSERT INTO estabelecimento (cnpj, cnpj_basico, matriz_filial, nome_fantasia, situacao, uf, "
                  "cnae_principal, atualizado_em) VALUES (?, ?, '1', ?, '02', 'SP', '2945000', 'x')",
                  (cnpj, basico, fantasia or None))
        c.execute("INSERT INTO estabelecimento_cnae VALUES (?, '2945000', 1)", (cnpj,))
        c.execute("INSERT INTO busca_fts (cnpj, razao_social, nome_fantasia) VALUES (?, ?, ?)", (cnpj, razao, fantasia))
    yield c
    c.close()


def lista(tmp_path, linhas, nome="lista.txt", codificacao="utf-8"):
    p = tmp_path / nome
    p.write_bytes("\n".join(linhas).encode(codificacao))
    return p


def status_de(conn, nome):
    return conn.execute("SELECT status, cnpj_basico FROM referencia WHERE nome_original = ?", (nome,)).fetchone()


def test_normalizacao():
    assert R.normalizar("ACME IND. E COM. DE MAT. ELET. LTDA - ME") == \
        R.normalizar("Acme Indústria e Comércio de Materiais Elétricos")
    assert R.normalizar("ZETA PECAS P/VEICULOS EIRELI") == R.normalizar("ZETA PEÇAS PARA VEÍCULOS LTDA")
    assert R.normalizar("ACME  FICTICIA   S/A") == R.normalizar("ACME FICTICIA S.A.")
    assert R.normalizar("ACME FICTICIA EM RECUPERACAO JUDICIAL") == R.normalizar("ACME FICTICIA")
    assert R.normalizar("ACME COMPONENTES ELETRONICOS L") == R.normalizar("ACME COMPONENTES ELETRONICOS LTDA")
    assert R.normalizar("PARA FICTICIA SOLAR") .startswith("PARA ")


def test_pessoa_fisica():
    assert R.parece_pessoa("JOAO FICTICIO DE SOUZA - ME")
    assert R.parece_pessoa("I. FICTICIUS")
    assert not R.parece_pessoa("ACME FICTICIA ENGENHARIA LTDA")
    assert not R.parece_pessoa("ZETA FICTICIA PECAS PARA VEICULOS LTDA")


def test_validar_cnpj():
    assert R.validar_cnpj("11.222.333/0001-81") and not R.validar_cnpj("11.222.333/0001-82")
    assert R.validar_cnpj("12.ABC.345/01DE-35")
    assert not R.validar_cnpj("00000000000000") and not R.validar_cnpj("123")


def test_conciliacao_casos_obrigatorios(cfg, conn, tmp_path):
    nomes = [
        "ACME FICTICIA COMPONENTES ELETRICOS LTDA",
        "ACME  FICTICIA COMPONENTES ELETRICOS LTDA.",            # mesma empresa, outra grafia -> duplicado
        "ZETA FICTICIA PECAS P/VEICULOS LTDA",                   # mesmo radical, empresas distintas
        "ZETA FICTICIA REFRIGERAÇÃO DE VEICULOS LTDA",
        "OMEGA FICTICIA ENGENHARIA LTDA",                        # duas homônimas -> ambíguo
        "JOAO FICTICIO DE SOUZA - ME",                           # pessoa
        "MUNICIPIO DE CIDADE FICTICIA",                          # órgão público
        "TECAL FICTICIA SISTEMAS LTDA",                          # parecido com TECALFIC, marca diferente
        "LUMEN FICTICIA IND E COM DE MAT ELETRICOS L",           # abreviado e truncado
        "EMPRESA QUE NAO EXISTE NA BASE LTDA",
    ]
    R.importar(conn, cfg.import_dir, lista(tmp_path, nomes), "lista.txt", "Lista de Clientes já cotados")
    assert tuple(status_de(conn, nomes[0])) == ("confirmado", "10000001")
    dup = conn.execute("SELECT status, duplicado_de FROM referencia WHERE nome_original = ?", (nomes[1],)).fetchone()
    assert dup["status"] == "duplicado" and dup["duplicado_de"] is not None
    assert tuple(status_de(conn, nomes[2])) == ("confirmado", "10000002")
    assert tuple(status_de(conn, nomes[3])) == ("confirmado", "10000003")
    assert tuple(status_de(conn, nomes[4])) == ("ambiguo", None)
    pessoa = conn.execute("SELECT status, pessoa_fisica_provavel FROM referencia WHERE nome_original = ?",
                          (nomes[5],)).fetchone()
    assert tuple(pessoa) == ("confirmado", 1)
    assert tuple(status_de(conn, nomes[6])) == ("confirmado", "10000007")
    assert status_de(conn, nomes[7])["status"] != "confirmado"
    assert tuple(status_de(conn, nomes[8])) == ("confirmado", "10000009")
    assert status_de(conn, nomes[9])["status"] == "nao_encontrado"
    rel = R.relatorio(conn)
    assert rel["linhas"] == 10 and rel["unicos"] == 9 and rel["por_status"]["duplicado"] == 1


def test_referencia_fica_fora_da_busca(cfg, conn, tmp_path):
    R.importar(conn, cfg.import_dir, lista(tmp_path, ["ACME FICTICIA COMPONENTES ELETRICOS LTDA"]), "l.txt",
               "Lista de Clientes já cotados")
    padrao = {l["cnpj"] for l in buscar(conn, Filtros(uf="SP")).linhas}
    assert "10000001000100" not in padrao
    todas = buscar(conn, Filtros(uf="SP", incluir_referencia=True)).linhas
    acme = next(l for l in todas if l["cnpj"] == "10000001000100")
    assert acme["referencia"] == 1


def test_decisoes_manuais_sobrevivem_a_reimportacao(cfg, conn, tmp_path):
    nomes = ["OMEGA FICTICIA ENGENHARIA LTDA", "SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", "XPTO INEXISTENTE"]
    R.importar(conn, cfg.import_dir, lista(tmp_path, nomes), "l.txt", "Lista de Clientes já cotados")
    ids = {r["nome_original"]: r["id"] for r in conn.execute("SELECT id, nome_original FROM referencia")}
    R.escolher(conn, ids[nomes[0]], "10000005")
    R.rejeitar(conn, ids[nomes[1]], "10000010")
    assert R.informar_cnpj(conn, ids[nomes[2]], "11.222.333/0001-81") == "fora_da_base"
    with pytest.raises(ValueError):
        R.informar_cnpj(conn, ids[nomes[2]], "11.222.333/0001-00")

    R.importar(conn, cfg.import_dir, lista(tmp_path, nomes), "l.txt", "Lista de Clientes já cotados")
    assert tuple(status_de(conn, nomes[0])) == ("confirmado", "10000005")
    assert status_de(conn, nomes[1])["status"] == "nao_encontrado"   # o único candidato foi rejeitado
    r = conn.execute("SELECT status, cnpj_informado FROM referencia WHERE nome_original = ?", (nomes[2],)).fetchone()
    assert tuple(r) == ("confirmado", "11222333000181")
    assert "11222333" in {x[0] for x in conn.execute("SELECT cnpj_basico FROM referencia_empresa")}


def test_original_nao_e_alterado_e_copia_criada(cfg, conn, tmp_path):
    original = lista(tmp_path, ["ACME FICTICIA COMPONENTES ELETRICOS LTDA"])
    antes = original.read_bytes()
    R.importar(conn, cfg.import_dir, original, "l.txt", "Lista de Clientes já cotados")
    assert original.read_bytes() == antes
    copias = list((cfg.import_dir / "copias").iterdir())
    assert len(copias) == 1 and copias[0].read_bytes() == antes


def test_arquivo_cp1252_e_estruturas_invalidas(cfg, conn, tmp_path):
    R.importar(conn, cfg.import_dir, lista(tmp_path, ["ZETA FICTICIA REFRIGERAÇÃO DE VEICULOS LTDA"],
                                           codificacao="cp1252"), "l.txt", "Lista de Clientes já cotados")
    arq = conn.execute("SELECT codificacao, erros FROM referencia_arquivo").fetchone()
    assert arq["codificacao"] == "cp1252" and "Windows-1252" in arq["erros"]
    assert status_de(conn, "ZETA FICTICIA REFRIGERAÇÃO DE VEICULOS LTDA")["status"] == "confirmado"
    with pytest.raises(R.ArquivoInvalido):
        R.importar(conn, cfg.import_dir, lista(tmp_path, ["", "  "]), "v.txt", "Lista de Clientes já cotados")
    with pytest.raises(R.ArquivoInvalido):
        R.importar(conn, cfg.import_dir, lista(tmp_path, ["x"], nome="l.csv"), "l.csv", "Lista de Clientes já cotados")
    binario = tmp_path / "b.txt"
    binario.write_bytes(b"\x00\x01\x02")
    with pytest.raises(R.ArquivoInvalido):
        R.importar(conn, cfg.import_dir, binario, "b.txt", "Lista de Clientes já cotados")


def test_planilha(cfg, conn, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Planilha1"
    ws.append(["Outra coluna", "Cliente que já tiveram cotação"])
    ws.append(["x", "ACME FICTICIA COMPONENTES ELETRICOS LTDA"])
    ws.append(["y", None])
    ws.append(["z", "ZETA FICTICIA PECAS PARA VEICULOS LTDA"])
    wb.save(tmp_path / "clientes.xlsx")
    R.importar(conn, cfg.import_dir, tmp_path / "clientes.xlsx", "clientes.xlsx", "Lista de Clientes já cotados")
    assert conn.execute("SELECT COUNT(*) FROM referencia").fetchone()[0] == 2
    assert conn.execute("SELECT linha FROM referencia ORDER BY linha").fetchall()[1][0] == 4

    wb2 = Workbook()
    wb2.active.append(["Nome errado"])
    wb2.active.append(["ACME"])
    wb2.save(tmp_path / "errada.xlsx")
    with pytest.raises(R.ArquivoInvalido, match="Coluna"):
        R.importar(conn, cfg.import_dir, tmp_path / "errada.xlsx", "errada.xlsx", "Lista de Clientes já cotados")
    (tmp_path / "falsa.xlsx").write_text("não é planilha")
    with pytest.raises(R.ArquivoInvalido):
        R.importar(conn, cfg.import_dir, tmp_path / "falsa.xlsx", "falsa.xlsx", "Lista de Clientes já cotados")


def test_telas_importacao_e_revisao(cfg, conn):
    c = novo_cliente(cfg)
    criar_usuario(c)
    fazer_login(c)
    r = c.get("/importacao")
    token = csrf(r.text)
    conteudo = "ACME FICTICIA COMPONENTES ELETRICOS LTDA\nOMEGA FICTICIA ENGENHARIA LTDA\n".encode()
    r = c.post("/importacao/enviar", data={"csrf_token": token, "origem": "Lista de Clientes já cotados"},
               files={"arquivo": ("lista.txt", io.BytesIO(conteudo), "text/plain")})
    assert r.status_code == 303 and r.headers["location"].endswith("importado")
    assert c.post("/importacao/enviar", data={"origem": "Lista de Clientes já cotados"},
                  files={"arquivo": ("lista.txt", io.BytesIO(conteudo), "text/plain")}).status_code == 403
    r = c.get("/importacao")
    assert "Pendências (1)" in r.text and "OMEGA FICTICIA ENGENHARIA LTDA" in r.text
    ref_id = conn.execute("SELECT id FROM referencia WHERE nome_original LIKE 'OMEGA%'").fetchone()[0]
    r = c.get(f"/importacao/revisar/{ref_id}")
    assert r.status_code == 200 and r.text.count("É esta") == 2
    r = c.post(f"/importacao/revisar/{ref_id}/escolher", data={"csrf_token": token, "cnpj_basico": "10000004"})
    assert r.status_code == 303
    assert status_de(conn, "OMEGA FICTICIA ENGENHARIA LTDA")["cnpj_basico"] == "10000004"
    r = c.post(f"/importacao/revisar/{ref_id}/cnpj", data={"csrf_token": token, "cnpj": "123"})
    assert "cnpj_invalido" in r.headers["location"]
    assert c.post(f"/importacao/revisar/{ref_id}/escolher",
                  data={"csrf_token": token, "cnpj_basico": "99999999"}).status_code == 400
    r = c.post("/importacao/enviar", data={"csrf_token": token},
               files={"arquivo": ("x.exe", io.BytesIO(b"MZ"), "application/octet-stream")})
    assert "erro" in r.headers["location"]
    assert c.get("/empresa/10000001000100").text.count("lista de referência") == 1


# ---- planilha exportada do ERP (CNPJ, UF, cidade) ------------------------------------------------

CABECALHO_ERP = ["Cód PN", "Nome PN", "Nome fantasia", "CNPJ/CPF - Padrão", "E-mail", "Estado", "Cidade", "Ativo"]


def cnpj_ficticio(basico: str, ordem: str = "0001") -> str:
    """CNPJ com dígitos verificadores corretos para uma raiz fictícia."""
    base = basico + ordem
    valores = [int(c) for c in base]
    for pesos in ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]):
        resto = sum(v * p for v, p in zip(valores, pesos)) % 11
        valores.append(0 if resto < 2 else 11 - resto)
    return "".join(map(str, valores))


def fmt(cnpj: str) -> str:
    return f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"


def planilha_erp(tmp_path, linhas, aba="cliente já cotados", nome="erp.xlsx"):
    wb = Workbook()
    ws = wb.active
    ws.title = aba
    ws.append(CABECALHO_ERP)
    for i, (nome_pn, doc, estado, cidade) in enumerate(linhas, start=1):
        ws.append([f"C{i:06d}", nome_pn, "", doc, "contato@exemplo.invalid", estado, cidade, "Sim"])
    wb.save(tmp_path / nome)
    return tmp_path / nome


def linha_de(conn, nome):
    return conn.execute("SELECT * FROM referencia WHERE nome_original = ?", (nome,)).fetchone()


def test_planilha_erp_concilia_pelo_cnpj(cfg, conn, tmp_path):
    fora = cnpj_ficticio("01234567")
    arq = planilha_erp(tmp_path, [
        ("ACME (NOME DIFERENTE NO ERP)", fmt(cnpj_ficticio("10000001")), "São Paulo", "SAO PAULO"),
        ("ACME FILIAL SUL", fmt(cnpj_ficticio("10000001", "0002")), "Paraná", "CURITIBA"),   # mesma raiz
        ("OMEGA FICTICIA ENGENHARIA LTDA", fmt(cnpj_ficticio("10000005")), "São Paulo", ""), # homônima resolvida
        ("EMPRESA FORA DA BASE LTDA", int(fora), "Bahia", "SALVADOR"),                      # número sem zero à esquerda
        ("JOAO FICTICIO DE SOUZA", "123.456.789-09", "São Paulo", ""),                     # CPF: não guardar
        ("ZETA FICTICIA PECAS PARA VEICULOS LTDA", fmt(cnpj_ficticio("10000002")), "São Paulo", ""),
        ("ZETA FICTICIA PECAS P/ VEICULOS", "", "São Paulo", ""),                           # mesmo nome, sem CNPJ
        ("SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA", "11.111.111/1111-11", "São Paulo", ""),  # inválido
    ])
    R.importar(conn, cfg.import_dir, arq, "erp.xlsx", "Lista de Clientes já cotados")

    acme = linha_de(conn, "ACME (NOME DIFERENTE NO ERP)")
    assert (acme["status"], acme["cnpj_basico"], acme["uf_planilha"]) == ("confirmado", "10000001", "SP")
    filial = linha_de(conn, "ACME FILIAL SUL")
    assert filial["status"] == "duplicado" and filial["duplicado_de"] == acme["id"]
    assert tuple(status_de(conn, "OMEGA FICTICIA ENGENHARIA LTDA")) == ("confirmado", "10000005")
    fora_base = linha_de(conn, "EMPRESA FORA DA BASE LTDA")
    assert (fora_base["status"], fora_base["cnpj_basico"], fora_base["cnpj_planilha"]) == ("confirmado", None, fora)
    excluidas = {x[0] for x in conn.execute("SELECT cnpj_basico FROM referencia_empresa")}
    assert {"10000005", "10000002", "01234567"} <= excluidas
    assert "10000004" not in excluidas                # a outra homônima continua como lead possível
    # Nome da lista bem diferente do nome deste CNPJ na Receita: confirmado, mas com alerta e ainda na busca.
    assert acme["alerta"] == R.ALERTA_CONFERIR and acme["forma_confirmacao"] == "cnpj_planilha"
    assert "10000001" not in excluidas
    assert "10000001" in {x[0] for x in conn.execute("SELECT cnpj_basico FROM referencia_conferir")}

    pessoa = linha_de(conn, "JOAO FICTICIO DE SOUZA")
    assert pessoa["cnpj_planilha"] is None and pessoa["pessoa_fisica_provavel"] == 1
    assert "12345678909" not in " ".join(str(v) for v in dict(pessoa).values())

    sem_cnpj = linha_de(conn, "ZETA FICTICIA PECAS P/ VEICULOS")
    assert sem_cnpj["status"] == "duplicado"
    assert sem_cnpj["duplicado_de"] == linha_de(conn, "ZETA FICTICIA PECAS PARA VEICULOS LTDA")["id"]
    sigma = linha_de(conn, "SIGMA FICTICIA COMERCIO DE MATERIAL ELETRICO LTDA")
    assert (sigma["cnpj_planilha"], sigma["status"], sigma["cnpj_basico"]) == (None, "confirmado", "10000010")

    erros = conn.execute("SELECT erros FROM referencia_arquivo").fetchone()[0]
    assert "CPF" in erros and "inválido" in erros
    rel = R.relatorio(conn)
    assert rel["por_forma"]["cnpj_planilha"] == 4 and rel["fora_da_base"] == 1
    assert rel["cnpj_invalido"] == 1 and rel["alerta_conferir"] == 1


def test_nomes_iguais_com_cnpjs_diferentes_nao_sao_duplicados(cfg, conn, tmp_path):
    arq = planilha_erp(tmp_path, [
        ("OMEGA FICTICIA ENGENHARIA LTDA", fmt(cnpj_ficticio("10000004")), "São Paulo", ""),
        ("OMEGA FICTICIA ENGENHARIA LTDA", fmt(cnpj_ficticio("10000005")), "São Paulo", ""),
    ])
    R.importar(conn, cfg.import_dir, arq, "erp.xlsx", "Lista de Clientes já cotados")
    linhas = conn.execute("SELECT status, cnpj_basico FROM referencia ORDER BY linha").fetchall()
    assert [tuple(l) for l in linhas] == [("confirmado", "10000004"), ("confirmado", "10000005")]


def test_uf_desempata_e_rebaixa_conciliacao_por_nome(cfg, conn, tmp_path):
    conn.execute("UPDATE estabelecimento SET uf = 'RJ' WHERE cnpj_basico = '10000005'")
    arq = planilha_erp(tmp_path, [
        ("OMEGA FICTICIA ENGENHARIA LTDA", "", "Rio de Janeiro", ""),
        ("ACME FICTICIA COMPONENTES ELETRICOS LTDA", "", "Bahia", ""),
    ])
    R.importar(conn, cfg.import_dir, arq, "erp.xlsx", "Lista de Clientes já cotados")
    assert tuple(status_de(conn, "OMEGA FICTICIA ENGENHARIA LTDA")) == ("confirmado", "10000005")
    assert status_de(conn, "ACME FICTICIA COMPONENTES ELETRICOS LTDA")["status"] == "provavel"


def test_cnpj_da_planilha_vence_o_descarte_na_reimportacao(cfg, conn, tmp_path):
    linhas = [("ACME FICTICIA COMPONENTES ELETRICOS LTDA", fmt(cnpj_ficticio("10000010")), "São Paulo", "")]
    R.importar(conn, cfg.import_dir, planilha_erp(tmp_path, linhas), "erp.xlsx", "Lista de Clientes já cotados")
    ref_id = linha_de(conn, linhas[0][0])["id"]
    assert status_de(conn, linhas[0][0])["cnpj_basico"] == "10000010"
    R.rejeitar(conn, ref_id, "10000010")
    assert tuple(status_de(conn, linhas[0][0])) == ("confirmado", "10000001")   # na hora, volta a valer o nome
    # Ao importar de novo, o CNPJ da planilha prevalece, com alerta para a pessoa conferir.
    R.importar(conn, cfg.import_dir, planilha_erp(tmp_path, linhas), "erp.xlsx", "Lista de Clientes já cotados")
    nova = linha_de(conn, linhas[0][0])
    assert (nova["status"], nova["cnpj_basico"], nova["forma_confirmacao"]) == ("confirmado", "10000010", "cnpj_planilha")
    assert R.ALERTA_REJEITADO_SUBSTITUIDO in nova["alerta"]
    assert conn.execute("SELECT COUNT(*) FROM referencia_rejeitada").fetchone()[0] == 0


def test_relatorio_aponta_lead_que_ja_e_cliente(cfg, conn, tmp_path):
    from espaco_alarcon.domain import leads
    leads.salvar(conn, "10000001000100")
    leads.salvar(conn, "10000004000100")
    arq = planilha_erp(tmp_path, [("ACME", fmt(cnpj_ficticio("10000001")), "São Paulo", "")])
    R.importar(conn, cfg.import_dir, arq, "erp.xlsx", "Lista de Clientes já cotados")
    assert [l["cnpj"] for l in R.relatorio(conn)["leads_ja_clientes"]] == ["10000001000100"]


def test_tela_importa_planilha_erp(cfg, conn, tmp_path):
    from espaco_alarcon.domain import leads
    leads.salvar(conn, "10000001000100")
    c = novo_cliente(cfg)
    criar_usuario(c)
    fazer_login(c)
    token = csrf(c.get("/importacao").text)
    arq = planilha_erp(tmp_path, [("ACME", fmt(cnpj_ficticio("10000001")), "São Paulo", "SAO PAULO"),
                                  ("CLIENTE PESSOA", "123.456.789-09", "Bahia", "")])
    r = c.post("/importacao/enviar", data={"csrf_token": token, "origem": "Lista de Clientes já cotados"},
               files={"arquivo": ("CLIENTES JÁ COTADOS.xlsx", io.BytesIO(arq.read_bytes()), "application/octet-stream")})
    assert r.headers["location"].endswith("importado")
    pagina = c.get("/importacao?status=todos").text
    assert "confirmados pelo CNPJ" in pagina and "já estão na lista de referência" in pagina
    ref_id = linha_de(conn, "ACME")["id"]
    assert "pelo CNPJ da planilha" in c.get(f"/importacao/revisar/{ref_id}").text
