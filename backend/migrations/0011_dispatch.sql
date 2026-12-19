-- API 11. На время заполнения остановить операции изменения тикетов.
ALTER TYPE audit_action_type ADD VALUE IF NOT EXISTS 'ticket_released';
ALTER TABLE companies ADD COLUMN dispatch_mode text NOT NULL DEFAULT 'manual'
    CHECK (dispatch_mode IN ('manual','auto')),
    ADD COLUMN dispatch_version bigint NOT NULL DEFAULT 1 CHECK (dispatch_version>0);
ALTER TABLE tickets ADD COLUMN queued_at timestamptz, ADD COLUMN assignment_id uuid;
UPDATE tickets t SET queued_at=COALESCE(
  (SELECT max(h.created_at) FROM ticket_status_history h
   WHERE h.ticket_id=t.id AND h.trigger_type IN ('system_reassign','client_reopen','operator_reopen','operator_escalate')),
  t.escalated_at,t.created_at)
WHERE assigned_operator_id IS NULL AND
 ((status='new' AND escalation_level='l1') OR (status='in_progress' AND escalation_level='l2'));
UPDATE tickets SET assignment_id=gen_random_uuid()
 WHERE assigned_operator_id IS NOT NULL AND status IN ('in_progress','waiting_client');
CREATE INDEX ix_waiting_dispatch ON tickets(company_id,escalation_level,queued_at,id)
 WHERE queued_at IS NOT NULL AND assigned_operator_id IS NULL;
CREATE UNIQUE INDEX uq_dispatch_ticket_company ON tickets(company_id,id);

CREATE TABLE operator_presence (
  company_id uuid NOT NULL REFERENCES companies(id),
  operator_id uuid NOT NULL REFERENCES users(id),
  availability text NOT NULL DEFAULT 'off_shift' CHECK (availability IN ('available','lunch','break','off_shift')),
  last_seen_at timestamptz, last_offered_at timestamptz,
  skips_used smallint NOT NULL DEFAULT 0 CHECK (skips_used BETWEEN 0 AND 2),
  version bigint NOT NULL DEFAULT 1 CHECK (version>0),
  PRIMARY KEY(company_id,operator_id)
);
CREATE INDEX ix_available ON operator_presence(company_id,last_offered_at NULLS FIRST,operator_id)
 WHERE availability='available';
CREATE TABLE ticket_offers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id uuid NOT NULL,
  operator_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  cycle_number integer NOT NULL,
  level escalation_level NOT NULL,
  queued_at timestamptz NOT NULL,
  offered_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  resolved_at timestamptz,
  outcome text CHECK(outcome IN ('accepted','skipped','expired','cancelled')),
  reason text,
  FOREIGN KEY(company_id,operator_id) REFERENCES operator_presence(company_id,operator_id),
  FOREIGN KEY(company_id,ticket_id) REFERENCES tickets(company_id,id),
  FOREIGN KEY(ticket_id,cycle_number) REFERENCES ticket_cycles(ticket_id,cycle_number),
  CHECK (queued_at<=offered_at AND offered_at<expires_at),
  CHECK ((outcome IS NULL)=(resolved_at IS NULL) AND (reason IS NULL)=(resolved_at IS NULL)),
  CHECK (resolved_at IS NULL OR resolved_at>=offered_at),
  CHECK (outcome IS NULL OR
    (outcome='accepted' AND reason='accept' AND resolved_at<expires_at) OR
    (outcome='skipped' AND reason IN ('skip','unavailable') AND resolved_at<expires_at) OR
    (outcome='expired' AND reason='timeout' AND resolved_at>=expires_at) OR
    (outcome='cancelled' AND reason IN ('mode_change','staff_change','invalidated','unavailable')))
);
CREATE UNIQUE INDEX uq_open_ticket_offer ON ticket_offers(ticket_id) WHERE outcome IS NULL;
CREATE UNIQUE INDEX uq_open_operator_offer ON ticket_offers(operator_id) WHERE outcome IS NULL;
CREATE INDEX ix_offer_expiry ON ticket_offers(company_id,expires_at) WHERE outcome IS NULL;
CREATE INDEX ix_offer_pair ON ticket_offers(company_id,ticket_id,cycle_number,level,operator_id,resolved_at DESC);
GRANT SELECT,INSERT,UPDATE ON operator_presence,ticket_offers TO support_api_svc;
ALTER TABLE operator_presence ENABLE ROW LEVEL SECURITY;
ALTER TABLE ticket_offers ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON operator_presence TO support_api_svc
 USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid);
CREATE POLICY tenant_isolation ON ticket_offers TO support_api_svc
 USING (company_id=NULLIF(current_setting('app.current_company_id',true),'')::uuid);

-- Both the bot and the panel write tickets. Keep queue/assignment identity
-- invariant across every writer, including the old manual flows.
CREATE FUNCTION dispatch_ticket_state() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.status='closed' THEN
   NEW.assignment_id=NULL;
   NEW.queued_at=NULL;
 ELSIF NEW.assigned_operator_id IS NOT NULL THEN
   NEW.queued_at=NULL;
   IF TG_OP='INSERT' OR OLD.assignment_id IS NULL OR OLD.assigned_operator_id IS DISTINCT FROM NEW.assigned_operator_id THEN
     NEW.assignment_id=gen_random_uuid();
   ELSE
     NEW.assignment_id=OLD.assignment_id;
   END IF;
 ELSE
   NEW.assignment_id=NULL;
   IF NOT ((NEW.status='new' AND NEW.escalation_level='l1') OR
           (NEW.status='in_progress' AND NEW.escalation_level='l2')) THEN
     NEW.queued_at=NULL;
   ELSIF TG_OP='INSERT' THEN
     NEW.queued_at=coalesce(NEW.escalated_at,NEW.created_at);
   ELSIF OLD.queued_at IS NULL OR OLD.current_cycle_number<>NEW.current_cycle_number
      OR OLD.escalation_level<>NEW.escalation_level THEN
     NEW.queued_at=CASE WHEN OLD.escalation_level<>NEW.escalation_level THEN coalesce(NEW.escalated_at,NEW.updated_at) ELSE NEW.updated_at END;
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER dispatch_ticket BEFORE INSERT OR UPDATE OF assigned_operator_id,status,escalation_level,current_cycle_number
ON tickets FOR EACH ROW EXECUTE FUNCTION dispatch_ticket_state();
