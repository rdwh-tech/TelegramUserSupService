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
CREATE TYPE public.escalation_level AS ENUM ('l1', 'l2');
CREATE TYPE public.user_role AS ENUM ('admin', 'operator_l1', 'operator_l2', 'unassigned_operator');
CREATE TYPE public.message_sender_type AS ENUM ('client', 'operator', 'system');
CREATE TABLE public.tickets (
    id uuid PRIMARY KEY,
    company_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status public.ticket_status NOT NULL DEFAULT 'new',
    assigned_operator_id uuid,
    last_operator_id uuid,
    escalation_level public.escalation_level NOT NULL DEFAULT 'l1',
    current_cycle_number integer NOT NULL DEFAULT 1 CHECK (current_cycle_number > 0),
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
GRANT SELECT (id, company_id, created_at, updated_at, status, assigned_operator_id, last_operator_id,
    escalation_level, current_cycle_number, escalated_at) ON public.tickets TO analytics_svc;
GRANT SELECT, INSERT, UPDATE ON public.ticket_sla_metrics TO analytics_svc;

ALTER TABLE public.tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ticket_sla_metrics ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.tickets
    USING (company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid);
CREATE POLICY tenant_isolation ON public.ticket_sla_metrics USING (EXISTS (
    SELECT 1 FROM public.tickets t WHERE t.id = ticket_sla_metrics.ticket_id
      AND t.company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
));

-- Tickets dedicated to immediate SLA metrics updates from incoming events.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-000000000fa1', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000fa2', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000fa3', '00000000-0000-0000-0000-000000000001');

-- Tickets dedicated to recording SLA notifications from incoming events.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-000000001005', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000001006', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000001007', '00000000-0000-0000-0000-000000000001');

-- Tickets dedicated to SLA notifications from the deadline scheduler.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-000000001069', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-00000000106a', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-00000000106b', '00000000-0000-0000-0000-000000000001');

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
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id uuid NOT NULL REFERENCES public.tickets(id),
    cycle_number integer NOT NULL CHECK (cycle_number > 0),
    sla_policy_id uuid NOT NULL REFERENCES public.company_sla_policies(id),
    schedule_version_id uuid NOT NULL REFERENCES public.company_schedule_versions(id),
    escalation_level public.escalation_level NOT NULL DEFAULT 'l1',
    started_at timestamptz NOT NULL, escalated_at timestamptz,
    first_response_at timestamptz, closed_at timestamptz,
    UNIQUE (ticket_id, cycle_number)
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
INSERT INTO public.ticket_cycles (
    ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level,
    started_at, escalated_at, first_response_at, closed_at
) VALUES
    ('00000000-0000-0000-0000-000000000259', 1, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025c', 'l1', '2026-12-01 09:00+00', NULL, NULL, '2026-12-01 10:00+00'),
    ('00000000-0000-0000-0000-000000000259', 2, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025c', 'l2',
     '2026-12-08 09:00+00', '2026-12-08 09:05+00', '2026-12-08 09:03+00', NULL),
    ('00000000-0000-0000-0000-00000000025a', 1, '00000000-0000-0000-0000-00000000025b',
     '00000000-0000-0000-0000-00000000025d', 'l1',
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
INSERT INTO public.ticket_cycles (
    ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level,
    started_at, escalated_at, first_response_at, closed_at
) VALUES
    ('00000000-0000-0000-0000-0000000002bd', 1, '00000000-0000-0000-0000-0000000002be',
     '00000000-0000-0000-0000-0000000002bf', 'l1', '2026-12-08 09:00+00', NULL, NULL, NULL);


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
INSERT INTO public.ticket_cycles (
    ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level,
    started_at, escalated_at, first_response_at, closed_at
) VALUES
    ('00000000-0000-0000-0000-000000000385', 1, '00000000-0000-0000-0000-000000000386',
     '00000000-0000-0000-0000-000000000387', 'l1', '2026-12-08 09:00+00', NULL, '2026-12-08 09:01+00', NULL);

CREATE TABLE public.ticket_messages (
    id uuid PRIMARY KEY,
    ticket_id uuid NOT NULL REFERENCES public.tickets(id),
    sender_type public.message_sender_type NOT NULL,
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

CREATE TABLE public.ticket_ratings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    ticket_id uuid NOT NULL UNIQUE REFERENCES public.tickets(id),
    score smallint NOT NULL CHECK (score BETWEEN 1 AND 5),
    rated_at timestamptz NOT NULL,
    comment text
);
GRANT SELECT (ticket_id, score, rated_at) ON public.ticket_ratings TO analytics_svc;
ALTER TABLE public.ticket_ratings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON public.ticket_ratings USING (EXISTS (
    SELECT 1 FROM public.tickets WHERE tickets.id = ticket_ratings.ticket_id
));

INSERT INTO public.tickets (id, company_id, created_at, status, escalated_at) VALUES
    ('00000000-0000-0000-0000-000000000579', '00000000-0000-0000-0000-000000000578', '2026-12-08 09:00+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057a', '00000000-0000-0000-0000-000000000578', '2026-12-08 10:00+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057b', '00000000-0000-0000-0000-000000000578', '2026-12-08 11:00+00', 'in_progress', '2026-12-08 11:10+00'),
    ('00000000-0000-0000-0000-00000000057c', '00000000-0000-0000-0000-000000000578', '2026-12-08 08:59+00', 'closed', NULL),
    ('00000000-0000-0000-0000-00000000057d', '00000000-0000-0000-0000-000000000578', '2026-12-08 12:00+00', 'new', NULL);
-- The dashboard tests also use historical cycles with frozen policy and schedule IDs.
INSERT INTO public.company_sla_policies VALUES
    ('00000000-0000-0000-0000-00000000057e', '00000000-0000-0000-0000-000000000578', 1,
     15, 120, 10, 5, 60, 5);
INSERT INTO public.company_schedule_versions VALUES
    ('00000000-0000-0000-0000-00000000057f', '00000000-0000-0000-0000-000000000578',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]');
INSERT INTO public.ticket_cycles (
    ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level, started_at, escalated_at
) VALUES
    ('00000000-0000-0000-0000-000000000579', 1, '00000000-0000-0000-0000-00000000057e',
     '00000000-0000-0000-0000-00000000057f', 'l2', '2026-12-08 09:00+00', '2026-12-08 09:20+00'),
    ('00000000-0000-0000-0000-000000000579', 2, '00000000-0000-0000-0000-00000000057e',
     '00000000-0000-0000-0000-00000000057f', 'l1', '2026-12-08 09:40+00', NULL),
    ('00000000-0000-0000-0000-00000000057a', 1, '00000000-0000-0000-0000-00000000057e',
     '00000000-0000-0000-0000-00000000057f', 'l1', '2026-12-08 10:00+00', NULL);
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

-- Users and metrics used by operator reporting.
CREATE TABLE public.users (id uuid PRIMARY KEY, company_id uuid, role public.user_role NOT NULL);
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

UPDATE public.tickets SET assigned_operator_id = '00000000-0000-0000-0000-000000000835'
WHERE id = '00000000-0000-0000-0000-000000000842';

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

-- Tickets dedicated to the SLA status read tests.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-000000000bb9', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000bba', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000bbb', '00000000-0000-0000-0000-000000000002'),
    ('00000000-0000-0000-0000-000000000bbd', '00000000-0000-0000-0000-000000000001');

-- Tickets dedicated to the SLA status HTTP tests.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-000000000c1d', '00000000-0000-0000-0000-000000000001'),
    ('00000000-0000-0000-0000-000000000c1e', '00000000-0000-0000-0000-000000000001');

-- Saved SLA status used by the registered FastAPI routes.
INSERT INTO public.tickets (id, company_id) VALUES
    ('00000000-0000-0000-0000-00000000189d', '00000000-0000-0000-0000-000000000001');

-- Fresh tickets with complete source cycles but no analytics state.
INSERT INTO public.tickets (id, company_id, created_at, updated_at, status, escalation_level, current_cycle_number) VALUES
    ('00000000-0000-0000-0000-000000001901', '00000000-0000-0000-0000-000000001900',
     '2026-12-01 09:00+00', '2026-12-08 09:06+00', 'in_progress', 'l2', 2),
    ('00000000-0000-0000-0000-000000001902', '00000000-0000-0000-0000-000000001900',
     '2026-12-08 09:00+00', '2026-12-08 09:39+00', 'closed', 'l1', 1),
    ('00000000-0000-0000-0000-000000001965', '00000000-0000-0000-0000-000000001964',
     '2026-12-08 09:00+00', '2026-12-08 09:01+00', 'in_progress', 'l1', 1);
INSERT INTO public.company_sla_policies VALUES
    ('00000000-0000-0000-0000-00000000190a', '00000000-0000-0000-0000-000000001900', 1,
     15, 60, 10, 5, 30, 5),
    ('00000000-0000-0000-0000-00000000196e', '00000000-0000-0000-0000-000000001964', 1,
     15, 60, 10, 5, 30, 5);
INSERT INTO public.company_schedule_versions VALUES
    ('00000000-0000-0000-0000-00000000190b', '00000000-0000-0000-0000-000000001900',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]'),
    ('00000000-0000-0000-0000-00000000190c', '00000000-0000-0000-0000-000000001900', '[]'),
    ('00000000-0000-0000-0000-00000000196f', '00000000-0000-0000-0000-000000001964',
     '[{"day_of_week":2,"is_working_day":true,"start_time":"09:00","end_time":"17:00","timezone":"UTC"}]');
INSERT INTO public.company_schedules VALUES
    ('00000000-0000-0000-0000-000000001900', 2, true, '12:00', '18:00', 'Europe/Moscow');
INSERT INTO public.ticket_cycles (
    ticket_id, cycle_number, sla_policy_id, schedule_version_id, escalation_level,
    started_at, escalated_at, first_response_at, closed_at
) VALUES
    ('00000000-0000-0000-0000-000000001901', 1, '00000000-0000-0000-0000-00000000190a',
     '00000000-0000-0000-0000-00000000190b', 'l1', '2026-12-01 09:00+00', NULL, NULL, '2026-12-01 10:00+00'),
    ('00000000-0000-0000-0000-000000001901', 2, '00000000-0000-0000-0000-00000000190a',
     '00000000-0000-0000-0000-00000000190b', 'l2', '2026-12-08 09:00+00', '2026-12-08 09:05+00', '2026-12-08 09:03+00', NULL),
    ('00000000-0000-0000-0000-000000001902', 1, '00000000-0000-0000-0000-00000000190a',
     '00000000-0000-0000-0000-00000000190c', 'l1', '2026-12-08 09:00+00', NULL, '2026-12-08 09:04+00', '2026-12-08 09:39+00'),
    ('00000000-0000-0000-0000-000000001965', 1, '00000000-0000-0000-0000-00000000196e',
     '00000000-0000-0000-0000-00000000196f', 'l1', '2026-12-08 09:00+00', NULL, '2026-12-08 09:01+00', NULL);
