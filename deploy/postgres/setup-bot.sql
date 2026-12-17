\set ON_ERROR_STOP on
\getenv company_id COMPANY_ID
\getenv service_token API_SERVICE_TOKEN

-- Retry safely, but never reactivate a revoked token or move it between companies.
SELECT length(:'service_token') >= 32 AND NOT EXISTS (
    SELECT FROM bot_service_tokens
    WHERE token_hash = encode(public.digest(:'service_token', 'sha256'), 'hex')
      AND (company_id <> :'company_id'::uuid OR revoked_at IS NOT NULL)
) AS valid_token \gset
\if :valid_token
INSERT INTO bot_service_tokens (company_id, token_hash)
VALUES (:'company_id'::uuid, encode(public.digest(:'service_token', 'sha256'), 'hex'))
ON CONFLICT (token_hash) DO NOTHING;
\else
DO $$ BEGIN RAISE EXCEPTION 'Use a new API_SERVICE_TOKEN of at least 32 characters'; END $$;
\endif
