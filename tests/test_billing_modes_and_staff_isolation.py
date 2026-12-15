"""Regression & Security Tests for Billing Modes (Receptionist vs Staff Self-Billing) and SALON_STAFF Branch/CRM Isolation."""

from datetime import datetime
import pytest

from app.core.models import (
    AppointmentModel,
    BranchModel,
    CustomerModel,
    FeedbackModel,
    FollowUpModel,
    InvoiceModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password, reset_rate_limits


@pytest.fixture(autouse=True)
def _reset_limits():
    reset_rate_limits()
    yield
    reset_rate_limits()


@pytest.fixture
def mock_email(monkeypatch):
    import app.api.v1.router as router_mod

    captured = {"otps": [], "invites": []}

    def fake_invite(**kwargs):
        captured["invites"].append(kwargs)
        return {"sent": True, "id": "mock_inv", "error": None}

    def fake_otp(to_email, user_name, otp_code):
        captured["otps"].append({"email": to_email, "otp": otp_code})
        return {"sent": True, "id": "mock_otp", "error": None}

    monkeypatch.setattr(router_mod, "send_staff_invitation_email", fake_invite)
    monkeypatch.setattr(router_mod, "send_otp_email", fake_otp)
    return captured


@pytest.fixture
def billing_mode_env(db_session, seed_test_data):
    salon_a = seed_test_data["salon_a"]
    mgr_headers = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    branch_1 = BranchModel(
        id="brn_bm_1",
        salon_id=salon_a.id,
        name="Indiranagar Studio",
        city="Bengaluru",
    )
    branch_2 = BranchModel(
        id="brn_bm_2",
        salon_id=salon_a.id,
        name="Koramangala Studio",
        city="Bengaluru",
        billing_mode="receptionist",
    )
    db_session.add_all([branch_1, branch_2])
    db_session.flush()

    rec_b1 = UserModel(
        id="usr_rec_bm_1",
        salon_id=salon_a.id,
        branch_id=branch_1.id,
        name="Riya FrontDesk",
        email="riya.bm1@lumiere.com",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
    )
    other_staff_b1 = StaffModel(
        id="stf_bm_other",
        salon_id=salon_a.id,
        branch_id=branch_1.id,
        name="Kabir Colorist",
        email="kabir.bm1@lumiere.com",
        phone="+919876500002",
        role="Senior Colorist",
        commission_rate=15.0,
    )
    staff_b2 = StaffModel(
        id="stf_bm_b2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        name="Zoya Koramangala",
        email="zoya.bm2@lumiere.com",
        phone="+919876500003",
        role="Stylist",
        commission_rate=15.0,
    )
    srv_cut = ServiceModel(
        id="srv_bm_cut",
        salon_id=salon_a.id,
        name="Signature Haircut",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
        is_active=True,
    )
    cust_other_b1 = CustomerModel(
        id="cst_bm_other_b1",
        salon_id=salon_a.id,
        branch_id=branch_1.id,
        assigned_staff_id=other_staff_b1.id,
        preferred_staff=other_staff_b1.name,
        name="Kabir Client",
        phone="+919811100022",
    )
    cust_b2 = CustomerModel(
        id="cst_bm_b2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        name="Koramangala Client",
        phone="+919811100033",
    )
    db_session.add_all([rec_b1, other_staff_b1, staff_b2, srv_cut, cust_other_b1, cust_b2])
    db_session.flush()

    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    apt_other_b1 = AppointmentModel(
        id="apt_bm_other_b1",
        salon_id=salon_a.id,
        branch_id=branch_1.id,
        customer_id=cust_other_b1.id,
        customer_name=cust_other_b1.name,
        customer_phone=cust_other_b1.phone,
        service_id=srv_cut.id,
        service_name=srv_cut.name,
        price=srv_cut.price,
        staff_id=other_staff_b1.id,
        staff_name=other_staff_b1.name,
        date=today_str,
        time="12:00",
        status="Confirmed",
    )
    inv_other_b1 = InvoiceModel(
        id="inv_bm_other_b1",
        salon_id=salon_a.id,
        branch_id=branch_1.id,
        invoice_number="RVX-BM-0001",
        customer_id=cust_other_b1.id,
        customer_name=cust_other_b1.name,
        customer_phone=cust_other_b1.phone,
        staff_id=other_staff_b1.id,
        staff_name=other_staff_b1.name,
        subtotal=1000.0,
        grand_total=1000.0,
        payment_method="CASH",
        status="paid",
    )
    inv_b2 = InvoiceModel(
        id="inv_bm_b2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        invoice_number="RVX-BM-0002",
        customer_id=cust_b2.id,
        customer_name=cust_b2.name,
        customer_phone=cust_b2.phone,
        staff_id=staff_b2.id,
        staff_name=staff_b2.name,
        subtotal=1000.0,
        grand_total=1000.0,
        payment_method="UPI",
        status="paid",
    )
    flw_other = FollowUpModel(
        id="flw_bm_other",
        salon_id=salon_a.id,
        customer_id=cust_other_b1.id,
        customer_name=cust_other_b1.name,
        customer_phone=cust_other_b1.phone,
        service_name=srv_cut.name,
        status="pending",
        due_date=today_str,
    )
    fb_other = FeedbackModel(
        id="fb_bm_other",
        salon_id=salon_a.id,
        customer_name=cust_other_b1.name,
        customer_phone=cust_other_b1.phone,
        staff_name=other_staff_b1.name,
        service_name=srv_cut.name,
        rating=5,
        date=today_str,
    )
    db_session.add_all([apt_other_b1, inv_other_b1, inv_b2, flw_other, fb_other])
    db_session.commit()

    rec_token = create_access_token({
        "sub": rec_b1.id,
        "email": rec_b1.email,
        "role": "SALON_RECEPTIONIST",
        "salon_id": salon_a.id,
        "tv": 1,
    })

    return {
        "salon_a": salon_a,
        "mgr_headers": mgr_headers,
        "rec_headers": {"Authorization": f"Bearer {rec_token}"},
        "branch_1": branch_1,
        "branch_2": branch_2,
        "other_staff_b1": other_staff_b1,
        "srv_cut": srv_cut,
        "cust_other_b1": cust_other_b1,
        "cust_b2": cust_b2,
        "apt_other_b1": apt_other_b1,
        "inv_other_b1": inv_other_b1,
        "inv_b2": inv_b2,
        "flw_other": flw_other,
        "fb_other": fb_other,
    }


def _enroll_salon_staff(client, mock_email, mgr_headers, branch_id, phone="+919876500001", email="ananya.stylist@lumiere.com", name="Ananya Stylist"):
    inv_res = client.post(
        "/api/v1/invitations",
        headers=mgr_headers,
        json={"phone": phone, "branchId": branch_id, "role": "SALON_STAFF"},
    )
    assert inv_res.status_code == 200, inv_res.text
    inv_data = inv_res.json()
    assert inv_data["invitation"]["role"] == "SALON_STAFF"
    raw_token = inv_data["invitation"]["token"]

    preview = client.get(f"/api/v1/invitations/{raw_token}")
    assert preview.status_code == 200
    assert preview.json()["role"] == "SALON_STAFF"

    otp_res = client.post(
        "/api/v1/invitations/request-otp",
        json={"token": raw_token, "name": name, "email": email},
    )
    assert otp_res.status_code == 200, otp_res.text
    otp_code = mock_email["otps"][-1]["otp"]

    acc_res = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": raw_token,
            "name": name,
            "email": email,
            "phone": phone,
            "password": "StaffPassword123!",
            "otp": otp_code,
        },
    )
    assert acc_res.status_code == 200, acc_res.text
    body = acc_res.json()
    assert body["user"]["role"] == "SALON_STAFF"
    assert body["user"]["branchId"] == branch_id
    assert body["user"]["staffId"]
    return body["token"], body["user"], email, "StaffPassword123!"


