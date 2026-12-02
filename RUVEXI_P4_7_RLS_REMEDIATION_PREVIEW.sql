-- =============================================================================
-- RUVEXI P4.7 — Production RLS Remediation Preview (DO NOT EXECUTE HERE)
-- Purpose: Add tenant-scoped policies for RLS-enabled tables that currently lack
--          policies, without setting FORCE ROW LEVEL SECURITY so FastAPI (`postgres`)
--          continues operating via application-layer tenant authorization.
-- Precondition: Review table-by-table access paths before applying.
-- =============================================================================

BEGIN;

DO $$
DECLARE
  tbl TEXT;
  missing_policy_tables TEXT[] := ARRAY[
    'users', 'invitations', 'otps', 'payments', 'branches',
    'followups', 'feedbacks', 'whatsapp_connections', 'whatsapp_audit_logs',
    'whatsapp_message_logs', 'whatsapp_messages', 'whatsapp_notification_preferences',
    'whatsapp_templates', 'whatsapp_webhook_events',
    'ai_usage_records', 'ai_audit_logs',
    'ai_receptionist_settings', 'ai_receptionist_conversations',
    'ai_receptionist_messages', 'ai_receptionist_action_audits',
    'marketing_campaigns', 'marketing_campaign_offers',
    'marketing_campaign_recipients', 'marketing_campaign_events',
    'marketing_consent_records'
  ];
BEGIN
  FOREACH tbl IN ARRAY missing_policy_tables LOOP
    IF EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = tbl AND column_name = 'salon_id'
    ) THEN
      EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
      EXECUTE format('DROP POLICY IF EXISTS ruvexi_prod_%I_tenant ON public.%I', tbl, tbl);
      EXECUTE format(
        'CREATE POLICY ruvexi_prod_%I_tenant ON public.%I FOR ALL TO authenticated USING (salon_id = public.get_current_tenant_id()) WITH CHECK (salon_id = public.get_current_tenant_id())',
        tbl, tbl
      );
    END IF;
  END LOOP;
END $$;

COMMIT;
