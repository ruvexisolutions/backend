"""S1-03 Security & Regression Tests for Salon, Branch, and Role Isolation (SEC-03)."""

import pytest

from app.core.models import (
    AppointmentModel,
    BranchModel,
    CashRegisterShiftModel,
    CustomerModel,
    ExpenseModel,
    InventoryModel,
    InvoiceModel,
    SalonModel,
    ServiceModel,
    StaffModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password


@pytest.fixture
def branch_env(db_session, seed_test_data):
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]

    br_a1 = BranchModel(id="brn_s103_a1", salon_id=salon_a.id, name="Indiranagar")
    br_a2 = BranchModel(id="brn_s103_a2", salon_id=salon_a.id, name="Koramangala")
    br_b1 = BranchModel(id="brn_s103_b1", salon_id=salon_b.id, name="Mumbai Bandra")
    db_session.add_all([br_a1, br_a2, br_b1])
    db_session.flush()

    rec_a1 = UserModel(
        id="usr_rec_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Rec Branch A1",
        email="rec.a1@lumiere.com",
        password_hash=hash_password("password123"),
        role="SALON_RECEPTIONIST",
    )
    mgr_a1 = UserModel(
        id="usr_mgr_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Mgr Branch A1",
        email="mgr.a1@lumiere.com",
        password_hash=hash_password("password123"),
        role="SALON_MANAGER",
    )
    db_session.add_all([rec_a1, mgr_a1])

    cust_a1 = CustomerModel(
        id="cst_s103_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Client A1",
        phone="+919811100001",
        vip_tier="Gold VIP",
        wallet_balance=500.0,
    )
    cust_a2 = CustomerModel(
        id="cst_s103_a2",
        salon_id=salon_a.id,
        branch_id=br_a2.id,
        name="Client A2",
        phone="+919811100002",
        vip_tier="Gold VIP",
        wallet_balance=300.0,
    )
    cust_b1 = CustomerModel(
        id="cst_s103_b1",
        salon_id=salon_b.id,
        branch_id=br_b1.id,
        name="Client B1",
        phone="+919811100003",
        wallet_balance=900.0,
    )
    db_session.add_all([cust_a1, cust_a2, cust_b1])

    stf_a2 = StaffModel(
        id="stf_s103_a2",
        salon_id=salon_a.id,
        branch_id=br_a2.id,
        name="Stylist A2",
        email="stylist.a2@lumiere.com",
    )
    db_session.add(stf_a2)

    srv_a = ServiceModel(
        id="srv_s103_a",
        salon_id=salon_a.id,
        name="Haircut",
        category="Hair",
        price=500.0,
    )
    db_session.add(srv_a)

    inv_a2 = InvoiceModel(
        id="inv_s103_a2",
        salon_id=salon_a.id,
        branch_id=br_a2.id,
        invoice_number="RVX-A2-001",
        customer_id=cust_a2.id,
        customer_name=cust_a2.name,
        grand_total=500.0,
        status="paid",
        payment_method="CASH",
    )
    exp_a2 = ExpenseModel(
        id="exp_s103_a2",
        salon_id=salon_a.id,
        branch_id=br_a2.id,
        title="Branch A2 Supplies",
        amount=400.0,
    )
    shift_a2 = CashRegisterShiftModel(
        id="shift_s103_a2",
        salon_id=salon_a.id,
        branch_id=br_a2.id,
        opening_float=1500.0,
        status="open",
    )
    db_session.add_all([inv_a2, exp_a2, shift_a2])
    db_session.commit()

    return {
        **seed_test_data,
        "br_a1": br_a1,
        "br_a2": br_a2,
        "br_b1": br_b1,
        "rec_a1": rec_a1,
        "mgr_a1": mgr_a1,
        "tok_rec_a1": create_access_token({"sub": rec_a1.id, "role": "SALON_RECEPTIONIST", "tv": 1}),
        "tok_mgr_a1": create_access_token({"sub": mgr_a1.id, "role": "SALON_MANAGER", "tv": 1}),
        "cust_a1": cust_a1,
        "cust_a2": cust_a2,
        "cust_b1": cust_b1,
        "stf_a2": stf_a2,
        "srv_a": srv_a,
        "inv_a2": inv_a2,
        "exp_a2": exp_a2,
        "shift_a2": shift_a2,
    }


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_1_to_3_cross_salon_customer_isolation(client, branch_env):
    hdr_a = _h(branch_env["token_mgr_a"])
    cust_b1 = branch_env["cust_b1"]

    # 1. Salon A cannot list or view Salon B customers
    list_a = client.get("/api/v1/customers", headers=hdr_a)
    assert list_a.status_code == 200
    assert all(c["id"] != cust_b1.id for c in list_a.json())
    assert client.get(f"/api/v1/customers/{cust_b1.id}", headers=hdr_a).status_code == 404

    # 2. Salon A cannot modify Salon B customers
    assert client.put(
        f"/api/v1/customers/{cust_b1.id}",
        headers=hdr_a,
        json={"name": "Hacked"},
    ).status_code == 404

    # 3. Salon A cannot delete Salon B customers
    assert client.delete(f"/api/v1/customers/{cust_b1.id}", headers=hdr_a).status_code == 404


