-- Ekayan Info Portal — Phase 2 Supabase RLS Hardening Migration
-- Do NOT edit portal_migration.sql in place.
--
-- Pre-migration backup query (run first in Supabase SQL Editor and save output):
--   SELECT tablename, policyname, roles, cmd, qual
--   FROM pg_policies WHERE schemaname = 'public';

BEGIN;

-- Ensure RLS is enabled on both tables
ALTER TABLE public.opportunities ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_state ENABLE ROW LEVEL SECURITY;

-- Dynamically drop ALL existing policies on public.opportunities and public.bot_state
-- so no legacy permissive policy remains regardless of its name.
DO $$
DECLARE
    pol RECORD;
BEGIN
    FOR pol IN
        SELECT tablename, policyname
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename IN ('opportunities', 'bot_state')
    LOOP
        EXECUTE format(
            'DROP POLICY IF EXISTS %I ON public.%I;',
            pol.policyname,
            pol.tablename
        );
    END LOOP;
END
$$;

-- Defense in depth: revoke write privileges on opportunities and all privileges on bot_state
REVOKE INSERT, UPDATE, DELETE ON public.opportunities FROM anon, authenticated;
REVOKE ALL ON public.bot_state FROM anon, authenticated;

-- Allow public/logged-in read access ONLY to approved opportunities.
-- All writes and pending/rejected reads happen server-side via SUPABASE_SERVICE_ROLE_KEY (bypasses RLS).
-- bot_state has zero policies for anon/authenticated.
CREATE POLICY "Allow anon and authenticated read of approved opportunities"
    ON public.opportunities
    FOR SELECT
    TO anon, authenticated
    USING (status = 'approved');

COMMIT;
