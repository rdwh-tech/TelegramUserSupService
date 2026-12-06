ALTER TABLE bot_configs ADD COLUMN IF NOT EXISTS bot_token_ciphertext bytea;
ALTER TABLE bot_configs ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE bot_configs ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE company_faqs ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE company_faqs ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS idx_company_faqs_order ON company_faqs (company_id, is_active, sort_order, id);

-- Existing companies may predate bot configuration. An empty hash means that
-- no Telegram token has been connected; no plaintext credential is invented.
INSERT INTO bot_configs (company_id, bot_token_hash, welcome_message, is_connected)
SELECT id, '', 'Здравствуйте! Чем мы можем помочь?', false FROM companies
ON CONFLICT (company_id) DO NOTHING;

-- Company creation runs under auth_api_svc before a tenant is available.
GRANT INSERT ON bot_configs TO auth_api_svc;
DROP POLICY IF EXISTS auth_insert ON bot_configs;
CREATE POLICY auth_insert ON bot_configs FOR INSERT TO auth_api_svc WITH CHECK (true);