def test_4_to_7_branch_receptionist_customer_and_invoice_isolation(client, branch_env):
    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    cust_a1 = branch_env["cust_a1"]
    cust_a2 = branch_env["cust_a2"]
    br_a2 = branch_env["br_a2"]

    # 4. Branch A1 receptionist cannot list Branch A2 customers (even VIPs, or by passing ?branch_id=br_a2)
    list_resp = client.get("/api/v1/customers", headers=hdr_rec_a1)
    assert list_resp.status_code == 200
    ids = {c["id"] for c in list_resp.json()}
    assert cust_a1.id in ids
    assert cust_a2.id not in ids

    assert client.get(f"/api/v1/customers?branch_id={br_a2.id}", headers=hdr_rec_a1).status_code == 403

    # 5. Branch A1 receptionist cannot view Branch A2 customer by ID
    assert client.get(f"/api/v1/customers/{cust_a2.id}", headers=hdr_rec_a1).status_code == 403
    assert client.get(f"/api/v1/customers/{cust_a1.id}", headers=hdr_rec_a1).status_code == 200

    # 6. Branch A1 receptionist cannot modify Branch A2 customer
    assert client.put(
        f"/api/v1/customers/{cust_a2.id}",
        headers=hdr_rec_a1,
        json={"name": "Tampered"},
    ).status_code == 403

    # 7. Branch A1 receptionist cannot create invoices for Branch A2 customers or in Branch A2
    assert client.post(
        "/api/v1/invoices",
        headers=hdr_rec_a1,
        json={
            "customerId": cust_a2.id,
            "items": [{"id": branch_env["srv_a"].id, "name": "Haircut", "price": 500, "quantity": 1, "type": "service"}],
            "paymentMethod": "CASH",
        },
    ).status_code == 403

    assert client.post(
        "/api/v1/invoices",
        headers=hdr_rec_a1,
        json={
            "branchId": br_a2.id,
            "customerId": cust_a1.id,
            "items": [{"id": branch_env["srv_a"].id, "name": "Haircut", "price": 500, "quantity": 1, "type": "service"}],
            "paymentMethod": "CASH",
        },
    ).status_code == 403


