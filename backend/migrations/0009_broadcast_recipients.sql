-- A campaign keeps the client chat IDs seen when it starts. Later client
-- updates must not alter the recipients of an in-progress send.
ALTER TABLE broadcast_campaigns ADD COLUMN IF NOT EXISTS request_key uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_broadcast_campaign_request
    ON broadcast_campaigns (company_id, request_key) WHERE request_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_broadcast_campaign_company
    ON broadcast_campaigns (id, company_id);

CREATE TABLE IF NOT EXISTS broadcast_recipients (
    campaign_id uuid NOT NULL,
    company_id uuid NOT NULL,
    client_id uuid NOT NULL,
    telegram_chat_id bigint NOT NULL CHECK (telegram_chat_id > 0),
    PRIMARY KEY (campaign_id, client_id),
    CONSTRAINT fk_broadcast_recipients_campaign_company
        FOREIGN KEY (campaign_id, company_id)
        REFERENCES broadcast_campaigns (id, company_id) ON DELETE CASCADE
);

DO $$ BEGIN
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.broadcast_recipients TO support_api_svc', current_schema());
END $$;

ALTER TABLE broadcast_recipients ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON broadcast_recipients;
CREATE POLICY tenant_isolation ON broadcast_recipients
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid)
    WITH CHECK (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
