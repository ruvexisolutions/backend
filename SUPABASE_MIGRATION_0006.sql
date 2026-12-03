BEGIN;

CREATE TABLE IF NOT EXISTS alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 0001_baseline_schema

CREATE TABLE IF NOT EXISTS otps (
    id VARCHAR(64) NOT NULL, 
    phone VARCHAR(128), 
    email VARCHAR(128), 
    otp_hash VARCHAR(256) NOT NULL, 
    expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    attempts INTEGER, 
    is_used BOOLEAN, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id)
);

ALTER TABLE otps ADD COLUMN IF NOT EXISTS email VARCHAR(128);
ALTER TABLE otps ADD COLUMN IF NOT EXISTS attempts INTEGER DEFAULT 0;
ALTER TABLE otps ADD COLUMN IF NOT EXISTS is_used BOOLEAN DEFAULT false;

CREATE INDEX IF NOT EXISTS ix_otps_phone ON otps (phone);

CREATE INDEX IF NOT EXISTS ix_otps_email ON otps (email);

CREATE TABLE IF NOT EXISTS salons (
    id VARCHAR(64) NOT NULL, 
    name VARCHAR(255) NOT NULL, 
    slug VARCHAR(128), 
    branch VARCHAR(128), 
    city VARCHAR(128), 
    currency VARCHAR(10), 
    chairs INTEGER, 
    category VARCHAR(128), 
    logo_url TEXT, 
    logo TEXT, 
    tagline VARCHAR(255), 
    banner_preset VARCHAR(64), 
    banner_url TEXT, 
    banner_gradient VARCHAR(255), 
    accent_color VARCHAR(32), 
    gstin VARCHAR(32), 
    auto_gst BOOLEAN, 
    phone VARCHAR(32), 
    email VARCHAR(128), 
    address VARCHAR(255), 
    timing VARCHAR(128), 
    rating FLOAT, 
    review_count INTEGER, 
    trial_started_at TIMESTAMP WITHOUT TIME ZONE, 
    trial_ends_at TIMESTAMP WITHOUT TIME ZONE, 
    subscription_status VARCHAR(32), 
    subscription_plan VARCHAR(64), 
    upi_id VARCHAR(128), 
    upi_payee_name VARCHAR(128), 
    upi_enabled BOOLEAN, 
    cash_enabled BOOLEAN, 
    payment_instructions TEXT, 
    bank_account_name VARCHAR(128), 
    bank_account_number VARCHAR(64), 
    bank_ifsc VARCHAR(32), 
    bank_name VARCHAR(128), 
    whatsapp_phone_number_id VARCHAR(128), 
    whatsapp_waba_id VARCHAR(128), 
    whatsapp_access_token TEXT, 
    whatsapp_display_number VARCHAR(32), 
    whatsapp_verified_name VARCHAR(128), 
    whatsapp_quality_rating VARCHAR(32), 
    whatsapp_status VARCHAR(32), 
    whatsapp_webhook_verified BOOLEAN, 
    whatsapp_last_tested_at TIMESTAMP WITHOUT TIME ZONE, 
    whatsapp_error_message TEXT, 
    whatsapp_templates_status VARCHAR(64), 
    PRIMARY KEY (id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_salons_slug ON salons (slug);

CREATE TABLE IF NOT EXISTS whatsapp_audit_logs (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64), 
    actor_user_id VARCHAR(64), 
    channel_type VARCHAR(16) NOT NULL, 
    action VARCHAR(64) NOT NULL, 
    details TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_audit_logs_tenant_id ON whatsapp_audit_logs (tenant_id);

CREATE TABLE IF NOT EXISTS ai_receptionist_settings (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    enabled BOOLEAN NOT NULL, 
    webchat_enabled BOOLEAN NOT NULL, 
    whatsapp_enabled BOOLEAN NOT NULL, 
    handoff_enabled BOOLEAN NOT NULL, 
    auto_create_customer BOOLEAN NOT NULL, 
    welcome_message TEXT NOT NULL, 
    booking_policies TEXT NOT NULL, 
    faq_json TEXT NOT NULL, 
    handoff_notification_channel VARCHAR(32) NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_ai_receptionist_settings_salon_id ON ai_receptionist_settings (salon_id);

CREATE TABLE IF NOT EXISTS appointments (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    customer_id VARCHAR(64) NOT NULL, 
    customer_name VARCHAR(128) NOT NULL, 
    customer_phone VARCHAR(32), 
    staff_id VARCHAR(64), 
    staff_name VARCHAR(128), 
    service_id VARCHAR(64), 
    service_name VARCHAR(128), 
    date VARCHAR(32), 
    start_time VARCHAR(32), 
    end_time VARCHAR(32), 
    time VARCHAR(32), 
    duration_minutes INTEGER, 
    price FLOAT, 
    chair_number INTEGER, 
    status VARCHAR(32), 
    source VARCHAR(32), 
    notes TEXT, 
    created_at VARCHAR(64), 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS branches (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    name VARCHAR(128) NOT NULL, 
    code VARCHAR(32), 
    address VARCHAR(255), 
    city VARCHAR(64), 
    phone VARCHAR(32), 
    email VARCHAR(128), 
    chairs INTEGER, 
    is_active BOOLEAN, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    upi_id VARCHAR(128), 
    upi_payee_name VARCHAR(128), 
    upi_enabled BOOLEAN, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cash_register_shifts (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    opened_by_user_id VARCHAR(64), 
    opened_by_name VARCHAR(128), 
    closed_by_user_id VARCHAR(64), 
    closed_by_name VARCHAR(128), 
    opening_float FLOAT, 
    cash_sales FLOAT, 
    upi_sales FLOAT, 
    card_sales FLOAT, 
    total_sales FLOAT, 
    expected_cash FLOAT, 
    counted_cash FLOAT, 
    cash_variance FLOAT, 
    status VARCHAR(32), 
    notes TEXT, 
    opened_at TIMESTAMP WITHOUT TIME ZONE, 
    closed_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_cash_register_shifts_salon_id ON cash_register_shifts (salon_id);

CREATE TABLE IF NOT EXISTS customers (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    name VARCHAR(128) NOT NULL, 
    phone VARCHAR(32) NOT NULL, 
    email VARCHAR(128), 
    gender VARCHAR(32), 
    birthday VARCHAR(64), 
    total_visits INTEGER, 
    visits_count INTEGER, 
    total_spend FLOAT, 
    total_spent FLOAT, 
    loyalty_points INTEGER, 
    last_visit_date VARCHAR(64), 
    tags_json TEXT, 
    notes TEXT, 
    last_service VARCHAR(128), 
    preferred_staff VARCHAR(128), 
    vip_tier VARCHAR(64), 
    branch_id VARCHAR(64), 
    formula_notes TEXT, 
    patch_test_status VARCHAR(64), 
    patch_test_date VARCHAR(64), 
    allergies VARCHAR(255), 
    wallet_balance FLOAT, 
    rebooking_cadence_days INTEGER, 
    whatsapp_opt_in BOOLEAN, 
    whatsapp_marketing_opt_in BOOLEAN, 
    whatsapp_last_inbound_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at VARCHAR(64), 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_customers_phone ON customers (phone);

CREATE TABLE IF NOT EXISTS expenses (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    title VARCHAR(128) NOT NULL, 
    category VARCHAR(64), 
    amount FLOAT NOT NULL, 
    payment_method VARCHAR(32), 
    date VARCHAR(32), 
    recorded_by_name VARCHAR(128), 
    notes TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_expenses_salon_id ON expenses (salon_id);

CREATE TABLE IF NOT EXISTS feedbacks (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    customer_name VARCHAR(128) NOT NULL, 
    customer_phone VARCHAR(32), 
    staff_name VARCHAR(128), 
    service_name VARCHAR(128), 
    rating INTEGER, 
    comment TEXT, 
    date VARCHAR(64), 
    tags_json TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS followups (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    customer_id VARCHAR(64), 
    customer_name VARCHAR(128), 
    customer_phone VARCHAR(32), 
    service_name VARCHAR(128), 
    trigger_reason VARCHAR(128), 
    suggested_message TEXT, 
    status VARCHAR(32), 
    due_date VARCHAR(32), 
    campaign_type VARCHAR(64), 
    discount_offer VARCHAR(64), 
    created_at VARCHAR(64), 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS inventory (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    name VARCHAR(128) NOT NULL, 
    category VARCHAR(64), 
    sku VARCHAR(64), 
    current_stock INTEGER, 
    min_threshold INTEGER, 
    cost_price FLOAT, 
    selling_price FLOAT, 
    retail_price FLOAT, 
    brand VARCHAR(64), 
    usage_type VARCHAR(64), 
    unit VARCHAR(32), 
    supplier VARCHAR(128), 
    last_restocked VARCHAR(64), 
    PRIMARY KEY (id), 
    CONSTRAINT uq_inventory_salon_sku UNIQUE (salon_id, sku), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_inventory_sku ON inventory (sku);

CREATE TABLE IF NOT EXISTS services (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    category VARCHAR(64), 
    name VARCHAR(128) NOT NULL, 
    duration_minutes INTEGER, 
    buffer_minutes INTEGER, 
    price FLOAT NOT NULL, 
    description TEXT, 
    material_used VARCHAR(255), 
    material_item_id VARCHAR(64), 
    material_quantity FLOAT, 
    material_unit VARCHAR(32), 
    is_online_bookable BOOLEAN, 
    is_active BOOLEAN, 
    popular BOOLEAN, 
    image_url TEXT, 
    branch_prices_json TEXT, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS staff (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    name VARCHAR(128) NOT NULL, 
    phone VARCHAR(32), 
    email VARCHAR(128), 
    role VARCHAR(64), 
    commission_rate FLOAT, 
    is_clocked_in BOOLEAN, 
    clocked_in_at VARCHAR(64), 
    today_earnings FLOAT, 
    today_commission FLOAT, 
    today_revenue FLOAT, 
    today_services_count INTEGER, 
    total_services_completed INTEGER, 
    is_active BOOLEAN, 
    avatar VARCHAR(512), 
    specialties_json TEXT, 
    status VARCHAR(32), 
    rating FLOAT, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS whatsapp_connections (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64) NOT NULL, 
    waba_id VARCHAR(128), 
    phone_number_id VARCHAR(128), 
    display_phone_number VARCHAR(32), 
    verified_name VARCHAR(128), 
    quality_rating VARCHAR(32), 
    encrypted_access_token TEXT, 
    connection_status VARCHAR(32), 
    connected_at TIMESTAMP WITHOUT TIME ZONE, 
    token_expiry TIMESTAMP WITHOUT TIME ZONE, 
    token_validation_status VARCHAR(32), 
    webhook_subscription_status VARCHAR(32), 
    last_verified_at TIMESTAMP WITHOUT TIME ZONE, 
    error_message TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    updated_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_connections_phone_number_id ON whatsapp_connections (phone_number_id);

CREATE INDEX IF NOT EXISTS ix_whatsapp_connections_waba_id ON whatsapp_connections (waba_id);

CREATE UNIQUE INDEX IF NOT EXISTS ix_whatsapp_connections_tenant_id ON whatsapp_connections (tenant_id);

CREATE TABLE IF NOT EXISTS whatsapp_message_logs (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64), 
    channel_type VARCHAR(16) NOT NULL, 
    recipient_number VARCHAR(32) NOT NULL, 
    customer_name VARCHAR(128), 
    message_type VARCHAR(64) NOT NULL, 
    template_name VARCHAR(128), 
    meta_message_id VARCHAR(128), 
    delivery_status VARCHAR(32), 
    failure_reason TEXT, 
    idempotency_key VARCHAR(160), 
    retry_count INTEGER, 
    max_retries INTEGER, 
    next_retry_at TIMESTAMP WITHOUT TIME ZONE, 
    payload_json TEXT, 
    sent_at TIMESTAMP WITHOUT TIME ZONE, 
    delivered_at TIMESTAMP WITHOUT TIME ZONE, 
    read_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    updated_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_delivery_status ON whatsapp_message_logs (delivery_status);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_tenant_id ON whatsapp_message_logs (tenant_id);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_message_type ON whatsapp_message_logs (message_type);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_channel_type ON whatsapp_message_logs (channel_type);

CREATE UNIQUE INDEX IF NOT EXISTS ix_whatsapp_message_logs_idempotency_key ON whatsapp_message_logs (idempotency_key);

CREATE INDEX IF NOT EXISTS ix_wml_tenant_channel ON whatsapp_message_logs (tenant_id, channel_type);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_meta_message_id ON whatsapp_message_logs (meta_message_id);

CREATE INDEX IF NOT EXISTS ix_wml_retry_queue ON whatsapp_message_logs (delivery_status, next_retry_at);

CREATE INDEX IF NOT EXISTS ix_whatsapp_message_logs_recipient_number ON whatsapp_message_logs (recipient_number);

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    recipient_phone VARCHAR(32) NOT NULL, 
    customer_name VARCHAR(128), 
    message_type VARCHAR(64) NOT NULL, 
    template_name VARCHAR(64), 
    meta_message_id VARCHAR(128), 
    status VARCHAR(32), 
    idempotency_key VARCHAR(128), 
    error_details TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    updated_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_messages_idempotency_key ON whatsapp_messages (idempotency_key);

CREATE INDEX IF NOT EXISTS ix_whatsapp_messages_meta_message_id ON whatsapp_messages (meta_message_id);

CREATE INDEX IF NOT EXISTS ix_whatsapp_messages_salon_id ON whatsapp_messages (salon_id);

CREATE TABLE IF NOT EXISTS whatsapp_templates (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64), 
    template_name VARCHAR(128) NOT NULL, 
    language VARCHAR(32), 
    category VARCHAR(32), 
    approval_status VARCHAR(32), 
    channel_type VARCHAR(16) NOT NULL, 
    body_preview TEXT, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    updated_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_wtpl_tenant_channel ON whatsapp_templates (tenant_id, channel_type);

CREATE INDEX IF NOT EXISTS ix_whatsapp_templates_tenant_id ON whatsapp_templates (tenant_id);

CREATE TABLE IF NOT EXISTS whatsapp_webhook_events (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64), 
    channel_type VARCHAR(16) NOT NULL, 
    event_id VARCHAR(160) NOT NULL, 
    event_type VARCHAR(64) NOT NULL, 
    processing_status VARCHAR(32), 
    raw_payload TEXT, 
    error_message TEXT, 
    received_at TIMESTAMP WITHOUT TIME ZONE, 
    processed_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_webhook_events_tenant_id ON whatsapp_webhook_events (tenant_id);

CREATE UNIQUE INDEX IF NOT EXISTS ix_whatsapp_webhook_events_event_id ON whatsapp_webhook_events (event_id);

CREATE TABLE IF NOT EXISTS inventory_ledger (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    item_id VARCHAR(64) NOT NULL, 
    item_name VARCHAR(128) NOT NULL, 
    change_qty INTEGER NOT NULL, 
    previous_stock INTEGER, 
    new_stock INTEGER, 
    reason VARCHAR(128), 
    performed_by VARCHAR(128), 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(item_id) REFERENCES inventory (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_inventory_ledger_salon_id ON inventory_ledger (salon_id);

CREATE TABLE IF NOT EXISTS marketing_consent_records (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    customer_id VARCHAR(64) NOT NULL, 
    channel VARCHAR(24) NOT NULL, 
    consent_category VARCHAR(48) NOT NULL, 
    consent_status VARCHAR(24) NOT NULL, 
    consent_source VARCHAR(64) NOT NULL, 
    consent_scope VARCHAR(128) NOT NULL, 
    evidence_ref VARCHAR(255), 
    consented_at TIMESTAMP WITHOUT TIME ZONE, 
    withdrawn_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_mkt_consent_cust_ch_cat UNIQUE (salon_id, customer_id, channel, consent_category), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_mkt_consent_salon_status ON marketing_consent_records (salon_id, consent_status);

CREATE INDEX IF NOT EXISTS ix_marketing_consent_records_salon_id ON marketing_consent_records (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_consent_records_customer_id ON marketing_consent_records (customer_id);

CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    name VARCHAR(128) NOT NULL, 
    email VARCHAR(128) NOT NULL, 
    phone VARCHAR(32) DEFAULT '', 
    password_hash VARCHAR(256) DEFAULT '', 
    role VARCHAR(32) DEFAULT 'SALON_MANAGER', 
    avatar VARCHAR(512) DEFAULT '', 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);

CREATE TABLE IF NOT EXISTS invitations (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    email VARCHAR(128) NOT NULL, 
    name VARCHAR(128) DEFAULT 'Receptionist', 
    role VARCHAR(32) DEFAULT 'SALON_RECEPTIONIST', 
    token VARCHAR(128) NOT NULL, 
    is_accepted BOOLEAN DEFAULT false, 
    expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_invitations_email ON invitations (email);

CREATE UNIQUE INDEX IF NOT EXISTS ix_invitations_token ON invitations (token);

CREATE TABLE IF NOT EXISTS invoices (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64) DEFAULT '', 
    invoice_number VARCHAR(64) NOT NULL, 
    customer_id VARCHAR(64) DEFAULT 'cst_walkin', 
    customer_name VARCHAR(128) NOT NULL, 
    customer_phone VARCHAR(32) DEFAULT '', 
    staff_id VARCHAR(64) DEFAULT '', 
    staff_name VARCHAR(128) DEFAULT '', 
    items_json TEXT DEFAULT '[]', 
    subtotal FLOAT DEFAULT '0.0', 
    discount_percent FLOAT DEFAULT '0.0', 
    discount_amount FLOAT DEFAULT '0.0', 
    tax_percent FLOAT DEFAULT '0.0', 
    cgst FLOAT DEFAULT '0.0', 
    sgst FLOAT DEFAULT '0.0', 
    tax_amount FLOAT DEFAULT '0.0', 
    grand_total FLOAT DEFAULT '0.0', 
    payment_method VARCHAR(32) DEFAULT 'UPI', 
    payment_breakdown_json TEXT DEFAULT '{}', 
    status VARCHAR(32) DEFAULT 'paid', 
    amount_received FLOAT DEFAULT '0.0', 
    change_given FLOAT DEFAULT '0.0', 
    verified_by_name VARCHAR(128), 
    verified_by_user_id VARCHAR(64), 
    payment_reference VARCHAR(128), 
    paid_at TIMESTAMP WITHOUT TIME ZONE, 
    refund_amount FLOAT DEFAULT '0.0', 
    refund_reason TEXT, 
    refunded_at TIMESTAMP WITHOUT TIME ZONE, 
    points_redeemed INTEGER DEFAULT '0', 
    points_discount FLOAT DEFAULT '0.0', 
    tip_amount FLOAT DEFAULT '0.0', 
    notes TEXT DEFAULT '', 
    date VARCHAR(64) DEFAULT '', 
    created_at VARCHAR(64) DEFAULT '', 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_invoices_invoice_number ON invoices (invoice_number);

CREATE TABLE IF NOT EXISTS payments (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    invoice_id VARCHAR(64) NOT NULL, 
    amount FLOAT DEFAULT '0.0' NOT NULL, 
    currency VARCHAR(10) DEFAULT 'INR', 
    method VARCHAR(32) DEFAULT 'CASH' NOT NULL, 
    status VARCHAR(32) DEFAULT 'pending', 
    provider_ref_id VARCHAR(255), 
    verification_method VARCHAR(64) DEFAULT 'manual_receptionist_verification', 
    verified_by_user_id VARCHAR(64), 
    verified_by_name VARCHAR(128), 
    amount_received FLOAT DEFAULT '0.0', 
    change_given FLOAT DEFAULT '0.0', 
    upi_vpa_snapshot VARCHAR(128), 
    upi_payee_name_snapshot VARCHAR(128), 
    upi_uri_snapshot TEXT, 
    notes TEXT, 
    audit_metadata_json TEXT DEFAULT '{}', 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    confirmed_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_payments_salon_id ON payments (salon_id);

CREATE INDEX IF NOT EXISTS ix_payments_invoice_id ON payments (invoice_id);

CREATE TABLE IF NOT EXISTS ai_receptionist_conversations (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    channel VARCHAR(24) NOT NULL, 
    channel_account_id VARCHAR(128) NOT NULL, 
    external_user_id VARCHAR(128) NOT NULL, 
    customer_id VARCHAR(64), 
    customer_name VARCHAR(255), 
    identity_verified BOOLEAN NOT NULL, 
    verified_method VARCHAR(32), 
    verified_at TIMESTAMP WITHOUT TIME ZONE, 
    verification_expires_at TIMESTAMP WITHOUT TIME ZONE, 
    verified_phone VARCHAR(32), 
    state VARCHAR(48) NOT NULL, 
    booking_draft_json TEXT NOT NULL, 
    control_mode VARCHAR(16) NOT NULL, 
    handoff_reason VARCHAR(255), 
    assigned_staff_id VARCHAR(64), 
    handoff_at TIMESTAMP WITHOUT TIME ZONE, 
    unread_count INTEGER NOT NULL, 
    last_message_preview VARCHAR(255) NOT NULL, 
    last_message_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE SET NULL, 
    FOREIGN KEY(assigned_staff_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_rcp_conv_salon_updated ON ai_receptionist_conversations (salon_id, updated_at);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_salon_id ON ai_receptionist_conversations (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_channel ON ai_receptionist_conversations (channel);

CREATE INDEX IF NOT EXISTS ix_rcp_conv_salon_channel_ext ON ai_receptionist_conversations (salon_id, channel, external_user_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_assigned_staff_id ON ai_receptionist_conversations (assigned_staff_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_external_user_id ON ai_receptionist_conversations (external_user_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_branch_id ON ai_receptionist_conversations (branch_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_customer_id ON ai_receptionist_conversations (customer_id);

CREATE TABLE IF NOT EXISTS marketing_campaign_offers (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    name VARCHAR(160) NOT NULL, 
    offer_type VARCHAR(32) NOT NULL, 
    discount_value FLOAT NOT NULL, 
    applicable_service_ids_json TEXT NOT NULL, 
    valid_from TIMESTAMP WITHOUT TIME ZONE, 
    valid_until TIMESTAMP WITHOUT TIME ZONE, 
    usage_limit INTEGER, 
    is_active BOOLEAN NOT NULL, 
    approved_by_user_id VARCHAR(64), 
    approved_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(approved_by_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_offers_branch_id ON marketing_campaign_offers (branch_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_offers_salon_id ON marketing_campaign_offers (salon_id);

CREATE INDEX IF NOT EXISTS ix_mkt_offer_salon_active ON marketing_campaign_offers (salon_id, is_active);

CREATE TABLE IF NOT EXISTS whatsapp_notification_preferences (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64) NOT NULL, 
    owner_id VARCHAR(64), 
    channel_type VARCHAR(16), 
    recipient_phone VARCHAR(32), 
    notification_type VARCHAR(64) NOT NULL, 
    is_enabled BOOLEAN, 
    delivery_frequency VARCHAR(32), 
    preferred_delivery_time VARCHAR(16), 
    opted_in BOOLEAN, 
    last_dispatched_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    updated_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_wnp_tenant_ch_type_phone UNIQUE (tenant_id, channel_type, notification_type, recipient_phone), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_whatsapp_notification_preferences_tenant_id ON whatsapp_notification_preferences (tenant_id);

CREATE TABLE IF NOT EXISTS ai_receptionist_action_audits (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    conversation_id VARCHAR(64) NOT NULL, 
    action_type VARCHAR(48) NOT NULL, 
    idempotency_key VARCHAR(160) NOT NULL, 
    actor_type VARCHAR(16) NOT NULL, 
    actor_id VARCHAR(64), 
    target_appointment_id VARCHAR(64), 
    status VARCHAR(24) NOT NULL, 
    details_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(conversation_id) REFERENCES ai_receptionist_conversations (id) ON DELETE CASCADE, 
    UNIQUE (idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_target_appointment_id ON ai_receptionist_action_audits (target_appointment_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_salon_id ON ai_receptionist_action_audits (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_conversation_id ON ai_receptionist_action_audits (conversation_id);

CREATE INDEX IF NOT EXISTS ix_rcp_act_salon_created ON ai_receptionist_action_audits (salon_id, created_at);

CREATE TABLE IF NOT EXISTS ai_receptionist_messages (
    id VARCHAR(64) NOT NULL, 
    conversation_id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    sender_type VARCHAR(16) NOT NULL, 
    sender_id VARCHAR(64), 
    content TEXT NOT NULL, 
    external_message_id VARCHAR(160), 
    metadata_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_rcp_msg_salon_ext UNIQUE (salon_id, external_message_id), 
    FOREIGN KEY(conversation_id) REFERENCES ai_receptionist_conversations (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_external_message_id ON ai_receptionist_messages (external_message_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_salon_id ON ai_receptionist_messages (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_conversation_id ON ai_receptionist_messages (conversation_id);

CREATE INDEX IF NOT EXISTS ix_rcp_msg_conv_created ON ai_receptionist_messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS marketing_campaigns (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    created_by_user_id VARCHAR(64), 
    name VARCHAR(200) NOT NULL, 
    category VARCHAR(48) NOT NULL, 
    objective TEXT NOT NULL, 
    channel VARCHAR(24) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    audience_filter_json TEXT NOT NULL, 
    audience_summary_json TEXT NOT NULL, 
    title VARCHAR(200) NOT NULL, 
    message_body TEXT NOT NULL, 
    cta_text VARCHAR(120) NOT NULL, 
    language VARCHAR(32) NOT NULL, 
    template_id VARCHAR(64), 
    template_params_json TEXT NOT NULL, 
    offer_id VARCHAR(64), 
    version INTEGER NOT NULL, 
    approval_hash VARCHAR(128), 
    approved_by_user_id VARCHAR(64), 
    approved_at TIMESTAMP WITHOUT TIME ZONE, 
    scheduled_at TIMESTAMP WITHOUT TIME ZONE, 
    started_at TIMESTAMP WITHOUT TIME ZONE, 
    completed_at TIMESTAMP WITHOUT TIME ZONE, 
    quiet_hours_start INTEGER NOT NULL, 
    quiet_hours_end INTEGER NOT NULL, 
    daily_cap_per_customer INTEGER NOT NULL, 
    weekly_cap_per_customer INTEGER NOT NULL, 
    monthly_cap_per_customer INTEGER NOT NULL, 
    min_interval_days INTEGER NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(created_by_user_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(template_id) REFERENCES whatsapp_templates (id) ON DELETE SET NULL, 
    FOREIGN KEY(offer_id) REFERENCES marketing_campaign_offers (id) ON DELETE SET NULL, 
    FOREIGN KEY(approved_by_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaigns_salon_id ON marketing_campaigns (salon_id);

CREATE INDEX IF NOT EXISTS ix_mkt_camp_salon_status ON marketing_campaigns (salon_id, status);

CREATE INDEX IF NOT EXISTS ix_marketing_campaigns_branch_id ON marketing_campaigns (branch_id);

CREATE INDEX IF NOT EXISTS ix_mkt_camp_sched_status ON marketing_campaigns (status, scheduled_at);

CREATE TABLE IF NOT EXISTS marketing_campaign_events (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    campaign_id VARCHAR(64), 
    customer_id VARCHAR(64), 
    actor_user_id VARCHAR(64), 
    event_type VARCHAR(64) NOT NULL, 
    details_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(campaign_id) REFERENCES marketing_campaigns (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE SET NULL, 
    FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_campaign_id ON marketing_campaign_events (campaign_id);

CREATE INDEX IF NOT EXISTS ix_mkt_evt_salon_created ON marketing_campaign_events (salon_id, created_at);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_salon_id ON marketing_campaign_events (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_customer_id ON marketing_campaign_events (customer_id);

CREATE TABLE IF NOT EXISTS marketing_campaign_recipients (
    id VARCHAR(64) NOT NULL, 
    campaign_id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    customer_id VARCHAR(64) NOT NULL, 
    idempotency_key VARCHAR(180) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    suppression_reason VARCHAR(128), 
    whatsapp_log_id VARCHAR(64), 
    meta_message_id VARCHAR(128), 
    failure_reason TEXT, 
    sent_at TIMESTAMP WITHOUT TIME ZONE, 
    delivered_at TIMESTAMP WITHOUT TIME ZONE, 
    read_at TIMESTAMP WITHOUT TIME ZONE, 
    conversion_invoice_id VARCHAR(64), 
    attributed_revenue FLOAT, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_mkt_rcp_camp_cust UNIQUE (campaign_id, customer_id), 
    FOREIGN KEY(campaign_id) REFERENCES marketing_campaigns (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE, 
    UNIQUE (idempotency_key), 
    FOREIGN KEY(whatsapp_log_id) REFERENCES whatsapp_message_logs (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_customer_id ON marketing_campaign_recipients (customer_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_salon_id ON marketing_campaign_recipients (salon_id);

CREATE INDEX IF NOT EXISTS ix_mkt_rcp_meta_msg ON marketing_campaign_recipients (meta_message_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_campaign_id ON marketing_campaign_recipients (campaign_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_branch_id ON marketing_campaign_recipients (branch_id);

CREATE INDEX IF NOT EXISTS ix_mkt_rcp_salon_cust_sent ON marketing_campaign_recipients (salon_id, customer_id, sent_at);

INSERT INTO alembic_version (version_num) VALUES ('0001_baseline_schema') RETURNING alembic_version.version_num;

-- Running upgrade 0001_baseline_schema -> 0002_s1_01_to_s1_04_integrity

ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT true NOT NULL;

ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER DEFAULT 1 NOT NULL;

ALTER TABLE users ADD COLUMN IF NOT EXISTS sessions_revoked_at TIMESTAMP WITHOUT TIME ZONE;

ALTER TABLE invitations ADD COLUMN IF NOT EXISTS is_revoked BOOLEAN DEFAULT false NOT NULL;

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128);

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS points_earned INTEGER;

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS points_reversed INTEGER DEFAULT 0;

CREATE INDEX IF NOT EXISTS ix_invoices_idempotency_key ON invoices (idempotency_key);

DO $$ BEGIN ALTER TABLE invoices ADD CONSTRAINT uq_invoices_salon_idempotency UNIQUE (salon_id, idempotency_key); EXCEPTION WHEN duplicate_object OR duplicate_table THEN NULL; END $$;

DO $$ BEGIN ALTER TABLE payments ADD CONSTRAINT uq_payments_salon_ref UNIQUE (salon_id, provider_ref_id); EXCEPTION WHEN duplicate_object OR duplicate_table THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS wallet_transactions (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    customer_id VARCHAR(64) NOT NULL, 
    invoice_id VARCHAR(64), 
    txn_type VARCHAR(32) NOT NULL, 
    amount FLOAT NOT NULL, 
    balance_before FLOAT DEFAULT '0.0' NOT NULL, 
    balance_after FLOAT DEFAULT '0.0' NOT NULL, 
    idempotency_key VARCHAR(128), 
    performed_by_user_id VARCHAR(64), 
    performed_by_name VARCHAR(128) DEFAULT 'System', 
    notes TEXT DEFAULT '', 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_wallet_txn_salon_idempotency UNIQUE (salon_id, idempotency_key), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_wallet_transactions_salon_id ON wallet_transactions (salon_id);

CREATE INDEX IF NOT EXISTS ix_wallet_transactions_customer_id ON wallet_transactions (customer_id);

CREATE INDEX IF NOT EXISTS ix_wallet_transactions_invoice_id ON wallet_transactions (invoice_id);

CREATE INDEX IF NOT EXISTS ix_wallet_transactions_idempotency_key ON wallet_transactions (idempotency_key);

CREATE TABLE IF NOT EXISTS refunds (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    invoice_id VARCHAR(64) NOT NULL, 
    amount FLOAT NOT NULL, 
    reason TEXT DEFAULT '', 
    restock_inventory BOOLEAN DEFAULT true, 
    restocked_items_json TEXT DEFAULT '[]', 
    tender_breakdown_json TEXT DEFAULT '{}', 
    idempotency_key VARCHAR(128), 
    performed_by_user_id VARCHAR(64), 
    performed_by_name VARCHAR(128) DEFAULT 'Salon Manager', 
    created_at TIMESTAMP WITHOUT TIME ZONE, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_refunds_salon_idempotency UNIQUE (salon_id, idempotency_key), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(invoice_id) REFERENCES invoices (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_refunds_salon_id ON refunds (salon_id);

CREATE INDEX IF NOT EXISTS ix_refunds_invoice_id ON refunds (invoice_id);

CREATE INDEX IF NOT EXISTS ix_refunds_idempotency_key ON refunds (idempotency_key);

UPDATE alembic_version SET version_num='0002_s1_01_to_s1_04_integrity' WHERE alembic_version.version_num = '0001_baseline_schema';

-- Running upgrade 0002_s1_01_to_s1_04_integrity -> 0003_s2_01_ai_foundation

CREATE TABLE IF NOT EXISTS ai_usage_records (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64) NOT NULL, 
    user_id VARCHAR(64), 
    branch_id VARCHAR(64), 
    feature VARCHAR(64) NOT NULL, 
    prompt_id VARCHAR(64) DEFAULT '' NOT NULL, 
    prompt_version VARCHAR(32) DEFAULT '' NOT NULL, 
    provider VARCHAR(32) DEFAULT '' NOT NULL, 
    model VARCHAR(128) DEFAULT '' NOT NULL, 
    input_tokens INTEGER DEFAULT '0' NOT NULL, 
    output_tokens INTEGER DEFAULT '0' NOT NULL, 
    estimated_cost FLOAT, 
    pricing_known BOOLEAN DEFAULT false NOT NULL, 
    duration_ms INTEGER DEFAULT '0' NOT NULL, 
    success BOOLEAN DEFAULT false NOT NULL, 
    failure_category VARCHAR(64), 
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_ai_usage_records_tenant_id ON ai_usage_records (tenant_id);

CREATE INDEX IF NOT EXISTS ix_ai_usage_records_user_id ON ai_usage_records (user_id);

CREATE INDEX IF NOT EXISTS ix_ai_usage_records_branch_id ON ai_usage_records (branch_id);

CREATE INDEX IF NOT EXISTS ix_ai_usage_records_feature ON ai_usage_records (feature);

CREATE INDEX IF NOT EXISTS ix_ai_usage_records_created_at ON ai_usage_records (created_at);

CREATE INDEX IF NOT EXISTS ix_ai_usage_tenant_created ON ai_usage_records (tenant_id, created_at);

CREATE INDEX IF NOT EXISTS ix_ai_usage_tenant_user_created ON ai_usage_records (tenant_id, user_id, created_at);

CREATE TABLE IF NOT EXISTS ai_audit_logs (
    id VARCHAR(64) NOT NULL, 
    tenant_id VARCHAR(64), 
    user_id VARCHAR(64), 
    feature VARCHAR(64), 
    event_type VARCHAR(64) NOT NULL, 
    provider VARCHAR(32), 
    model VARCHAR(128), 
    outcome VARCHAR(32) NOT NULL, 
    detail_code VARCHAR(64), 
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(tenant_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_ai_audit_logs_tenant_id ON ai_audit_logs (tenant_id);

CREATE INDEX IF NOT EXISTS ix_ai_audit_logs_user_id ON ai_audit_logs (user_id);

CREATE INDEX IF NOT EXISTS ix_ai_audit_logs_event_type ON ai_audit_logs (event_type);

CREATE INDEX IF NOT EXISTS ix_ai_audit_logs_created_at ON ai_audit_logs (created_at);

CREATE INDEX IF NOT EXISTS ix_ai_audit_tenant_created ON ai_audit_logs (tenant_id, created_at);

UPDATE alembic_version SET version_num='0003_s2_01_ai_foundation' WHERE alembic_version.version_num = '0002_s1_01_to_s1_04_integrity';

-- Running upgrade 0003_s2_01_ai_foundation -> 0004_s2_07_ai_receptionist

CREATE TABLE IF NOT EXISTS ai_receptionist_settings (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    enabled BOOLEAN DEFAULT true NOT NULL, 
    webchat_enabled BOOLEAN DEFAULT true NOT NULL, 
    whatsapp_enabled BOOLEAN DEFAULT true NOT NULL, 
    handoff_enabled BOOLEAN DEFAULT true NOT NULL, 
    auto_create_customer BOOLEAN DEFAULT true NOT NULL, 
    welcome_message TEXT NOT NULL, 
    booking_policies TEXT NOT NULL, 
    faq_json TEXT NOT NULL, 
    handoff_notification_channel VARCHAR(32) NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    UNIQUE (salon_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_ai_receptionist_settings_salon_id ON ai_receptionist_settings (salon_id);

CREATE TABLE IF NOT EXISTS ai_receptionist_conversations (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    channel VARCHAR(24) NOT NULL, 
    channel_account_id VARCHAR(128) NOT NULL, 
    external_user_id VARCHAR(128) NOT NULL, 
    customer_id VARCHAR(64), 
    customer_name VARCHAR(255), 
    identity_verified BOOLEAN DEFAULT false NOT NULL, 
    verified_method VARCHAR(32), 
    verified_at TIMESTAMP WITHOUT TIME ZONE, 
    verification_expires_at TIMESTAMP WITHOUT TIME ZONE, 
    verified_phone VARCHAR(32), 
    state VARCHAR(48) NOT NULL, 
    booking_draft_json TEXT NOT NULL, 
    control_mode VARCHAR(16) NOT NULL, 
    handoff_reason VARCHAR(255), 
    assigned_staff_id VARCHAR(64), 
    handoff_at TIMESTAMP WITHOUT TIME ZONE, 
    unread_count INTEGER DEFAULT 0 NOT NULL, 
    last_message_preview VARCHAR(255) NOT NULL, 
    last_message_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(assigned_staff_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE SET NULL, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_salon_id ON ai_receptionist_conversations (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_branch_id ON ai_receptionist_conversations (branch_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_channel ON ai_receptionist_conversations (channel);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_external_user_id ON ai_receptionist_conversations (external_user_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_customer_id ON ai_receptionist_conversations (customer_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_conversations_assigned_staff_id ON ai_receptionist_conversations (assigned_staff_id);

CREATE INDEX IF NOT EXISTS ix_rcp_conv_salon_updated ON ai_receptionist_conversations (salon_id, updated_at);

CREATE INDEX IF NOT EXISTS ix_rcp_conv_salon_channel_ext ON ai_receptionist_conversations (salon_id, channel, external_user_id);

CREATE TABLE IF NOT EXISTS ai_receptionist_messages (
    id VARCHAR(64) NOT NULL, 
    conversation_id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    sender_type VARCHAR(16) NOT NULL, 
    sender_id VARCHAR(64), 
    content TEXT NOT NULL, 
    external_message_id VARCHAR(160), 
    metadata_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(conversation_id) REFERENCES ai_receptionist_conversations (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    CONSTRAINT uq_rcp_msg_salon_ext UNIQUE (salon_id, external_message_id)
);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_conversation_id ON ai_receptionist_messages (conversation_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_salon_id ON ai_receptionist_messages (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_messages_external_message_id ON ai_receptionist_messages (external_message_id);

CREATE INDEX IF NOT EXISTS ix_rcp_msg_conv_created ON ai_receptionist_messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS ai_receptionist_action_audits (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    conversation_id VARCHAR(64) NOT NULL, 
    action_type VARCHAR(48) NOT NULL, 
    idempotency_key VARCHAR(160) NOT NULL, 
    actor_type VARCHAR(16) NOT NULL, 
    actor_id VARCHAR(64), 
    target_appointment_id VARCHAR(64), 
    status VARCHAR(24) NOT NULL, 
    details_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(conversation_id) REFERENCES ai_receptionist_conversations (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    UNIQUE (idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_salon_id ON ai_receptionist_action_audits (salon_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_conversation_id ON ai_receptionist_action_audits (conversation_id);

CREATE INDEX IF NOT EXISTS ix_ai_receptionist_action_audits_target_appointment_id ON ai_receptionist_action_audits (target_appointment_id);

CREATE INDEX IF NOT EXISTS ix_rcp_act_salon_created ON ai_receptionist_action_audits (salon_id, created_at);

UPDATE alembic_version SET version_num='0004_s2_07_ai_receptionist' WHERE alembic_version.version_num = '0003_s2_01_ai_foundation';

-- Running upgrade 0004_s2_07_ai_receptionist -> 0005_s2_08_ai_marketing

CREATE TABLE IF NOT EXISTS marketing_campaign_offers (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    name VARCHAR(160) NOT NULL, 
    offer_type VARCHAR(32) NOT NULL, 
    discount_value FLOAT NOT NULL, 
    applicable_service_ids_json TEXT NOT NULL, 
    valid_from TIMESTAMP WITHOUT TIME ZONE, 
    valid_until TIMESTAMP WITHOUT TIME ZONE, 
    usage_limit INTEGER, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    approved_by_user_id VARCHAR(64), 
    approved_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(approved_by_user_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_offers_salon_id ON marketing_campaign_offers (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_offers_branch_id ON marketing_campaign_offers (branch_id);

CREATE INDEX IF NOT EXISTS ix_mkt_offer_salon_active ON marketing_campaign_offers (salon_id, is_active);

CREATE TABLE IF NOT EXISTS marketing_consent_records (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    customer_id VARCHAR(64) NOT NULL, 
    channel VARCHAR(24) NOT NULL, 
    consent_category VARCHAR(48) NOT NULL, 
    consent_status VARCHAR(24) NOT NULL, 
    consent_source VARCHAR(64) NOT NULL, 
    consent_scope VARCHAR(128) NOT NULL, 
    evidence_ref VARCHAR(255), 
    consented_at TIMESTAMP WITHOUT TIME ZONE, 
    withdrawn_at TIMESTAMP WITHOUT TIME ZONE, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    CONSTRAINT uq_mkt_consent_cust_ch_cat UNIQUE (salon_id, customer_id, channel, consent_category)
);

CREATE INDEX IF NOT EXISTS ix_marketing_consent_records_salon_id ON marketing_consent_records (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_consent_records_customer_id ON marketing_consent_records (customer_id);

CREATE INDEX IF NOT EXISTS ix_mkt_consent_salon_status ON marketing_consent_records (salon_id, consent_status);

CREATE TABLE IF NOT EXISTS marketing_campaigns (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    created_by_user_id VARCHAR(64), 
    name VARCHAR(200) NOT NULL, 
    category VARCHAR(48) NOT NULL, 
    objective TEXT NOT NULL, 
    channel VARCHAR(24) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    audience_filter_json TEXT NOT NULL, 
    audience_summary_json TEXT NOT NULL, 
    title VARCHAR(200) NOT NULL, 
    message_body TEXT NOT NULL, 
    cta_text VARCHAR(120) NOT NULL, 
    language VARCHAR(32) NOT NULL, 
    template_id VARCHAR(64), 
    template_params_json TEXT NOT NULL, 
    offer_id VARCHAR(64), 
    version INTEGER DEFAULT 1 NOT NULL, 
    approval_hash VARCHAR(128), 
    approved_by_user_id VARCHAR(64), 
    approved_at TIMESTAMP WITHOUT TIME ZONE, 
    scheduled_at TIMESTAMP WITHOUT TIME ZONE, 
    started_at TIMESTAMP WITHOUT TIME ZONE, 
    completed_at TIMESTAMP WITHOUT TIME ZONE, 
    quiet_hours_start INTEGER DEFAULT 21 NOT NULL, 
    quiet_hours_end INTEGER DEFAULT 9 NOT NULL, 
    daily_cap_per_customer INTEGER DEFAULT 1 NOT NULL, 
    weekly_cap_per_customer INTEGER DEFAULT 2 NOT NULL, 
    monthly_cap_per_customer INTEGER DEFAULT 4 NOT NULL, 
    min_interval_days INTEGER DEFAULT 3 NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(approved_by_user_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(created_by_user_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(offer_id) REFERENCES marketing_campaign_offers (id) ON DELETE SET NULL, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(template_id) REFERENCES whatsapp_templates (id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaigns_salon_id ON marketing_campaigns (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaigns_branch_id ON marketing_campaigns (branch_id);

CREATE INDEX IF NOT EXISTS ix_mkt_camp_salon_status ON marketing_campaigns (salon_id, status);

CREATE INDEX IF NOT EXISTS ix_mkt_camp_sched_status ON marketing_campaigns (status, scheduled_at);

CREATE TABLE IF NOT EXISTS marketing_campaign_recipients (
    id VARCHAR(64) NOT NULL, 
    campaign_id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    branch_id VARCHAR(64), 
    customer_id VARCHAR(64) NOT NULL, 
    idempotency_key VARCHAR(180) NOT NULL, 
    status VARCHAR(32) NOT NULL, 
    suppression_reason VARCHAR(128), 
    whatsapp_log_id VARCHAR(64), 
    meta_message_id VARCHAR(128), 
    failure_reason TEXT, 
    sent_at TIMESTAMP WITHOUT TIME ZONE, 
    delivered_at TIMESTAMP WITHOUT TIME ZONE, 
    read_at TIMESTAMP WITHOUT TIME ZONE, 
    conversion_invoice_id VARCHAR(64), 
    attributed_revenue FLOAT, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(campaign_id) REFERENCES marketing_campaigns (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE CASCADE, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE, 
    FOREIGN KEY(whatsapp_log_id) REFERENCES whatsapp_message_logs (id) ON DELETE SET NULL, 
    CONSTRAINT uq_mkt_rcp_camp_cust UNIQUE (campaign_id, customer_id), 
    UNIQUE (idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_campaign_id ON marketing_campaign_recipients (campaign_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_salon_id ON marketing_campaign_recipients (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_branch_id ON marketing_campaign_recipients (branch_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_recipients_customer_id ON marketing_campaign_recipients (customer_id);

CREATE INDEX IF NOT EXISTS ix_mkt_rcp_salon_cust_sent ON marketing_campaign_recipients (salon_id, customer_id, sent_at);

CREATE INDEX IF NOT EXISTS ix_mkt_rcp_meta_msg ON marketing_campaign_recipients (meta_message_id);

CREATE TABLE IF NOT EXISTS marketing_campaign_events (
    id VARCHAR(64) NOT NULL, 
    salon_id VARCHAR(64) NOT NULL, 
    campaign_id VARCHAR(64), 
    customer_id VARCHAR(64), 
    actor_user_id VARCHAR(64), 
    event_type VARCHAR(64) NOT NULL, 
    details_json TEXT NOT NULL, 
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
    PRIMARY KEY (id), 
    FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE SET NULL, 
    FOREIGN KEY(campaign_id) REFERENCES marketing_campaigns (id) ON DELETE CASCADE, 
    FOREIGN KEY(customer_id) REFERENCES customers (id) ON DELETE SET NULL, 
    FOREIGN KEY(salon_id) REFERENCES salons (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_salon_id ON marketing_campaign_events (salon_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_campaign_id ON marketing_campaign_events (campaign_id);

CREATE INDEX IF NOT EXISTS ix_marketing_campaign_events_customer_id ON marketing_campaign_events (customer_id);

CREATE INDEX IF NOT EXISTS ix_mkt_evt_salon_created ON marketing_campaign_events (salon_id, created_at);

UPDATE alembic_version SET version_num='0005_s2_08_ai_marketing' WHERE alembic_version.version_num = '0004_s2_07_ai_receptionist';

-- Running upgrade 0005_s2_08_ai_marketing -> 0006_prr02b_trial_backfill

UPDATE salons
                SET trial_ends_at = trial_started_at + INTERVAL '7 days'
                WHERE LOWER(COALESCE(subscription_status, '')) = 'trial'
                  AND trial_ends_at IS NULL
                  AND trial_started_at IS NOT NULL;

UPDATE salons
            SET subscription_status = 'expired'
            WHERE LOWER(COALESCE(subscription_status, '')) = 'trial'
              AND trial_ends_at IS NULL
              AND trial_started_at IS NULL;

UPDATE alembic_version SET version_num='0006_prr02b_trial_backfill' WHERE alembic_version.version_num = '0005_s2_08_ai_marketing';

COMMIT;