def test_8_to_11_receptionist_blocked_from_owner_reports_expenses_staff_and_other_register(client, branch_env):
    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    br_a2 = branch_env["br_a2"]

    # 8. Receptionist cannot access owner-only financial reports
    assert client.get("/api/v1/reports/summary", headers=hdr_rec_a1).status_code == 403

    # 9. Receptionist cannot access expenses
    assert client.get("/api/v1/expenses", headers=hdr_rec_a1).status_code == 403
    assert client.post("/api/v1/expenses", headers=hdr_rec_a1, json={"title": "Tea", "amount": 50}).status_code == 403
    assert client.delete(f"/api/v1/expenses/{branch_env['exp_a2'].id}", headers=hdr_rec_a1).status_code == 403

    # 10. Receptionist cannot access manager-only staff operations (and cannot toggle-clock Branch A2 staff)
    assert client.post("/api/v1/staff", headers=hdr_rec_a1, json={"name": "Rogue Staff"}).status_code == 403
    assert client.put(f"/api/v1/staff/{branch_env['stf_a2'].id}", headers=hdr_rec_a1, json={"name": "Hacked"}).status_code == 403
    assert client.delete(f"/api/v1/staff/{branch_env['stf_a2'].id}", headers=hdr_rec_a1).status_code == 403
    assert client.post(f"/api/v1/staff/{branch_env['stf_a2'].id}/toggle-clock", headers=hdr_rec_a1).status_code == 403

    # 11. Receptionist cannot access unauthorized cash register records (Branch A2)
    assert client.get(f"/api/v1/register/current?branch_id={br_a2.id}", headers=hdr_rec_a1).status_code == 403
    assert client.post("/api/v1/register/open", headers=hdr_rec_a1, json={"branchId": br_a2.id}).status_code == 403
    assert client.post("/api/v1/register/close", headers=hdr_rec_a1, json={"branchId": br_a2.id, "countedCash": 0}).status_code == 403

    # Own branch register works cleanly
    reg_a1 = client.get("/api/v1/register/current", headers=hdr_rec_a1)
    assert reg_a1.status_code == 200
    assert reg_a1.json()["hasOpenShift"] is False


def test_12_to_15_wallet_mass_assignment_and_self_escalation_blocked(client, db_session, branch_env):
    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    cust_a1 = branch_env["cust_a1"]
    br_a2 = branch_env["br_a2"]

    # 12a. Receptionist cannot modify walletBalance via PUT /customers/{id}
    put_wallet = client.put(
        f"/api/v1/customers/{cust_a1.id}",
        headers=hdr_rec_a1,
        json={"walletBalance": 99999.0},
    )
    assert put_wallet.status_code == 403
    db_session.refresh(cust_a1)
    assert cust_a1.wallet_balance == 500.0

    # 12b. Manager also cannot mass-assign walletBalance directly via PUT /customers/{id}
    mgr_put_wallet = client.put(
        f"/api/v1/customers/{cust_a1.id}",
        headers=_h(branch_env["token_mgr_a"]),
        json={"walletBalance": 99999.0},
    )
    assert mgr_put_wallet.status_code == 403
    db_session.refresh(cust_a1)
    assert cust_a1.wallet_balance == 500.0

    # 12c. Receptionist cannot call /customers/{id}/wallet top-up
    assert client.post(
        f"/api/v1/customers/{cust_a1.id}/wallet",
        headers=hdr_rec_a1,
        json={"amount": 1000.0},
    ).status_code == 403

    # 13, 14, 15. Receptionist cannot change customer branchId or escalate role/salon/branch
    assert client.put(
        f"/api/v1/customers/{cust_a1.id}",
        headers=hdr_rec_a1,
        json={"branchId": br_a2.id},
    ).status_code == 403

    # Even if client passes salon_id or branch_id in payload, backend uses DB user's salon/branch
    created = client.post(
        "/api/v1/customers",
        headers=hdr_rec_a1,
        json={"name": "Branch A1 Walkin", "phone": "+919822200011", "salonId": branch_env["salon_b"].id},
    )
    assert created.status_code == 200
    assert created.json()["salonId"] == branch_env["salon_a"].id
    assert created.json()["branchId"] == branch_env["br_a1"].id


