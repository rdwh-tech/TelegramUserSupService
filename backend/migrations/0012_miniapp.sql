-- API 12. Пауза записи сообщений до обновления обоих путей записи.
CREATE UNIQUE INDEX uq_mini_client_company ON clients(company_id,id);
CREATE TABLE miniapp_sessions (
 token_hash bytea PRIMARY KEY CHECK(octet_length(token_hash)=32),
 company_id uuid NOT NULL, client_id uuid NOT NULL,
 init_hash bytea NOT NULL CHECK(octet_length(init_hash)=32),
 bot_token_hash varchar(64) NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL,
 revoked_at timestamptz, CHECK (expires_at>created_at),
 FOREIGN KEY (company_id,client_id) REFERENCES clients(company_id,id),
 UNIQUE(company_id,init_hash)
);
CREATE INDEX ix_mini_expiry ON miniapp_sessions(company_id,expires_at);
GRANT SELECT,INSERT,UPDATE,DELETE ON miniapp_sessions TO support_api_svc;
ALTER TABLE miniapp_sessions ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON miniapp_sessions TO support_api_svc
 USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid);
ALTER TABLE ticket_messages ADD COLUMN dialog_seq bigint CHECK(dialog_seq>0);
WITH numbered AS (
 SELECT id,row_number() OVER(PARTITION BY ticket_id ORDER BY created_at,id) AS seq
 FROM ticket_messages
)
UPDATE ticket_messages m SET dialog_seq=n.seq FROM numbered n WHERE m.id=n.id;
CREATE UNIQUE INDEX uq_dialog_seq ON ticket_messages(ticket_id,dialog_seq);
-- SET NOT NULL только после отключения всех старых writers и проверки заполнения.
CREATE INDEX ix_client_announcements ON broadcast_recipients(company_id,client_id,campaign_id);

-- One sequence allocator for web, Telegram and Mini App, including rolling upgrades.
CREATE FUNCTION assign_dialog_seq() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM 1 FROM tickets WHERE id=NEW.ticket_id FOR UPDATE;
 SELECT coalesce(max(dialog_seq),0)+1 INTO NEW.dialog_seq
 FROM ticket_messages WHERE ticket_id=NEW.ticket_id;
 RETURN NEW;
END $$;
CREATE TRIGGER ticket_message_seq BEFORE INSERT ON ticket_messages
 FOR EACH ROW EXECUTE FUNCTION assign_dialog_seq();
