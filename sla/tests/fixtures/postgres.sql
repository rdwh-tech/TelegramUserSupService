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

-- Source columns and users required for operator reporting.
ALTER TABLE public.tickets
    ADD COLUMN created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ADD COLUMN status text NOT NULL DEFAULT 'new',
    ADD COLUMN last_operator_id uuid;
GRANT SELECT (created_at, status, last_operator_id) ON public.tickets TO analytics_svc;

CREATE TABLE public.users (id uuid PRIMARY KEY, company_id uuid, role text NOT NULL);
GRANT SELECT (id, company_id, role) ON public.users TO analytics_svc;
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.users
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);

INSERT INTO public.users (id, company_id, role) VALUES
    ('00000000-0000-0000-0000-000000000835', '00000000-0000-0000-0000-000000000834', 'operator_l1'),
    ('00000000-0000-0000-0000-000000000836', '00000000-0000-0000-0000-000000000834', 'operator_l2'),
    ('00000000-0000-0000-0000-000000000837', '00000000-0000-0000-0000-000000000834', 'admin'),
    ('00000000-0000-0000-0000-000000000899', '00000000-0000-0000-0000-000000000898', 'operator_l1');

INSERT INTO public.tickets (id, company_id, created_at, status, last_operator_id) VALUES
    ('00000000-0000-0000-0000-00000000083f', '00000000-0000-0000-0000-000000000834', '2026-12-08 09:00+00', 'closed', '00000000-0000-0000-0000-000000000835'),
    ('00000000-0000-0000-0000-000000000840', '00000000-0000-0000-0000-000000000834', '2026-12-08 12:00+00', 'closed', '00000000-0000-0000-0000-000000000835'),
    ('00000000-0000-0000-0000-000000000841', '00000000-0000-0000-0000-000000000834', '2026-12-08 12:01+00', 'closed', '00000000-0000-0000-0000-000000000835'),
    ('00000000-0000-0000-0000-000000000842', '00000000-0000-0000-0000-000000000834', '2026-12-08 10:00+00', 'waiting_client', '00000000-0000-0000-0000-000000000836'),
    ('00000000-0000-0000-0000-000000000843', '00000000-0000-0000-0000-000000000834', '2026-12-08 10:00+00', 'closed', '00000000-0000-0000-0000-000000000837'),
    ('00000000-0000-0000-0000-000000000844', '00000000-0000-0000-0000-000000000834', '2026-12-08 10:00+00', 'closed', NULL),
    ('00000000-0000-0000-0000-0000000008a3', '00000000-0000-0000-0000-000000000898', '2026-12-08 10:00+00', 'closed', '00000000-0000-0000-0000-000000000899');

ALTER TABLE public.tickets ADD COLUMN assigned_operator_id uuid;
GRANT SELECT (assigned_operator_id) ON public.tickets TO analytics_svc;
UPDATE public.tickets SET assigned_operator_id = '00000000-0000-0000-0000-000000000835'
WHERE id = '00000000-0000-0000-0000-000000000842';

CREATE TABLE public.ticket_ratings (
    ticket_id uuid PRIMARY KEY REFERENCES public.tickets(id), score smallint NOT NULL,
    rated_at timestamptz NOT NULL
);
GRANT SELECT (ticket_id, score, rated_at) ON public.ticket_ratings TO analytics_svc;
ALTER TABLE public.ticket_ratings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.ticket_ratings USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_ratings.ticket_id
));

INSERT INTO public.ticket_sla_metrics
    (ticket_id, frt_deadline, ttr_deadline, actual_frt_minutes, is_sla_violated, sla_status)
VALUES
    ('00000000-0000-0000-0000-00000000083f', '2026-12-08 13:00+00', '2026-12-08 14:00+00', 6, FALSE, 'ok'),
    ('00000000-0000-0000-0000-000000000842', '2026-12-08 13:00+00', '2026-12-08 14:00+00', 10, TRUE, 'breached');
INSERT INTO public.ticket_ratings (ticket_id, score, rated_at) VALUES
    ('00000000-0000-0000-0000-00000000083f', 5, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-000000000840', 4, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-000000000841', 1, '2026-12-08 18:00+00'),
    ('00000000-0000-0000-0000-000000000844', 2, '2026-12-08 18:00+00');