def test_16_to_21_manager_branch_scoping_owner_access_and_relationship_checks(client, branch_env):
    hdr_mgr_a = _h(branch_env["token_mgr_a"])      # Salon-wide owner/manager
    hdr_mgr_a1 = _h(branch_env["tok_mgr_a1"])    # Branch-scoped manager (br_a1)
    br_a1 = branch_env["br_a1"]
    br_a2 = branch_env["br_a2"]
    br_b1 = branch_env["br_b1"]

    # 16. Manager A cannot access Salon B records
    assert client.get(f"/api/v1/customers/{branch_env['cust_b1'].id}", headers=hdr_mgr_a).status_code == 404

    # 17. Branch-scoped manager (br_a1) cannot access br_a2 records or reports
    assert client.get(f"/api/v1/customers?branch_id={br_a2.id}", headers=hdr_mgr_a1).status_code == 403
    assert client.get(f"/api/v1/customers/{branch_env['cust_a2'].id}", headers=hdr_mgr_a1).status_code == 403
    assert client.get(f"/api/v1/reports/summary?branch_id={br_a2.id}", headers=hdr_mgr_a1).status_code == 403
    assert client.delete(f"/api/v1/expenses/{branch_env['exp_a2'].id}", headers=hdr_mgr_a1).status_code == 403

    # 18. Salon-wide owner can access all authorized branches within their salon
    assert client.get(f"/api/v1/customers?branch_id={br_a1.id}", headers=hdr_mgr_a).status_code == 200
    assert client.get(f"/api/v1/customers?branch_id={br_a2.id}", headers=hdr_mgr_a).status_code == 200
    assert client.get(f"/api/v1/reports/summary?branch_id={br_a2.id}", headers=hdr_mgr_a).status_code == 200

    # 19 & 20. Invalid branch-to-salon relationships and cross-tenant links rejected
    assert client.get(f"/api/v1/customers?branch_id={br_b1.id}", headers=hdr_mgr_a).status_code == 400
    assert client.post(
        "/api/v1/customers",
        headers=hdr_mgr_a,
        json={"name": "Bad Branch", "phone": "+919822200022", "branchId": br_b1.id},
    ).status_code == 400
    assert client.post(
        "/api/v1/appointments",
        headers=hdr_mgr_a,
        json={"customerId": branch_env["cust_b1"].id, "serviceName": "Cut"},
    ).status_code == 404

    # 21. List endpoints enforce the same isolation as single-record endpoints
    inv_list = client.get("/api/v1/invoices", headers=_h(branch_env["tok_rec_a1"]))
    assert inv_list.status_code == 200
    assert all(i["id"] != branch_env["inv_a2"].id for i in inv_list.json())
    assert client.get(f"/api/v1/invoices/{branch_env['inv_a2'].id}", headers=_h(branch_env["tok_rec_a1"])).status_code == 403


def test_22_and_23_unauthenticated_rejected_and_legitimate_receptionist_workflow(client, branch_env):
    # 22. Unauthenticated requests rejected
    assert client.get("/api/v1/customers").status_code == 401
    assert client.get("/api/v1/invoices").status_code == 401
    assert client.get("/api/v1/expenses").status_code == 401

    # 23. Legitimate Branch A1 receptionist workflow works end-to-end
    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    cust_a1 = branch_env["cust_a1"]

    appt = client.post(
        "/api/v1/appointments",
        headers=hdr_rec_a1,
        json={
            "customerId": cust_a1.id,
            "customerName": cust_a1.name,
            "serviceName": "Haircut",
            "date": "2026-12-01",
            "startTime": "11:00",
        },
    )
    assert appt.status_code == 200
    assert appt.json()["branchId"] == branch_env["br_a1"].id

    inv = client.post(
        "/api/v1/invoices",
        headers=hdr_rec_a1,
        json={
            "customerId": cust_a1.id,
            "items": [{"id": branch_env["srv_a"].id, "name": "Haircut", "price": 500, "quantity": 1, "type": "service"}],
            "paymentMethod": "CASH",
        },
    )
    assert inv.status_code == 200
    assert inv.json()["branchId"] == branch_env["br_a1"].id
    assert client.get(f"/api/v1/invoices/{inv.json()['id']}", headers=hdr_rec_a1).status_code == 200


