"""PRR-02 / PRR-02A Core SaaS Regression Gate (Active Trial, Expired Trial & Recovery, AI/Meta Disabled)."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.core.models import SalonModel


@pytest.fixture(autouse=True)
def _enable_subscription_gating(monkeypatch):
    monkeypatch.setenv("ENFORCE_SUBSCRIPTION_GATING", "true")


def test_core_saas_state_a_active_trial_operations_without_ai_or_meta(client, seed_test_data, monkeypatch):
    """State A — Active trial: permitted core SaaS flows work, paid-only features return 403, AI/Meta stay disabled."""
    monkeypatch.setenv("AI_ENABLED", "false")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("META_WEBHOOK_VERIFY_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN", raising=False)

    mgr = seed_test_data["mgr_a"]

    # 1. Auth login + /auth/me
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": mgr.email, "password": "password123"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    me_res = client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    assert me_res.json()["user"]["id"] == mgr.id

    # 2. Subscription / 7-day trial status
    sub_res = client.get("/api/v1/subscription/status", headers=headers)
    assert sub_res.status_code == 200
    sub_json = sub_res.json()
    assert sub_json["status"] == "trial"
    assert sub_json["isTrialActive"] is True
    assert sub_json["features"]["receptionist_pos"] is True
    assert sub_json["features"]["branch_management"] is False

    # 3. Trial-restricted paid features are rejected with 403
    assert client.post("/api/v1/branches", headers=headers, json={"name": "Blocked Branch"}).status_code == 403
    assert client.put("/api/v1/salon", headers=headers, json={"gstin": "27XXXXX0000X1Z1"}).status_code == 403
    assert client.post("/api/v1/whatsapp/embedded-signup", headers=headers, json={"code": "x"}).status_code == 403

    # Existing primary branch is readable
    branches_list = client.get("/api/v1/branches", headers=headers)
    assert branches_list.status_code == 200
    assert len(branches_list.json()) >= 1
    branch_id = branches_list.json()[0]["id"]

    # 4. Staff create & list
    staff_res = client.post(
        "/api/v1/staff",
        headers=headers,
        json={"name": "PRR02 Stylist", "role": "Senior Stylist", "branchId": branch_id},
    )
    assert staff_res.status_code == 200
    staff_id = staff_res.json()["id"]

    # 5. Service create & list
    srv_res = client.post(
        "/api/v1/services",
        headers=headers,
        json={"name": "PRR02 Signature Cut", "category": "Hair", "price": 1200.0, "durationMinutes": 45},
    )
    assert srv_res.status_code == 200
    srv_id = srv_res.json()["id"]

    # 6. Customer create & list
    cust_res = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"name": "PRR02 Guest", "phone": "9988776655", "email": "prr02guest@example.com"},
    )
    assert cust_res.status_code == 200
    cust_id = cust_res.json()["id"]

    # 7. Inventory create & list
    inv_res = client.post(
        "/api/v1/inventory",
        headers=headers,
        json={"name": "PRR02 Keratin Serum", "category": "Retail", "sellingPrice": 800.0, "costPrice": 400.0, "currentStock": 10},
    )
    assert inv_res.status_code == 200
    prod_id = inv_res.json()["id"]

    # 8. Appointment create & status update
    appt_date = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
    appt_res = client.post(
        "/api/v1/appointments",
        headers=headers,
        json={
            "customerId": cust_id,
            "customerName": "PRR02 Guest",
            "serviceId": srv_id,
            "serviceName": "PRR02 Signature Cut",
            "staffId": staff_id,
            "staffName": "PRR02 Stylist",
            "branchId": branch_id,
            "date": appt_date,
            "startTime": "11:00",
            "durationMinutes": 45,
        },
    )
    assert appt_res.status_code == 200
    appt_id = appt_res.json()["id"]
    status_res = client.put(
        f"/api/v1/appointments/{appt_id}/status",
        headers=headers,
        json={"status": "confirmed"},
    )
    assert status_res.status_code == 200

    # 9. Payment settings + UPI QR + POS Cash checkout + Refund restock
    pay_res = client.put(
        "/api/v1/payments/settings",
        headers=headers,
        json={"upiId": "prr02salon@hdfcbank", "upiPayeeName": "PRR02 Salon", "upiEnabled": True, "cashEnabled": True},
    )
    assert pay_res.status_code == 200

    qr_res = client.post(
        "/api/v1/payments/generate-upi-qr",
        headers=headers,
        json={"amount": 1200.0},
    )
    assert qr_res.status_code == 200
    assert "upi://pay" in qr_res.json()["upiIntent"]

    checkout_res = client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customerId": cust_id,
            "customerName": "PRR02 Guest",
            "items": [
                {"id": srv_id, "name": "PRR02 Signature Cut", "type": "service", "price": 1200.0, "quantity": 1},
                {"id": prod_id, "name": "PRR02 Keratin Serum", "type": "product", "price": 800.0, "quantity": 2},
            ],
            "paymentMethod": "CASH",
            "amountReceived": 3000.0,
        },
    )
    assert checkout_res.status_code == 200
    inv_data = checkout_res.json()
    assert inv_data["status"] == "paid"
    assert inv_data["grandTotal"] == 2800.0
    assert inv_data["changeGiven"] == 200.0

    # Inventory deducted 10 -> 8
    inv_after = client.get("/api/v1/inventory", headers=headers).json()
    assert next(i for i in inv_after if i["id"] == prod_id)["currentStock"] == 8

    # Refund restores stock 8 -> 10
    refund_res = client.post(
        f"/api/v1/invoices/{inv_data['id']}/refund",
        headers=headers,
        json={"reason": "PRR02 gate verification"},
    )
    assert refund_res.status_code == 200
    inv_restocked = client.get("/api/v1/inventory", headers=headers).json()
    assert next(i for i in inv_restocked if i["id"] == prod_id)["currentStock"] == 10


def test_core_saas_state_b_expired_trial_locks_and_recovery(client, db_session, seed_test_data):
    """State B — Expired trial: auth/status/payment stay open, operational routes return 402, verified payment restores access."""
    salon_a = seed_test_data["salon_a"]
    mgr_a = seed_test_data["mgr_a"]
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_rec = {"Authorization": f"Bearer {seed_test_data['token_rec_a']}"}

    salon_db = db_session.query(SalonModel).filter(SalonModel.id == salon_a.id).first()
    salon_db.subscription_status = "trial"
    salon_db.trial_ends_at = datetime.utcnow() - timedelta(hours=2)
    db_session.commit()

    # Auth & subscription status remain accessible
    assert client.post("/api/v1/auth/login", json={"email": mgr_a.email, "password": "password123"}).status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers_mgr).status_code == 200
    sub_res = client.get("/api/v1/subscription/status", headers=headers_mgr)
    assert sub_res.status_code == 200
    assert sub_res.json()["status"] == "expired"
    assert sub_res.json()["isTrialActive"] is False
    assert all(v is False for v in sub_res.json()["features"].values())

    # Operational routes return HTTP 402
    assert client.post("/api/v1/customers", headers=headers_rec, json={"name": "Blocked", "phone": "+919000011111"}).status_code == 402
    assert client.post("/api/v1/invoices", headers=headers_rec, json={"customerName": "Blocked", "items": []}).status_code == 402
    assert client.post("/api/v1/branches", headers=headers_mgr, json={"name": "Blocked Branch"}).status_code == 402

    # Verified payment recovery remains accessible and restores operational + paid access
    with patch("app.api.v1.router.razorpay_service.verify_payment_signature", return_value=True):
        verify_res = client.post(
            "/api/v1/subscription/verify-payment",
            headers=headers_mgr,
            json={
                "razorpay_order_id": "order_prr02a",
                "razorpay_payment_id": "pay_prr02a",
                "razorpay_signature": "sig_prr02a",
                "plan": "pro",
            },
        )
    assert verify_res.status_code == 200

    assert client.post("/api/v1/customers", headers=headers_rec, json={"name": "Recovered", "phone": "+919000011111"}).status_code == 200
    assert client.post("/api/v1/branches", headers=headers_mgr, json={"name": "Recovered Branch"}).status_code == 200


def test_core_saas_tenant_isolation_and_fail_closed_unconfigured_integrations(client, seed_test_data, monkeypatch):
    """Verify tenant isolation and fail-closed AI/Meta behavior when credentials are absent."""
    monkeypatch.setenv("AI_ENABLED", "false")
    monkeypatch.delenv("META_WEBHOOK_VERIFY_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN", raising=False)

    headers_a = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    headers_b = {"Authorization": f"Bearer {seed_test_data['token_mgr_b']}"}

    # Tenant A creates a customer
    cust_a = client.post(
        "/api/v1/customers",
        headers=headers_a,
        json={"name": "Tenant A Private Guest", "phone": "9111122222"},
    )
    assert cust_a.status_code == 200
    cust_a_id = cust_a.json()["id"]

    # Tenant B cannot see or fetch Tenant A customer
    cust_b_list = client.get("/api/v1/customers", headers=headers_b)
    assert cust_b_list.status_code == 200
    assert all(c["id"] != cust_a_id for c in cust_b_list.json())
    assert client.get(f"/api/v1/customers/{cust_a_id}", headers=headers_b).status_code == 404

    # AI Assistant reports aiEnabled=False cleanly
    ai_caps = client.get("/api/v1/ai/assistant/capabilities", headers=headers_a)
    assert ai_caps.status_code == 200
    assert ai_caps.json()["aiEnabled"] is False

    # Unconfigured Meta webhooks fail closed
    verify_res = client.get(
        "/api/v1/ai-receptionist/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "anything", "hub.challenge": "123"},
    )
    assert verify_res.status_code == 503

    webhook_post = client.post("/api/v1/ai-receptionist/webhooks/whatsapp", json={"object": "whatsapp_business_account"})
    assert webhook_post.status_code == 403
