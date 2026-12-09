-- 0013 — Lista de referência com dados do ERP: CNPJ, UF e cidade vindos da planilha.
-- Com o CNPJ da planilha a empresa é identificada de forma exata (sem depender da grafia do nome).
-- O CPF de pessoa física nunca é guardado: essas linhas continuam conciliadas só pelo nome.

ALTER TABLE referencia ADD COLUMN cnpj_planilha TEXT;      -- CNPJ completo (14), validado pelos dígitos verificadores
ALTER TABLE referencia ADD COLUMN uf_planilha TEXT;        -- sigla da UF (desempate na conciliação por nome)
ALTER TABLE referencia ADD COLUMN cidade_planilha TEXT;
ALTER TABLE referencia ADD COLUMN fantasia_planilha TEXT;
ALTER TABLE referencia ADD COLUMN codigo_planilha TEXT;    -- código do cliente no ERP (ex.: Cód PN)
CREATE INDEX idx_referencia_cnpj_planilha ON referencia(cnpj_planilha);

DROP VIEW referencia_empresa;
CREATE VIEW referencia_empresa AS
SELECT DISTINCT cnpj_basico FROM referencia WHERE status = 'confirmado' AND cnpj_basico IS NOT NULL
UNION
SELECT DISTINCT substr(cnpj_informado, 1, 8) FROM referencia WHERE status = 'confirmado' AND cnpj_informado IS NOT NULL
UNION
-- CNPJ da planilha fora da base filtrada (na base, ele já está em cnpj_basico). Decisão manual prevalece.
SELECT DISTINCT substr(cnpj_planilha, 1, 8) FROM referencia WHERE status = 'confirmado' AND cnpj_planilha IS NOT NULL
  AND decisao = 'automatica';