def test_staff_invite_branch_lock_and_login_preserves_role(client, db_session, mock_email, billing_mode_env):
    env = billing_mode_env
    branch_1 = env["branch_1"]
    branch_2 = env["branch_2"]

    token, accepted_user, email, password = _enroll_salon_staff(
        client, mock_email, env["mgr_headers"], branch_1.id
    )
    staff_headers = {"Authorization": f"Bearer {token}"}

    # Verify DB user and linked StaffModel were created with Stylist role in branch_1
    staff_row = db_session.query(StaffModel).filter(StaffModel.id == accepted_user["staffId"]).first()
    assert staff_row is not None
    assert staff_row.branch_id == branch_1.id
    assert staff_row.role == "Stylist"

    # Re-login via email+password preserves SALON_STAFF (never downgrades to SALON_RECEPTIONIST)
    login_res = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login_res.status_code == 200
    login_data = login_res.json()
    assert login_data["user"]["role"] == "SALON_STAFF"
    assert login_data["user"]["branchId"] == branch_1.id
    assert login_data["user"]["staffId"] == staff_row.id

    # Branches list shows ONLY branch_1, and querying branch_2 fails with 403
    br_res = client.get("/api/v1/branches", headers=staff_headers)
    assert br_res.status_code == 200
    assert [b["id"] for b in br_res.json()] == [branch_1.id]

    for blocked_url in (
        f"/api/v1/bootstrap?branch_id={branch_2.id}",
        f"/api/v1/customers?branch_id={branch_2.id}",
        f"/api/v1/appointments?branch_id={branch_2.id}",
        f"/api/v1/invoices?branch_id={branch_2.id}",
    ):
        r = client.get(blocked_url, headers=staff_headers)
        assert r.status_code == 403, f"Expected 403 on {blocked_url}, got {r.status_code}"


