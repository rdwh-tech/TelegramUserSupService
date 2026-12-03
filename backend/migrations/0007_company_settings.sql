ALTER TABLE company_sla_policies ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
