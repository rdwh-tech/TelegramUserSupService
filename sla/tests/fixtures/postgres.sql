-- Apply only to a disposable PostgreSQL instance. The RLS condition matches
-- the company_schedules policy in backend/migrations/0002_schema_and_outbox.sql.
CREATE ROLE analytics_svc NOLOGIN NOBYPASSRLS;
CREATE ROLE sla_test NOINHERIT LOGIN PASSWORD 'sla-test-password';
GRANT analytics_svc TO sla_test;
CREATE ROLE analytics_background_svc NOLOGIN BYPASSRLS;
GRANT analytics_svc TO analytics_background_svc;
GRANT analytics_background_svc TO sla_test;

CREATE SCHEMA analytics AUTHORIZATION analytics_svc;

CREATE SCHEMA sla_test;
CREATE TABLE sla_test.schedules (company_id uuid PRIMARY KEY);
INSERT INTO sla_test.schedules VALUES
    ('00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000002');
GRANT USAGE ON SCHEMA sla_test TO analytics_svc;
GRANT SELECT ON sla_test.schedules TO analytics_svc;

ALTER TABLE sla_test.schedules ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON sla_test.schedules
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);

-- Minimal backend tables for SLA metrics, with the same constraints and restricted access.
CREATE TYPE public.sla_status AS ENUM ('ok', 'warning', 'breached', 'paused');
CREATE TYPE public.ticket_status AS ENUM ('new', 'in_progress', 'waiting_client', 'closed');
CREATE TABLE public.tickets (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status public.ticket_status NOT NULL DEFAULT 'new',
    assigned_operator_id uuid,
    last_operator_id uuid,
    escalated_at timestamptz
);
INSERT INTO public.tickets (id, company_id) VALUES
    ('10000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000003', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000004', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000005', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000006', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000007', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000008', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000009', '00000000-0000-0000-0000-000000000001'),
    ('10000000-0000-0000-0000-000000000010', '00000000-0000-0000-0000-000000000001');
-- Candidates used by the reconciliation queries.
INSERT INTO public.tickets (id, company_id, updated_at) VALUES
    ('00000000-0000-0000-0000-000000000065', '00000000-0000-0000-0000-000000000064', '2026-12-08 09:58+00'),
    ('00000000-0000-0000-0000-000000000066', '00000000-0000-0000-0000-000000000064', '2026-12-08 09:59+00'),
    ('00000000-0000-0000-0000-000000000067', '00000000-0000-0000-0000-000000000064', '2026-12-08 10:00+00'),
    ('00000000-0000-0000-0000-000000000068', '00000000-0000-0000-0000-000000000064', '2026-12-08 10:01+00'),
    ('00000000-0000-0000-0000-000000000069', '00000000-0000-0000-0000-000000000064', '2026-12-08 10:01+00'),
    ('00000000-0000-0000-0000-00000000006a', '00000000-0000-0000-0000-000000000064', '2026-12-08 10:02+00'),
    ('00000000-0000-0000-0000-0000000000c9', '00000000-0000-0000-0000-0000000000c8', '2026-12-08 10:00+00'),
    ('00000000-0000-0000-0000-0000000000ca', '00000000-0000-0000-0000-0000000000c8', '2026-12-08 10:01+00'),
    ('00000000-0000-0000-0000-00000000012d', '00000000-0000-0000-0000-00000000012c', '2026-12-08 10:01+00'),
    ('00000000-0000-0000-0000-00000000012e', '00000000-0000-0000-0000-00000000012c', '2026-12-08 10:02+00'),
    ('00000000-0000-0000-0000-000000000191', '00000000-0000-0000-0000-000000000190', '2026-12-08 10:01+00'),
    ('00000000-0000-0000-0000-000000000192', '00000000-0000-0000-0000-000000000190', '2026-12-08 10:02+00'),
    ('00000000-0000-0000-0000-0000000001f5', '00000000-0000-0000-0000-0000000001f4', '2026-12-08 10:01+00');
