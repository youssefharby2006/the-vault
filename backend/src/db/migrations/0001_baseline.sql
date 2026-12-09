-- The initial schema is created by backend/src/db/chunks.sql when PostgreSQL's
-- data volume is empty. Recording this no-op establishes the migration ledger
-- for existing databases; later changes belong in 0002_<description>.sql.
SELECT 1;
