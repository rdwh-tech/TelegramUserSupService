-- Проект миграции API 10. Выполнять один раз в транзакции мигратора.
ALTER TABLE clients ADD COLUMN first_name varchar(255);
ALTER TABLE ticket_messages ADD COLUMN entities jsonb NOT NULL DEFAULT '[]'
  CHECK (jsonb_typeof(entities)='array');
ALTER TABLE broadcast_campaigns ADD COLUMN entities jsonb NOT NULL DEFAULT '[]'
  CHECK (jsonb_typeof(entities)='array'),
  ADD COLUMN markdown_source text;
ALTER TABLE bot_configs ADD COLUMN welcome_entities jsonb NOT NULL DEFAULT '[]'
  CHECK (jsonb_typeof(welcome_entities)='array'), ADD COLUMN welcome_source text;
ALTER TABLE company_faqs ADD COLUMN entities jsonb NOT NULL DEFAULT '[]'
  CHECK (jsonb_typeof(entities)='array'), ADD COLUMN answer_source text;

CREATE TABLE reply_templates (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id uuid NOT NULL REFERENCES companies(id),
  title varchar(100) NOT NULL CHECK (btrim(title)<>''),
  category varchar(60) NOT NULL CHECK (btrim(category)<>''),
  source varchar(4000) NOT NULL CHECK (btrim(source)<>''),
  version integer NOT NULL DEFAULT 1 CHECK (version>0),
  archived boolean NOT NULL DEFAULT false,
  created_by uuid NOT NULL REFERENCES users(id),
  updated_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_live_template ON reply_templates(company_id,lower(btrim(title))) WHERE NOT archived;
CREATE INDEX ix_template_list ON reply_templates(company_id,archived,category,title,id);
GRANT SELECT, INSERT, UPDATE ON reply_templates TO support_api_svc;
ALTER TABLE reply_templates ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON reply_templates TO support_api_svc
  USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid)
  WITH CHECK (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid);
