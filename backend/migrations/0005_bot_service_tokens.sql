CREATE TABLE bot_service_tokens (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_id uuid NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    token_hash varchar(64) NOT NULL UNIQUE,
    issued_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);
CREATE INDEX idx_bot_service_tokens_active ON bot_service_tokens(company_id) WHERE revoked_at IS NULL;
REVOKE ALL ON bot_service_tokens FROM PUBLIC;

-- Token lookup happens before the tenant is known. The application owner
-- reads only the hash and company id; tenant work uses support_api_svc and RLS.
ALTER TABLE bot_service_tokens ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON bot_service_tokens USING (
    company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
);
GRANT SELECT ON bot_service_tokens TO support_api_svc;
