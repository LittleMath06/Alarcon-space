-- sem-chaves-estrangeiras
-- 0014 — "Lista de Clientes já cotados": razão social + CNPJ vindos do sistema de cotação.
-- Roda com as chaves estrangeiras desligadas (o executor confere a integridade antes de gravar): recriar
-- referencia_arquivo com elas ligadas apagaria em cascata todas as linhas de referencia.
-- Não mexe em nenhuma tabela da Receita.

-- 1) Origem renomeada. A regra CHECK da origem só muda recriando a tabela (procedimento do SQLite).
CREATE TABLE referencia_arquivo_nova (
    id            INTEGER PRIMARY KEY,
    nome_arquivo  TEXT NOT NULL,
    copia         TEXT NOT NULL,
    origem        TEXT NOT NULL CHECK (origem IN ('Lista de Clientes já cotados', 'apresentação')),
    sha256        TEXT NOT NULL,
    codificacao   TEXT,
    linhas        INTEGER NOT NULL,
    erros         TEXT,
    importado_em  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
INSERT INTO referencia_arquivo_nova (id, nome_arquivo, copia, origem, sha256, codificacao, linhas, erros, importado_em)
SELECT id, nome_arquivo, copia,
       CASE origem WHEN 'lista do Paulo' THEN 'Lista de Clientes já cotados' ELSE origem END,
       sha256, codificacao, linhas, erros, importado_em
FROM referencia_arquivo;
DROP TABLE referencia_arquivo;
ALTER TABLE referencia_arquivo_nova RENAME TO referencia_arquivo;

UPDATE referencia SET origem = 'Lista de Clientes já cotados' WHERE origem = 'lista do Paulo';

-- 2) Como a linha foi confirmada e alertas para revisão.
ALTER TABLE referencia ADD COLUMN forma_confirmacao TEXT
    CHECK (forma_confirmacao IS NULL OR forma_confirmacao IN ('cnpj_planilha', 'nome', 'manual'));
ALTER TABLE referencia ADD COLUMN alerta_importacao TEXT;   -- fixado na importação (CNPJ inválido, decisão substituída)
ALTER TABLE referencia ADD COLUMN alerta TEXT;              -- texto completo mostrado na tela (importação + conferência)
ALTER TABLE referencia ADD COLUMN conferido_em TEXT;        -- usuário conferiu a linha: alertas resolvidos
CREATE INDEX idx_referencia_alerta ON referencia(alerta) WHERE alerta IS NOT NULL;

UPDATE referencia SET forma_confirmacao = CASE
    WHEN decisao = 'manual' THEN 'manual'
    WHEN cnpj_planilha IS NOT NULL THEN 'cnpj_planilha'
    ELSE 'nome' END
WHERE status = 'confirmado';

-- Mesmo texto de ALERTA_CONFERIR em domain/referencia.py (a próxima conciliação o reescreve de qualquer forma).
UPDATE referencia SET alerta = 'Conferir: o nome na lista é bem diferente da razão social e do nome fantasia deste CNPJ na Receita.'
WHERE status = 'confirmado' AND decisao = 'automatica' AND cnpj_planilha IS NOT NULL AND cnpj_basico IS NOT NULL
  AND melhor_score < 60;

-- 3) Empresas fora dos leads novos: só as confirmadas SEM alerta. As com alerta continuam na busca para conferência.
DROP VIEW referencia_empresa;
CREATE VIEW referencia_empresa AS
SELECT DISTINCT cnpj_basico FROM referencia
 WHERE status = 'confirmado' AND alerta IS NULL AND cnpj_basico IS NOT NULL
UNION
SELECT DISTINCT substr(cnpj_informado, 1, 8) FROM referencia
 WHERE status = 'confirmado' AND alerta IS NULL AND cnpj_informado IS NOT NULL
UNION
SELECT DISTINCT substr(cnpj_planilha, 1, 8) FROM referencia
 WHERE status = 'confirmado' AND alerta IS NULL AND cnpj_planilha IS NOT NULL AND decisao = 'automatica';

-- Empresas ligadas a uma linha da lista que ainda precisa de conferência: confirmadas com alerta e candidatos
-- fortes (nota >= 80) de linhas Provável/Ambíguo. Aparecem na busca com a etiqueta "conferir".
CREATE VIEW referencia_conferir AS
SELECT DISTINCT cnpj_basico FROM referencia
 WHERE status = 'confirmado' AND alerta IS NOT NULL AND cnpj_basico IS NOT NULL
UNION
SELECT DISTINCT substr(cnpj_planilha, 1, 8) FROM referencia
 WHERE status = 'confirmado' AND alerta IS NOT NULL AND cnpj_planilha IS NOT NULL AND decisao = 'automatica'
UNION
SELECT DISTINCT k.cnpj_basico FROM referencia_candidato k JOIN referencia r ON r.id = k.referencia_id
 WHERE r.status IN ('provavel', 'ambiguo') AND k.score >= 80;