def test_receptionist_mode_blocks_staff_billing_while_receptionist_bills(client, mock_email, billing_mode_env):
    env = billing_mode_env
    branch_1 = env["branch_1"]
    srv = env["srv_cut"]

    token, staff_user, _, _ = _enroll_salon_staff(
        client, mock_email, env["mgr_headers"], branch_1.id
    )
    staff_headers = {"Authorization": f"Bearer {token}"}

    # Stylist creates their own client cleanly
    cust_res = client.post(
        "/api/v1/customers",
        headers=staff_headers,
        json={"name": "Ananya OwnClient", "phone": "+919822211100"},
    )
    assert cust_res.status_code == 200
    own_cust = cust_res.json()
    assert own_cust["assignedStaffId"] == staff_user["staffId"]

    # In receptionist mode (default), SALON_STAFF is blocked from creating invoices or UPI QR or opening/closing register
    inv_blocked = client.post(
        "/api/v1/invoices",
        headers=staff_headers,
        json={
            "customerId": own_cust["id"],
            "customerName": own_cust["name"],
            "items": [{"id": srv.id, "name": srv.name, "type": "service", "price": 1000.0, "quantity": 1}],
            "paymentMethod": "CASH",
        },
    )
    assert inv_blocked.status_code == 403

    qr_blocked = client.post(
        "/api/v1/payments/generate-upi-qr",
        headers=staff_headers,
        json={"amount": 1000.0},
    )
    assert qr_blocked.status_code == 403

    assert client.post("/api/v1/register/open", headers=staff_headers, json={"openingFloat": 1000}).status_code == 403
    assert client.post("/api/v1/register/close", headers=staff_headers, json={"actualCash": 1000}).status_code == 403
    assert client.post("/api/v1/customers/import", headers=staff_headers, json=[{"name": "Bulk", "phone": "+919900000001"}]).status_code == 403
    assert client.get("/api/v1/customers/export", headers=staff_headers).status_code == 403

    # Meanwhile, branch Receptionist can bill across stylists in the same branch
    rec_bill = client.post(
        "/api/v1/invoices",
        headers=env["rec_headers"],
        json={
            "customerId": own_cust["id"],
            "customerName": own_cust["name"],
            "staffId": staff_user["staffId"],
            "staffName": staff_user["staffName"],
            "items": [
                {
                    "id": srv.id,
                    "name": srv.name,
                    "type": "service",
                    "price": 1000.0,
                    "quantity": 1,
                    "staffId": staff_user["staffId"],
                    "staffName": staff_user["staffName"],
                }
            ],
            "paymentMethod": "CASH",
            "amountReceived": 1000.0,
        },
    )
    assert rec_bill.status_code == 200, rec_bill.text
    assert rec_bill.json()["grandTotal"] == 1000.0


