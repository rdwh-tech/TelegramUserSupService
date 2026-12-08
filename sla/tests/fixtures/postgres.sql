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
CREATE TABLE public.tickets (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status text,
    escalation_level text,
    assigned_operator_id uuid,
    current_cycle_number integer,
    created_at timestamptz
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
GRANT SELECT (id, company_id, updated_at, status, escalation_level, assigned_operator_id,
    current_cycle_number, created_at) ON public.tickets TO analytics_svc;
GRANT SELECT, INSERT, UPDATE ON public.ticket_sla_metrics TO analytics_svc;

ALTER TABLE public.tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_sla_metrics ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.tickets
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.ticket_sla_metrics USING (EXISTS (
    SELECT 1 FROM public.tickets t WHERE t.id = ticket_sla_metrics.ticket_id
      AND t.company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
));

-- Source tables used to rebuild a current ticket cycle.
CREATE TABLE public.company_sla_policies (
    id uuid PRIMARY KEY, company_id uuid NOT NULL, version integer NOT NULL,
    frt_limit_minutes_l1 integer, ttr_limit_minutes_l1 integer, art_limit_minutes_l1 integer,
    frt_limit_minutes_l2 integer, ttr_limit_minutes_l2 integer, art_limit_minutes_l2 integer
);
CREATE TABLE public.company_schedule_versions (
    id uuid PRIMARY KEY, company_id uuid NOT NULL, schedule jsonb NOT NULL
);
CREATE TABLE public.company_schedules (
    company_id uuid NOT NULL, day_of_week smallint NOT NULL, is_working_day boolean NOT NULL,
    start_time time, end_time time, timezone text NOT NULL
);
CREATE TABLE public.ticket_cycles (
    ticket_id uuid NOT NULL REFERENCES public.tickets(id), cycle_number integer NOT NULL,
    sla_policy_id uuid NOT NULL REFERENCES public.company_sla_policies(id),
    schedule_version_id uuid NOT NULL REFERENCES public.company_schedule_versions(id),
    started_at timestamptz NOT NULL, escalated_at timestamptz,
    first_response_at timestamptz, closed_at timestamptz,
    PRIMARY KEY (ticket_id, cycle_number)
);
CREATE TABLE public.ticket_status_history (
    ticket_id uuid NOT NULL REFERENCES public.tickets(id), created_at timestamptz NOT NULL
);
GRANT SELECT ON public.company_sla_policies, public.company_schedule_versions,
    public.company_schedules, public.ticket_cycles, public.ticket_status_history TO analytics_svc;
ALTER TABLE public.company_sla_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_schedule_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.company_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_cycles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_status_history ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.company_sla_policies
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.company_schedule_versions
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.company_schedules
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.ticket_cycles USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_cycles.ticket_id
));
CREATE POLICY tenant_isolation ON public.ticket_status_history USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_status_history.ticket_id
));

INSERT INTO public.tickets (id, company_id, created_at, updated_at, status, escalation_level,
                            assigned_operator_id, current_cycle_number) VALUES
    ('00000000-0000-0000-0000-000000000259', '00000000-0000-0000-0000-000000000258',
     '2026-12-01 09:00+00', '2026-12-08 09:05+00', 'in_progress', 'l2',
     '00000000-0000-0000-0000-000000000263', 2),
    ('00000000-0000-0000-0000-00000000025a', '00000000-0000-0000-0000-000000000258',
     '2026-12-08 09:00+00', '2026-12-08 09:39+00', 'closed', 'l1', NULL, 1),
    ('00000000-0000-0000-0000-0000000002bd', '00000000-0000-0000-0000-0000000002bc',
     '2026-12-08 09:00+00', '2026-12-08 09:00+00', 'in_progress', 'l1', NULL, 1);
INSERT INTO public.company_sla_policies VALUES
    ('00000000-0000-0000-0000-00000000025b', '00000000-0000-0000-0000-000000000258', 1,
     15, 60, 10, 5, 30, 5);
INSERT INTO public.company_schedule_versions VALUES
    ('00000000-0000-0000-0000-00000000025c', '00000000-0000-0000-0000-000000000258',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]'),
    ('00000000-0000-0000-0000-00000000025d', '00000000-0000-0000-0000-000000000258', '[]');
INSERT INTO public.company_schedules VALUES
    ('00000000-0000-0000-0000-000000000258', 2, true, '12:00', '18:00', 'Europe/Moscow');
