-- The same roles as the big setup (deploy/helm/eks-platform, db-bootstrap): none of them is a
-- superuser or may bypass row-level security. Safe to run again.
\getenv app_pw APP_DB_PASSWORD
\getenv migrator_pw MIGRATOR_DB_PASSWORD
\getenv temporal_pw TEMPORAL_DB_PASSWORD
\getenv odoo_pw ODOO_DB_PASSWORD
SELECT format('CREATE ROLE %I', r) FROM unnest(ARRAY['cashflow_migrator', 'cashflow_app',
  'cashflow_lookup', 'temporal', 'odoo']) AS r
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec
SELECT format('ALTER ROLE cashflow_migrator LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD %L', :'migrator_pw') \gexec
SELECT format('ALTER ROLE cashflow_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD %L', :'app_pw') \gexec
ALTER ROLE cashflow_lookup NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
GRANT cashflow_lookup TO cashflow_migrator WITH INHERIT FALSE, SET TRUE;
SELECT format('ALTER ROLE temporal LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD %L', :'temporal_pw') \gexec
SELECT format('ALTER ROLE odoo LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE CONNECTION LIMIT 12 PASSWORD %L', :'odoo_pw') \gexec