def test_staff_self_billing_mode_per_branch_and_strict_crm_isolation(client, db_session, mock_email, billing_mode_env):
    env = billing_mode_env
    branch_1 = env["branch_1"]
    branch_2 = env["branch_2"]
    other_staff = env["other_staff_b1"]
    srv = env["srv_cut"]

    token, staff_user, _, _ = _enroll_salon_staff(
        client, mock_email, env["mgr_headers"], branch_1.id
    )
    staff_headers = {"Authorization": f"Bearer {token}"}

    # Owner switches ONLY branch_1 to staff_self_billing (leaving salon default & branch_2 on receptionist)
    br_upd = client.put(
        f"/api/v1/branches/{branch_1.id}",
        headers=env["mgr_headers"],
        json={"billingMode": "staff_self_billing"},
    )
    assert br_upd.status_code == 200, br_upd.text
    assert br_upd.json()["billingMode"] == "staff_self_billing"
    assert br_upd.json()["effectiveBillingMode"] == "staff_self_billing"

    me_res = client.get("/api/v1/auth/me", headers=staff_headers)
    assert me_res.status_code == 200
    assert me_res.json()["user"]["effectiveBillingMode"] == "staff_self_billing"

    # Stylist creates their own customer and books their own appointment
    cust_res = client.post(
        "/api/v1/customers",
        headers=staff_headers,
        json={"name": "Meera OwnClient", "phone": "+919822244455"},
    )
    assert cust_res.status_code == 200
    own_cust = cust_res.json()

    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    apt_res = client.post(
        "/api/v1/appointments",
        headers=staff_headers,
        json={
            "customerId": own_cust["id"],
            "customerName": own_cust["name"],
            "customerPhone": own_cust["phone"],
            "serviceId": srv.id,
            "serviceName": srv.name,
            "price": 1000.0,
            "staffId": staff_user["staffId"],
            "staffName": staff_user["staffName"],
            "date": today_str,
            "time": "14:00",
        },
    )
    assert apt_res.status_code == 200, apt_res.text
    own_apt = apt_res.json()

    # Stylist self-bills their own client -> 200 OK & credits only self
    inv_res = client.post(
        "/api/v1/invoices",
        headers=staff_headers,
        json={
            "customerId": own_cust["id"],
            "customerName": own_cust["name"],
            "customerPhone": own_cust["phone"],
            "staffId": staff_user["staffId"],
            "staffName": staff_user["staffName"],
            "items": [
                {
                    "id": srv.id,
                    "name": srv.name,
                    "type": "service",
                    "price": 1000.0,
                    "quantity": 1,
                    "staffId": staff_user["staffId"],
                    "staffName": staff_user["staffName"],
                }
            ],
            "paymentMethod": "UPI",
        },
    )
    assert inv_res.status_code == 200, inv_res.text
    own_inv = inv_res.json()

    # Stylist can generate UPI QR for their own invoice
    qr_own = client.post(
        "/api/v1/payments/generate-upi-qr",
        headers=staff_headers,
        json={"invoiceId": own_inv["id"]},
    )
    assert qr_own.status_code == 200, qr_own.text

    # Stylist CANNOT generate UPI QR or view/refund another stylist's invoice
    assert client.post(
        "/api/v1/payments/generate-upi-qr",
        headers=staff_headers,
        json={"invoiceId": env["inv_other_b1"].id},
    ).status_code == 403

    # Stylist CANNOT bill another stylist's client or credit another stylist
    assert client.post(
        "/api/v1/invoices",
        headers=staff_headers,
        json={
            "customerId": env["cust_other_b1"].id,
            "customerName": env["cust_other_b1"].name,
            "items": [{"id": srv.id, "name": srv.name, "type": "service", "price": 1000.0, "quantity": 1}],
            "paymentMethod": "CASH",
        },
    ).status_code == 403

    assert client.post(
        "/api/v1/invoices",
        headers=staff_headers,
        json={
            "customerId": own_cust["id"],
            "customerName": own_cust["name"],
            "staffId": other_staff.id,
            "staffName": other_staff.name,
            "items": [
                {
                    "id": srv.id,
                    "name": srv.name,
                    "type": "service",
                    "price": 1000.0,
                    "quantity": 1,
                    "staffId": other_staff.id,
                    "staffName": other_staff.name,
                }
            ],
            "paymentMethod": "CASH",
        },
    ).status_code == 403

    # Register open/close stays 403 even in staff_self_billing mode
    assert client.post("/api/v1/register/open", headers=staff_headers, json={"openingFloat": 1000}).status_code == 403

    # Verify strict self-only scoping across list endpoints and bootstrap
    boot = client.get("/api/v1/bootstrap", headers=staff_headers).json()
    assert boot["salon"]["effectiveBillingMode"] == "staff_self_billing"
    assert [c["id"] for c in boot["customers"]] == [own_cust["id"]]
    assert [a["id"] for a in boot["appointments"]] == [own_apt["id"]]
    assert [i["id"] for i in boot["invoices"]] == [own_inv["id"]]
    assert [s["id"] for s in boot["staff"]] == [staff_user["staffId"]]

    custs = client.get("/api/v1/customers", headers=staff_headers).json()
    assert [c["id"] for c in custs] == [own_cust["id"]]

    apts = client.get("/api/v1/appointments", headers=staff_headers).json()
    assert [a["id"] for a in apts] == [own_apt["id"]]

    invs = client.get("/api/v1/invoices", headers=staff_headers).json()
    assert [i["id"] for i in invs] == [own_inv["id"]]

    flws = client.get("/api/v1/followups", headers=staff_headers).json()
    assert all(f["id"] != env["flw_other"].id for f in flws)

    fbs = client.get("/api/v1/feedbacks", headers=staff_headers).json()
    assert all(f["id"] != env["fb_other"].id for f in fbs)

    # Direct access to other stylist's or other branch's records -> 403
    assert client.get(f"/api/v1/customers/{env['cust_other_b1'].id}", headers=staff_headers).status_code == 403
    assert client.put(
        f"/api/v1/customers/{env['cust_other_b1'].id}",
        headers=staff_headers,
        json={"notes": "Tamper"},
    ).status_code == 403
    assert client.get(f"/api/v1/customers/{env['cust_b2'].id}", headers=staff_headers).status_code == 403
    assert client.get(f"/api/v1/invoices/{env['inv_other_b1'].id}", headers=staff_headers).status_code == 403
    assert client.get(f"/api/v1/invoices/{env['inv_b2'].id}", headers=staff_headers).status_code == 403

    # Verify branch_2 still resolves to receptionist mode while salon stays on receptionist default
    b2_data = next(b for b in client.get("/api/v1/branches", headers=env["mgr_headers"]).json() if b["id"] == branch_2.id)
    assert b2_data["effectiveBillingMode"] == "receptionist"
    assert db_session.query(SalonModel).filter(SalonModel.id == env["salon_a"].id).first().billing_mode == "receptionist"
