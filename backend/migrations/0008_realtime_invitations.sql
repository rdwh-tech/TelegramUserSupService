-- The onboarding role may publish only an invitation notification for an
-- invitation it has just persisted in the same transaction.
DO $$ BEGIN
    EXECUTE format('GRANT INSERT ON TABLE %I.outbox_events TO auth_api_svc', current_schema());
END $$;

DROP POLICY IF EXISTS auth_invitation_event ON outbox_events;
CREATE POLICY auth_invitation_event ON outbox_events FOR INSERT TO auth_api_svc
WITH CHECK (
    aggregate_type = 'invitation'
    AND event_type = 'operator.invited'
    AND routing_key = 'realtime.operator.invited'
    AND EXISTS (
        SELECT 1 FROM company_invitations i
        WHERE i.id = aggregate_id AND i.company_id = outbox_events.company_id
    )
);