def test_24_to_27_branch_receptionist_cannot_see_unassigned_records(client, db_session, seed_test_data, branch_env):
    salon_a = seed_test_data["salon_a"]

    cust_unassigned = CustomerModel(
        id="cst_unassigned_legacy",
        salon_id=salon_a.id,
        branch_id="",
        name="Legacy Unassigned Customer",
        phone="+919900099001",
    )
    staff_unassigned = StaffModel(
        id="stf_unassigned_legacy",
        salon_id=salon_a.id,
        branch_id="",
        name="Legacy Unassigned Stylist",
        phone="+919900099002",
        email="legacy.stylist@lumiere.com",
        role="Stylist",
    )
    apt_unassigned = AppointmentModel(
        id="apt_unassigned_legacy",
        salon_id=salon_a.id,
        branch_id="",
        customer_id=cust_unassigned.id,
        customer_name=cust_unassigned.name,
        service_name="Haircut",
        date="2026-12-02",
        start_time="12:00",
        end_time="12:45",
        price=500.0,
    )
    inv_unassigned = InvoiceModel(
        id="inv_unassigned_legacy",
        salon_id=salon_a.id,
        branch_id="",
        invoice_number="INV-UNASSIGNED-001",
        customer_id=cust_unassigned.id,
        customer_name=cust_unassigned.name,
        grand_total=500.0,
        status="paid",
    )
    db_session.add_all([cust_unassigned, staff_unassigned, apt_unassigned, inv_unassigned])
    db_session.commit()

    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    hdr_mgr_a = _h(seed_test_data["token_mgr_a"])

    # 1. Unassigned customer hidden from branch receptionist, visible to salon-wide manager
    cust_list_rec = client.get("/api/v1/customers", headers=hdr_rec_a1)
    assert cust_list_rec.status_code == 200
    assert all(c["id"] != cust_unassigned.id for c in cust_list_rec.json())
    assert client.get(f"/api/v1/customers/{cust_unassigned.id}", headers=hdr_rec_a1).status_code == 403
    assert client.put(f"/api/v1/customers/{cust_unassigned.id}", headers=hdr_rec_a1, json={"name": "Hack"}).status_code == 403
    assert any(c["id"] == cust_unassigned.id for c in client.get("/api/v1/customers", headers=hdr_mgr_a).json())

    # 2. Unassigned appointment hidden from branch receptionist, visible to salon-wide manager
    apt_list_rec = client.get("/api/v1/appointments", headers=hdr_rec_a1)
    assert apt_list_rec.status_code == 200
    assert all(a["id"] != apt_unassigned.id for a in apt_list_rec.json())
    assert client.put(f"/api/v1/appointments/{apt_unassigned.id}", headers=hdr_rec_a1, json={"notes": "Hack"}).status_code == 403
    assert client.delete(f"/api/v1/appointments/{apt_unassigned.id}", headers=hdr_rec_a1).status_code == 403
    assert any(a["id"] == apt_unassigned.id for a in client.get("/api/v1/appointments", headers=hdr_mgr_a).json())

    # 3. Unassigned invoice hidden from branch receptionist, visible to salon-wide manager
    inv_list_rec = client.get("/api/v1/invoices", headers=hdr_rec_a1)
    assert inv_list_rec.status_code == 200
    assert all(i["id"] != inv_unassigned.id for i in inv_list_rec.json())
    assert client.get(f"/api/v1/invoices/{inv_unassigned.id}", headers=hdr_rec_a1).status_code == 403
    assert any(i["id"] == inv_unassigned.id for i in client.get("/api/v1/invoices", headers=hdr_mgr_a).json())

    # 4. Unassigned staff hidden from branch receptionist, visible to salon-wide manager
    staff_list_rec = client.get("/api/v1/staff", headers=hdr_rec_a1)
    assert staff_list_rec.status_code == 200
    assert all(s["id"] != staff_unassigned.id for s in staff_list_rec.json())
    assert client.post(f"/api/v1/staff/{staff_unassigned.id}/toggle-clock", headers=hdr_rec_a1).status_code == 403
    assert any(s["id"] == staff_unassigned.id for s in client.get("/api/v1/staff", headers=hdr_mgr_a).json())

    # Also verify /bootstrap excludes all unassigned records for branch receptionist
    boot_rec = client.get("/api/v1/bootstrap", headers=hdr_rec_a1).json()
    assert all(c["id"] != cust_unassigned.id for c in boot_rec["customers"])
    assert all(a["id"] != apt_unassigned.id for a in boot_rec["appointments"])
    assert all(i["id"] != inv_unassigned.id for i in boot_rec["invoices"])
    assert all(s["id"] != staff_unassigned.id for s in boot_rec["staff"])


