-- =============================================================================
-- RUVEXI UAT Supabase Row-Level Security (RLS) Policy Script
-- Target: Dedicated UAT Supabase PostgreSQL ONLY (never run blindly on prod).
-- Design notes:
--   1. Zero permissive USING (true) policies.
--   2. Does NOT set FORCE ROW LEVEL SECURITY so the backend postgres/service_role
--      connection continues operating via FastAPI's explicit tenant filters.
--   3. Enforces salon_id isolation for any direct Supabase client JWT access.
-- =============================================================================

BEGIN;

-- 1. Salons table (scoped by salon id)
ALTER TABLE IF EXISTS public.salons ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ruvexi_uat_salons_select ON public.salons;
CREATE POLICY ruvexi_uat_salons_select ON public.salons
  FOR SELECT TO authenticated
  USING (id = (auth.jwt() ->> 'salon_id'));

DROP POLICY IF EXISTS ruvexi_uat_salons_update ON public.salons;
CREATE POLICY ruvexi_uat_salons_update ON public.salons
  FOR UPDATE TO authenticated
  USING (id = (auth.jwt() ->> 'salon_id') AND (auth.jwt() ->> 'role') IN ('owner', 'SALON_MANAGER', 'manager'))
  WITH CHECK (id = (auth.jwt() ->> 'salon_id'));

-- 2. Tenant-owned tables scoped by salon_id
DO $$
DECLARE
  tbl TEXT;
  tenant_tables TEXT[] := ARRAY[
    'users',
    'customers',
    'appointments',
    'staff',
    'services',
    'inventory',
    'invoices',
    'follow_ups',
    'feedbacks',
    'wallet_transactions',
    'refunds',
    'ai_usage_records',
    'ai_audit_logs',
    'ai_receptionist_settings',
    'ai_receptionist_conversations',
    'ai_receptionist_messages',
    'ai_receptionist_action_audits',
    'marketing_campaigns',
    'marketing_campaign_offers',
    'marketing_campaign_recipients',
    'marketing_campaign_events',
    'marketing_consent_records'
  ];
BEGIN
  FOREACH tbl IN ARRAY tenant_tables LOOP
    IF EXISTS (
      SELECT 1 FROM information_schema.tables
      WHERE table_schema = 'public' AND table_name = tbl
    ) AND EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = tbl AND column_name = 'salon_id'
    ) THEN
      EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);

      EXECUTE format('DROP POLICY IF EXISTS ruvexi_uat_%I_select ON public.%I', tbl, tbl);
      EXECUTE format(
        'CREATE POLICY ruvexi_uat_%I_select ON public.%I FOR SELECT TO authenticated USING (salon_id = (auth.jwt() ->> ''salon_id''))',
        tbl, tbl
      );

      EXECUTE format('DROP POLICY IF EXISTS ruvexi_uat_%I_insert ON public.%I', tbl, tbl);
      EXECUTE format(
        'CREATE POLICY ruvexi_uat_%I_insert ON public.%I FOR INSERT TO authenticated WITH CHECK (salon_id = (auth.jwt() ->> ''salon_id''))',
        tbl, tbl
      );

      EXECUTE format('DROP POLICY IF EXISTS ruvexi_uat_%I_update ON public.%I', tbl, tbl);
      EXECUTE format(
        'CREATE POLICY ruvexi_uat_%I_update ON public.%I FOR UPDATE TO authenticated USING (salon_id = (auth.jwt() ->> ''salon_id'')) WITH CHECK (salon_id = (auth.jwt() ->> ''salon_id''))',
        tbl, tbl
      );

      EXECUTE format('DROP POLICY IF EXISTS ruvexi_uat_%I_delete ON public.%I', tbl, tbl);
      EXECUTE format(
        'CREATE POLICY ruvexi_uat_%I_delete ON public.%I FOR DELETE TO authenticated USING (salon_id = (auth.jwt() ->> ''salon_id'') AND (auth.jwt() ->> ''role'') IN (''owner'', ''SALON_MANAGER'', ''manager''))',
        tbl, tbl
      );
    END IF;
  END LOOP;
END $$;

COMMIT;
