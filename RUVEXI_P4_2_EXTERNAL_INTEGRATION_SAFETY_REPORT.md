# RUVEXI P4.2 — External Integration & Worker Safety Report

- **Centralized Kill Switches (`app/core/config.py`):**
  - `is_whatsapp_delivery_disabled()` -> `True` in UAT unless `UAT_ALLOW_WHATSAPP_LIVE=true`
  - `is_email_delivery_disabled()` -> `True` in UAT unless `UAT_ALLOW_EMAIL_LIVE=true`
  - `is_razorpay_live_rejected()` -> `True` in UAT if `RAZORPAY_LIVE_MODE=true` or `RAZORPAY_KEY_ID` starts with `rzp_live_`
  - `is_background_worker_delivery_allowed()` -> `False` in UAT unless `UAT_ALLOW_WORKER_DELIVERY=true`

## Enforced Across HTTP & Background Workers
1. **WhatsApp (`app/services/whatsapp_service.py`):** `send_text_message` and `send_template_message` return `blocked_by_uat_guard: True, is_live: False` in UAT before any `graph.facebook.com` call.
2. **Email (`app/services/email_service.py`):** `send_email_via_resend` returns `sent: False, blocked_by_uat_guard: True` in UAT and recipient email logging on missing API key was removed.
3. **Razorpay (`app/services/razorpay_service.py`):** `create_subscription_order` and `create_order` reject live mode/keys in UAT (`blocked_by_uat_guard: True`).
4. **Background Worker (`app/services/whatsapp/scheduler.py`):** `WhatsAppScheduler.run_once()` exits immediately with `uat_disabled: 1` in UAT so retry queues, owner reports, and scheduled campaigns cannot dispatch live messages.
