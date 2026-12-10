#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
initial_password="test s'la%:74"
rotated_password='test-sla-rotated-75'

postgres_container="$(docker run --rm -d \
    -e POSTGRES_PASSWORD=sla-bootstrap-test-admin \
    -e POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 \
    postgres:16.6-alpine)"
trap 'docker stop "$postgres_container" >/dev/null' EXIT

for attempt in {1..30}; do
    if docker exec "$postgres_container" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then
        break
    fi
    sleep 1
done
docker exec "$postgres_container" pg_isready -h 127.0.0.1 -U postgres >/dev/null

admin_sql() {
    docker exec "$postgres_container" psql -X -v ON_ERROR_STOP=1 -Atq -U postgres -d postgres "$@"
}

bootstrap() {
    docker exec -i -e "SLA_DB_PASSWORD=$1" "$postgres_container" \
        psql -X -v ON_ERROR_STOP=1 -q -U postgres -d postgres < "$repo_dir/deploy/postgres/setup-sla-login.sql"
}

sla_sql() {
    local password="$1"
    shift
    docker exec -e "PGPASSWORD=$password" "$postgres_container" \
        psql -X -w -v ON_ERROR_STOP=1 -Atq -h 127.0.0.1 -U sla_login -d postgres "$@"
}

expect_failure() {
    if "$@" >/dev/null 2>&1; then
        printf 'Expected failure from %s\n' "$1" >&2
        exit 1
    fi
}

expect_value() {
    local expected="$1"
    local actual="$2"
    if [[ "$actual" != "$expected" ]]; then
        printf 'Expected %q, got %q\n' "$expected" "$actual" >&2
        exit 1
    fi
}

expect_failure bootstrap "$initial_password"
expect_value 0 "$(admin_sql -c "SELECT count(*) FROM pg_roles WHERE rolname = 'sla_login'")"
printf 'Passed: missing backend roles roll back setup\n'

admin_sql -c '
    CREATE ROLE analytics_svc NOLOGIN NOBYPASSRLS;
    CREATE ROLE analytics_background_svc NOLOGIN BYPASSRLS;
    CREATE ROLE support_api_svc NOLOGIN NOBYPASSRLS;
    GRANT analytics_svc TO analytics_background_svc;
'

expect_failure bootstrap ''
expect_value 0 "$(admin_sql -c "SELECT count(*) FROM pg_roles WHERE rolname = 'sla_login'")"
printf 'Passed: empty password is rejected\n'

bootstrap "$initial_password"
expect_value sla_login "$(sla_sql "$initial_password" -c 'SELECT current_user')"
expect_value analytics_svc "$(sla_sql "$initial_password" -c 'SET ROLE analytics_svc; SELECT current_user')"
expect_value analytics_background_svc "$(
    sla_sql "$initial_password" -c 'SET ROLE analytics_background_svc; SELECT current_user'
)"
expect_value f "$(sla_sql "$initial_password" -c "SELECT pg_has_role(current_user, 'analytics_background_svc', 'USAGE')")"
expect_value f "$(admin_sql -c "
    SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
    FROM pg_roles WHERE rolname = 'sla_login'
")"
expect_failure sla_sql "$initial_password" -c 'SET ROLE support_api_svc'
printf 'Passed: login can switch to analytics roles only and does not inherit background privileges\n'

bootstrap "$initial_password"
bootstrap "$rotated_password"
expect_failure sla_sql "$initial_password" -c 'SELECT current_user'
expect_value sla_login "$(sla_sql "$rotated_password" -c 'SELECT current_user')"
printf 'Passed: rerunning setup is safe and can rotate the dedicated password\n'

admin_sql -c 'ALTER ROLE sla_login CREATEDB'
expect_failure bootstrap 'unapplied-password'
expect_value sla_login "$(sla_sql "$rotated_password" -c 'SELECT current_user')"
printf 'Passed: setup leaves an incompatible existing login untouched\n'