INSERT INTO public.ticket_cycles VALUES
    ('00000000-0000-0000-0000-000000000259', 1, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025c', '2026-12-01 09:00+00', NULL, NULL, '2026-12-01 10:00+00'),
    ('00000000-0000-0000-0000-000000000259', 2, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025c',
     '2026-12-08 09:00+00', '2026-12-08 09:05+00', '2026-12-08 09:03+00', NULL),
    ('00000000-0000-0000-0000-00000000025a', 1, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025d',
     '2026-12-08 09:00+00', NULL, '2026-12-08 09:04+00', '2026-12-08 09:39+00');
INSERT INTO public.ticket_status_history VALUES
    ('00000000-0000-0000-0000-000000000259', '2026-12-08 09:05+00'),
    ('00000000-0000-0000-0000-00000000025a', '2026-12-08 09:39+00');
INSERT INTO public.company_sla_policies VALUES
    ('00000000-0000-0000-0000-0000000002be', '00000000-0000-0000-0000-0000000002bc', 1,
     15, 60, 10, 5, 30, 5);
INSERT INTO public.company_schedule_versions VALUES
    ('00000000-0000-0000-0000-0000000002bf', '00000000-0000-0000-0000-0000000002bc',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]');
INSERT INTO public.ticket_cycles VALUES
    ('00000000-0000-0000-0000-0000000002bd', 1, '00000000-0000-0000-0000-0000000002be',
     '00000000-0000-0000-0000-0000000002bf', '2026-12-08 09:00+00', NULL, NULL, NULL);


INSERT INTO public.tickets (id, company_id, created_at, updated_at, status, escalation_level,
                            current_cycle_number) VALUES
    ('00000000-0000-0000-0000-000000000385', '00000000-0000-0000-0000-000000000384',
     '2026-12-08 09:00+00', '2026-12-08 09:00+00', 'in_progress', 'l1', 1);
INSERT INTO public.company_sla_policies VALUES
    ('00000000-0000-0000-0000-000000000386', '00000000-0000-0000-0000-000000000384', 1,
     15, 60, 10, 5, 30, 5);
INSERT INTO public.company_schedule_versions VALUES
    ('00000000-0000-0000-0000-000000000387', '00000000-0000-0000-0000-000000000384',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]');
INSERT INTO public.ticket_cycles VALUES
    ('00000000-0000-0000-0000-000000000385', 1, '00000000-0000-0000-0000-000000000386',
     '00000000-0000-0000-0000-000000000387', '2026-12-08 09:00+00', NULL, '2026-12-08 09:01+00', NULL);

CREATE TABLE public.ticket_messages (
    id uuid PRIMARY KEY,
    ticket_id uuid NOT NULL REFERENCES public.tickets(id),
    sender_type text NOT NULL,
    created_at timestamptz NOT NULL,
    content text
);
GRANT SELECT (id, ticket_id, sender_type, created_at) ON public.ticket_messages TO analytics_svc;
ALTER TABLE public.ticket_messages ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.ticket_messages USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_messages.ticket_id
));

INSERT INTO public.ticket_messages (id, ticket_id, sender_type, created_at) VALUES
    ('00000000-0000-0000-0000-000000000321', '00000000-0000-0000-0000-000000000385', 'client', '2026-12-08 09:00+00'),
    ('00000000-0000-0000-0000-000000000322', '00000000-0000-0000-0000-000000000385', 'client', '2026-12-08 09:01+00'),
    ('00000000-0000-0000-0000-000000000323', '00000000-0000-0000-0000-000000000385', 'client', '2026-12-08 09:02+00'),
    ('00000000-0000-0000-0000-000000000324', '00000000-0000-0000-0000-000000000385', 'client', '2026-12-08 09:03+00'),
    ('00000000-0000-0000-0000-000000000325', '00000000-0000-0000-0000-000000000385', 'operator', '2026-12-08 09:03+00'),
    ('00000000-0000-0000-0000-000000000326', '00000000-0000-0000-0000-000000000385', 'system', '2026-12-08 09:04+00'),
    ('00000000-0000-0000-0000-000000000327', '00000000-0000-0000-0000-000000000385', 'operator', '2026-12-08 09:05+00'),
    ('00000000-0000-0000-0000-000000000328', '00000000-0000-0000-0000-000000000385', 'client', '2026-12-08 09:06+00'),
    ('00000000-0000-0000-0000-000000000329', '00000000-0000-0000-0000-000000000385', 'operator', '2026-12-08 09:07+00');
