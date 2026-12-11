# 06 — Lista de Clientes já cotados (lista de referência)

> Este documento contém **apenas contagens e categorias**. Nenhum nome ou CNPJ da lista aparece aqui, por regra
> (seção 6.11). O arquivo real fica em `data/import/` (no Windows: `%LOCALAPPDATA%\EspacoAlarcon\import\`), fora do Git.

A origem antes chamada "lista do Paulo" passou a se chamar **"Lista de Clientes já cotados"** (migração 0014): é a
mesma lista, agora vinda do sistema de cotação com a **razão social e o CNPJ lado a lado**, e substitui a antiga.
A outra origem ("apresentação") não mudou.

## Formato aceito

| Arquivo | Colunas | Como é lida |
|---|---|---|
| `.xlsx` ou `.csv` do sistema de cotação | **"Razão Social"** (coluna A) e **"CNPJ"** (coluna B) | CNPJ válido confirma direto; o resto, pelo nome |
| `.xlsx` exportado do ERP | "Nome PN", "CNPJ/CPF - Padrão", "Estado", "Cidade" | igual; UF/cidade desempatam nomes |
| `.xlsx` antigo | "Cliente que já tiveram cotação" | só pelo nome |
| `.txt` | um nome por linha | só pelo nome |

- Os títulos são comparados sem acento, sem diferença de maiúsculas e sem espaços extras. Os aceitos ficam em
  constantes no topo de `src/espaco_alarcon/domain/referencia.py` (`COLUNA_RAZAO_SOCIAL`, `COLUNA_CNPJ`, `COLUNAS`).
- CSV: separador `;` ou `,` (detectado pelo cabeçalho); UTF-8 com ou sem BOM; senão Windows-1252, com aviso.
- No `.xlsx`, a aba "Planilha1" é lida primeiro (formato antigo); nas demais planilhas, a primeira aba com uma coluna
  de nome reconhecida.
- Sem coluna de CNPJ, a lista é importada só pelo nome e a tela mostra um aviso.

## Regras por linha

| Situação do CNPJ | Resultado | Forma da confirmação | Alerta |
|---|---|---|---|
| Válido (numérico ou alfanumérico), empresa na base | Confirmado | `cnpj_planilha` | "Conferir" se razão social **e** nome fantasia tiverem nota < 60 contra o nome da linha |
| Válido, empresa fora da base filtrada | Confirmado (fica fora dos leads mesmo assim) | `cnpj_planilha` | — |
| Inválido (dígitos não conferem) | Conciliação pelo nome | `nome` se confirmado | "CNPJ inválido" |
| Vazio | Conciliação pelo nome | `nome` se confirmado | — |
| CPF (11 dígitos) | Conciliação pelo nome; **o CPF não é gravado** (LGPD); marcado como pessoa física | `nome` se confirmado | — |

- **Duplicados:** linhas com o mesmo CNPJ básico (8 primeiros caracteres) são o mesmo cliente (matriz e filiais): as
  seguintes ficam "duplicado" da primeira. Sem CNPJ, a duplicidade é pelo nome normalizado.
- **Prioridade:** o CNPJ válido da planilha **vence** decisões manuais anteriores e o "Não é esta empresa". Quando
  substitui uma decisão diferente, a linha ganha um alerta dizendo isso. Linhas sem CNPJ válido mantêm as decisões
  manuais (pelo nome).
- **Conferido:** na revisão, "Conferido: a empresa está certa" resolve o alerta; reimportar a mesma lista não o
  traz de volta (a não ser que surja informação nova, como uma decisão manual substituída).

## Busca: alerta e pendência continuam aparecendo

Uma empresa só sai da busca de leads novos quando a linha da lista está **confirmada e sem alerta**. Ficam na busca,
com a etiqueta **"lista de clientes: conferir"** (e um aviso na ficha com o link para a revisão):

- empresas de linhas confirmadas **com alerta**;
- candidatos fortes (nota ≥ 80) de linhas **Provável** ou **Ambíguo**.

Depois da importação, o índice de compatibilidade fica marcado como desatualizado, como antes.

## Resultado com a lista real (11/12/2026, base da Receita 11/2026)

Medido numa cópia do banco, antes de publicar a mudança:

| Item | Quantidade |
|---|---|
| Linhas do arquivo | 4.513 |
| Clientes únicos (após juntar matriz/filiais e repetidos) | 4.030 |
| Linhas com CNPJ válido | 4.428 |
| Linhas com CPF (não gravado) | 74 |
| Linhas com CNPJ inválido | 1 |
| Linhas sem CNPJ | 10 |
| Confirmados pelo CNPJ | 3.945 (1.101 deles fora da base filtrada) |
| Confirmados pelo nome | 8 |
| Alertas "conferir" (nome bem diferente do CNPJ) | 135 |
| Pendências (Provável + Ambíguo + Não encontrado) | 77 (5 + 7 + 65) |
| Empresas fora dos leads novos | 3.818 |
| Empresas marcadas "conferir" na busca | 194 |

A migração 0014 levou cerca de 6 s nesse banco (4.513 linhas da lista, 1,67 milhão de estabelecimentos) e não alterou
nenhuma tabela da Receita. A velocidade da busca ficou igual.

---

# Histórico — análise da primeira lista (só nomes)


> Este documento contém **apenas contagens e categorias**. Nenhum nome da lista aparece aqui, por regra (seção 6.11).
> O arquivo fica em `data/import/clientes-ja-atendidos.txt`, fora do Git.

**Análise feita em:** 22/10/2026, sobre o arquivo digitado pelo usuário e gravado como UTF-8.

| Item | Resultado |
|---|---|
| Linhas | 207 |
| Linhas vazias | 0 |
| Codificação | UTF-8 sem BOM (13 linhas com acentos: Ç, Ã, É, Ô) |
| Linhas com espaços duplos | 5 |
| Nomes únicos após normalização simples (acentos, caixa, pontuação, espaços) | 205 |
| Duplicados evidentes | 2 pares (um só difere por espaço duplo; outro por pontuação e acento) |
| Mesmo radical, empresas diferentes | 1 grupo de 3 razões sociais distintas (não unificar); 1 par que compartilha um sobrenome (não unificar) |
| Provavelmente nome de pessoa física / empresário individual | ~7 (tratar como dado pessoal — seção 9) |
| Órgão público | 1 (município) |
| Consórcios | 2 |
| Cooperativas | 3 |
| Em recuperação judicial (sufixo no nome) | 1 |
| Nomes truncados no fim (`L`, `LT`, `EIRE`) | 3 |
| SPEs / incorporadoras / fundos imobiliários | ~10 (compradores ligados a obra — avaliar se entram no perfil ideal) |
| Abreviações a expandir | IND, COM, MAT/MATS, ELET/ELETS, COMPON, P/, REFR, INSTAL, CONSTR, SIST, RASTREAM, MONITORAM |

## Consequências para a Sprint 3

- Todos os casos obrigatórios da seção 6.6 do prompt existem na lista real → viram testes com **nomes fictícios equivalentes**.
- A normalização precisa expandir as abreviações acima e remover sufixos societários antes de comparar.
- A conciliação só achará empresas cujo CNAE/UF foi importado. Como a lista inclui alimentos, têxtil, farmacêutico,
  vestuário, logística e incorporação imobiliária, **parte dos nomes não estará na base filtrada**: para eles, o
  relatório oferecerá consulta pontual por CNPJ ou cadastro manual.