CREATE TABLE public.ticket_sla_metrics (
    ticket_id uuid PRIMARY KEY REFERENCES public.tickets(id),
    frt_deadline timestamptz NOT NULL,
    ttr_deadline timestamptz NOT NULL,
    actual_frt_minutes numeric(10, 2),
    actual_ttr_minutes numeric(10, 2),
    is_frt_breached boolean NOT NULL DEFAULT false,
    is_ttr_breached boolean NOT NULL DEFAULT false,
    is_sla_violated boolean NOT NULL DEFAULT false,
    sla_status public.sla_status NOT NULL,
    calculated_at timestamptz
);
GRANT SELECT (id, company_id, created_at, status, assigned_operator_id, last_operator_id, escalated_at) ON public.tickets TO analytics_svc;
GRANT SELECT, INSERT, UPDATE ON public.ticket_sla_metrics TO analytics_svc;

ALTER TABLE public.tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_sla_metrics ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.tickets
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.ticket_sla_metrics USING (EXISTS (
    SELECT 1 FROM public.tickets t WHERE t.id = ticket_sla_metrics.ticket_id
      AND t.company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
));

-- Source tickets and metrics for the dashboard's reporting cohort.
INSERT INTO public.tickets (id, company_id, created_at, status, assigned_operator_id, last_operator_id)
VALUES
    ('00000000-0000-0000-0000-0000000004b1', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 09:00+00', 'new', NULL, NULL),
    ('00000000-0000-0000-0000-0000000004b2', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 10:00+00', 'in_progress', '00000000-0000-0000-0000-00000000076c', NULL),
    ('00000000-0000-0000-0000-0000000004b3', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 11:00+00', 'waiting_client', '00000000-0000-0000-0000-00000000076d', NULL),
    ('00000000-0000-0000-0000-0000000004b4', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 12:00+00', 'closed', NULL, '00000000-0000-0000-0000-00000000076c'),
    ('00000000-0000-0000-0000-0000000004b5', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 08:59+00', 'closed', NULL, '00000000-0000-0000-0000-00000000076c'),
    ('00000000-0000-0000-0000-0000000004b6', '00000000-0000-0000-0000-0000000004b0', '2026-12-08 12:01+00', 'closed', NULL, '00000000-0000-0000-0000-00000000076c'),
    ('00000000-0000-0000-0000-000000000515', '00000000-0000-0000-0000-000000000514', '2026-12-08 10:00+00', 'closed', NULL, '00000000-0000-0000-0000-00000000076c');

INSERT INTO public.ticket_sla_metrics (
    ticket_id, frt_deadline, ttr_deadline, actual_frt_minutes, actual_ttr_minutes, sla_status
) VALUES
    ('00000000-0000-0000-0000-0000000004b2', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 4, NULL, 'ok'),
    ('00000000-0000-0000-0000-0000000004b3', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 8, NULL, 'ok'),
    ('00000000-0000-0000-0000-0000000004b4', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 12, 42, 'ok'),
    ('00000000-0000-0000-0000-0000000004b5', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 100, 200, 'ok'),
    ('00000000-0000-0000-0000-0000000004b6', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 100, 200, 'ok'),
    ('00000000-0000-0000-0000-000000000515', '2026-12-08 12:00+00', '2026-12-08 13:00+00', 100, 200, 'ok');

UPDATE public.ticket_sla_metrics
SET is_frt_breached = TRUE, is_sla_violated = TRUE, sla_status = 'breached'
WHERE ticket_id = '00000000-0000-0000-0000-0000000004b3';

CREATE TABLE public.ticket_cycles (
    ticket_id uuid NOT NULL REFERENCES public.tickets(id),
    cycle_number integer NOT NULL,
    escalated_at timestamptz,
    PRIMARY KEY (ticket_id, cycle_number)
);
CREATE TABLE public.ticket_ratings (
    ticket_id uuid PRIMARY KEY REFERENCES public.tickets(id),
    score smallint NOT NULL CHECK (score BETWEEN 1 AND 5),
    rated_at timestamptz NOT NULL,
    comment text
);
GRANT SELECT ON public.ticket_cycles TO analytics_svc;
GRANT SELECT (ticket_id, score, rated_at) ON public.ticket_ratings TO analytics_svc;
ALTER TABLE public.ticket_cycles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_ratings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.ticket_cycles USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_cycles.ticket_id
));
CREATE POLICY tenant_isolation ON public.ticket_ratings USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_ratings.ticket_id
));

INSERT INTO public.tickets (id, company_id, created_at, status, escalated_at) VALUES
    ('00000000-0000-0000-0000-000000000579', '00000000-0000-0000-0000-000000000578', '2026-12-08 09:00+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057a', '00000000-0000-0000-0000-000000000578', '2026-12-08 10:00+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057b', '00000000-0000-0000-0000-000000000578', '2026-12-08 11:00+00', 'in_progress', '2026-12-08 11:10+00'),
    ('00000000-0000-0000-0000-00000000057c', '00000000-0000-0000-0000-000000000578', '2026-12-08 08:59+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057d', '00000000-0000-0000-0000-000000000578', '2026-12-08 12:00+00', 'new', NULL);
INSERT INTO public.ticket_cycles (ticket_id, cycle_number, escalated_at) VALUES
    ('00000000-0000-0000-0000-000000000579', 1, '2026-12-08 09:20+00'),
    ('00000000-0000-0000-0000-000000000579', 2, NULL),
    ('00000000-0000-0000-0000-00000000057a', 1, NULL);
INSERT INTO public.ticket_ratings (ticket_id, score, rated_at) VALUES
    ('00000000-0000-0000-0000-000000000579', 5, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-00000000057a', 4, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-00000000057b', 2, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-00000000057c', 1, '2026-12-08 18:00+00');

UPDATE public.tickets SET last_operator_id = '00000000-0000-0000-0000-000000000776'
WHERE id = '00000000-0000-0000-0000-000000000579';
UPDATE public.tickets SET assigned_operator_id = '00000000-0000-0000-0000-000000000776'
WHERE id = '00000000-0000-0000-0000-00000000057d';

-- Reporting buckets with gaps, a month boundary and a partially selected day.
INSERT INTO public.tickets (id, company_id, created_at, status) VALUES
    ('00000000-0000-0000-0000-0000000005dd', '00000000-0000-0000-0000-0000000005dc', '2026-12-01 00:30+00', 'new'),
    ('00000000-0000-0000-0000-0000000005de', '00000000-0000-0000-0000-0000000005dc', '2026-12-09 00:15+00', 'in_progress'),
    ('00000000-0000-0000-0000-0000000005df', '00000000-0000-0000-0000-0000000005dc', '2026-12-09 09:00+00', 'waiting_client'),
    ('00000000-0000-0000-0000-0000000005e0', '00000000-0000-0000-0000-0000000005dc', '2026-12-18 07:00+00', 'closed'),
    ('00000000-0000-0000-0000-0000000005e1', '00000000-0000-0000-0000-0000000005dc', '2027-01-02 00:01+00', 'new'),
    ('00000000-0000-0000-0000-0000000005e2', '00000000-0000-0000-0000-0000000005dc', '2027-01-02 00:05+00', 'new'),
    ('00000000-0000-0000-0000-0000000005e3', '00000000-0000-0000-0000-0000000005dc', '2027-01-02 00:06+00', 'new'),
    ('00000000-0000-0000-0000-0000000005e4', '00000000-0000-0000-0000-0000000005dc', '2026-12-01 00:10+00', 'new');

INSERT INTO public.ticket_sla_metrics (
    ticket_id, frt_deadline, ttr_deadline, actual_frt_minutes, actual_ttr_minutes, sla_status
) VALUES
    ('00000000-0000-0000-0000-0000000005de', '2027-01-02 01:00+00', '2027-01-02 02:00+00', 8, NULL, 'ok'),
    ('00000000-0000-0000-0000-0000000005df', '2027-01-02 01:00+00', '2027-01-02 02:00+00', 12, NULL, 'ok'),
    ('00000000-0000-0000-0000-0000000005e0', '2027-01-02 01:00+00', '2027-01-02 02:00+00', 30, 56, 'ok');