def test_28_to_30_bootstrap_role_filtering(client, db_session, seed_test_data, branch_env):
    salon_a = seed_test_data["salon_a"]
    salon_a.bank_account_number = "123456789012"
    salon_a.bank_ifsc = "HDFC0001234"
    salon_a.bank_name = "HDFC Bank"

    inv_item = InventoryModel(
        id="inv_s103_a",
        salon_id=salon_a.id,
        name="Keratin Serum",
        sku="SKU-S103-A",
        current_stock=12,
        cost_price=450.0,
        selling_price=950.0,
        retail_price=950.0,
        supplier="Secret Distributor Ltd",
    )
    staff_a1 = StaffModel(
        id="stf_s103_boot_a1",
        salon_id=salon_a.id,
        branch_id=branch_env["br_a1"].id,
        name="Bootstrap Stylist A1",
        phone="+919900099011",
        email="boot.stylist@lumiere.com",
        role="Stylist",
        commission_rate=25.0,
        today_earnings=1500.0,
    )
    db_session.add_all([inv_item, staff_a1])
    db_session.commit()

    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    hdr_mgr_a = _h(seed_test_data["token_mgr_a"])

    # 5 & 6. Receptionist bootstrap excludes expenses and owner-only financial/config fields
    boot_rec = client.get("/api/v1/bootstrap", headers=hdr_rec_a1)
    assert boot_rec.status_code == 200
    rec_data = boot_rec.json()

    assert "expenses" not in rec_data
    for forbidden_salon_key in (
        "bankAccountName",
        "bankAccountNumber",
        "bankIfsc",
        "bankName",
        "trialStartedAt",
        "trialEndsAt",
        "subscriptionStatus",
        "subscriptionPlan",
        "isTrialActive",
        "trialDaysLeft",
        "whatsapp",
    ):
        assert forbidden_salon_key not in rec_data["salon"]

    # Operational POS fields retained
    assert "upiEnabled" in rec_data["salon"]
    assert "cashEnabled" in rec_data["salon"]
    assert len(rec_data["customers"]) >= 1
    assert len(rec_data["services"]) >= 1
    assert len(rec_data["staff"]) >= 1
    assert len(rec_data["inventory"]) >= 1

    for st in rec_data["staff"]:
        for forbidden_staff_key in ("commissionRate", "todayEarnings", "todayCommission", "todayRevenue"):
            assert forbidden_staff_key not in st

    for item in rec_data["inventory"]:
        assert "costPrice" not in item
        assert "supplier" not in item
        assert "sellingPrice" in item

    # /salon endpoint also strips owner-only fields for receptionists
    salon_rec = client.get("/api/v1/salon", headers=hdr_rec_a1).json()
    assert "bankAccountNumber" not in salon_rec
    assert "whatsapp" not in salon_rec

    # 7. Manager bootstrap retains authorized management data
    boot_mgr = client.get("/api/v1/bootstrap", headers=hdr_mgr_a)
    assert boot_mgr.status_code == 200
    mgr_data = boot_mgr.json()
    assert mgr_data["salon"]["bankAccountNumber"] == "123456789012"
    assert "whatsapp" in mgr_data["salon"]
    assert "subscriptionPlan" in mgr_data["salon"]
    assert any("commissionRate" in st and "todayEarnings" in st for st in mgr_data["staff"])
    assert any(it.get("costPrice") == 450.0 and it.get("supplier") == "Secret Distributor Ltd" for it in mgr_data["inventory"])


