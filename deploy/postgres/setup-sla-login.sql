\set ON_ERROR_STOP on
\set sla_db_password ''
\getenv sla_db_password SLA_DB_PASSWORD

SELECT :'sla_db_password' <> '' AS sla_password_present \gset
\if :sla_password_present
\else
DO $setup$
BEGIN
    RAISE EXCEPTION 'SLA_DB_PASSWORD must be set';
END
$setup$;
\endif

BEGIN;

DO $setup$
DECLARE
    login_role pg_roles%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('deploy:setup-sla-login'));
    SELECT * INTO login_role FROM pg_roles WHERE rolname = 'sla_login';

    IF NOT FOUND THEN
        CREATE ROLE sla_login LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    ELSIF NOT login_role.rolcanlogin OR login_role.rolinherit OR login_role.rolsuper
          OR login_role.rolcreatedb OR login_role.rolcreaterole OR login_role.rolreplication
          OR login_role.rolbypassrls OR EXISTS (
              SELECT 1
              FROM pg_auth_members AS membership
              JOIN pg_roles AS granted_role ON granted_role.oid = membership.roleid
              WHERE membership.member = login_role.oid
                AND (granted_role.rolname NOT IN ('analytics_svc', 'analytics_background_svc') OR membership.admin_option)
          ) THEN
        RAISE EXCEPTION 'Existing sla_login has incompatible privileges';
    END IF;
END
$setup$;

ALTER ROLE sla_login PASSWORD :'sla_db_password';
GRANT analytics_svc, analytics_background_svc TO sla_login WITH INHERIT FALSE, SET TRUE;

COMMIT;