def test_31_to_34_inventory_and_services_rbac_and_cross_salon(client, db_session, seed_test_data, branch_env):
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]

    inv_a = InventoryModel(
        id="inv_s103_rbac_a",
        salon_id=salon_a.id,
        name="Shampoo A",
        sku="SKU-RBAC-A",
        cost_price=200.0,
        selling_price=500.0,
        supplier="Vendor A",
    )
    inv_b = InventoryModel(
        id="inv_s103_rbac_b",
        salon_id=salon_b.id,
        name="Shampoo B",
        sku="SKU-RBAC-B",
        cost_price=300.0,
        selling_price=700.0,
        supplier="Vendor B",
    )
    srv_b = ServiceModel(
        id="srv_s103_b",
        salon_id=salon_b.id,
        name="Salon B Exclusive",
        price=1200.0,
    )
    db_session.add_all([inv_a, inv_b, srv_b])
    db_session.commit()

    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    hdr_mgr_a = _h(seed_test_data["token_mgr_a"])

    # 8. Receptionist cannot create, update, adjust, or delete inventory
    assert client.post("/api/v1/inventory", headers=hdr_rec_a1, json={"name": "Hack", "sku": "HACK-1"}).status_code == 403
    assert client.put(f"/api/v1/inventory/{inv_a.id}", headers=hdr_rec_a1, json={"currentStock": 999}).status_code == 403
    assert client.post(f"/api/v1/inventory/{inv_a.id}/adjust-stock", headers=hdr_rec_a1, json={"change": -5}).status_code == 403
    assert client.delete(f"/api/v1/inventory/{inv_a.id}", headers=hdr_rec_a1).status_code == 403

    # 9. Receptionist cannot access inventory ledger or restricted cost/supplier data
    assert client.get("/api/v1/inventory/ledger", headers=hdr_rec_a1).status_code == 403
    inv_list_rec = client.get("/api/v1/inventory", headers=hdr_rec_a1)
    assert inv_list_rec.status_code == 200
    for item in inv_list_rec.json():
        assert "costPrice" not in item
        assert "supplier" not in item
        assert item["salonId"] == salon_a.id

    # 10. Receptionist cannot modify services, but can read salon services
    assert client.get("/api/v1/services", headers=hdr_rec_a1).status_code == 200
    assert client.post("/api/v1/services", headers=hdr_rec_a1, json={"name": "Free Service", "price": 0}).status_code == 403
    assert client.put(f"/api/v1/services/{branch_env['srv_a'].id}", headers=hdr_rec_a1, json={"price": 1}).status_code == 403
    assert client.delete(f"/api/v1/services/{branch_env['srv_a'].id}", headers=hdr_rec_a1).status_code == 403

    # 11. Cross-salon inventory & service access rejected
    assert all(it["id"] != inv_b.id for it in client.get("/api/v1/inventory", headers=hdr_mgr_a).json())
    assert client.put(f"/api/v1/inventory/{inv_b.id}", headers=hdr_mgr_a, json={"name": "Hijack"}).status_code == 404
    assert client.post(f"/api/v1/inventory/{inv_b.id}/adjust-stock", headers=hdr_mgr_a, json={"change": 10}).status_code == 404
    assert all(s["id"] != srv_b.id for s in client.get("/api/v1/services", headers=hdr_mgr_a).json())
    assert client.put(f"/api/v1/services/{srv_b.id}", headers=hdr_mgr_a, json={"price": 1}).status_code == 404
    assert client.delete(f"/api/v1/services/{srv_b.id}", headers=hdr_mgr_a).status_code == 404


def test_35_maintenance_endpoints_reject_ordinary_salon_users(client, seed_test_data, branch_env):
    hdr_rec_a1 = _h(branch_env["tok_rec_a1"])
    hdr_mgr_a = _h(seed_test_data["token_mgr_a"])

    for path in (
        "/api/v1/public/system/wipe-all-data",
        "/api/v1/public/salons/purge-decommissioned",
        "/api/v1/public/system/remove-services",
    ):
        assert client.post(path).status_code == 401
        assert client.post(path, headers=hdr_rec_a1).status_code == 403
        assert client.post(path, headers=hdr_mgr_a).status_code == 403
