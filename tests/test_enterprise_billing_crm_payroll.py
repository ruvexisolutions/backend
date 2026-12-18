"""End-to-end verification suite for Bill Editing, Memberships, Loyalty Card, and Staff Payroll."""

from datetime import datetime, timedelta
from fastapi.testclient import TestClient

from app.core.models import (
    BranchModel,
    CustomerMembershipModel,
    CustomerModel,
    ExpenseModel,
    InventoryModel,
    InvoiceModel,
    LoyaltyTransactionModel,
    ServiceModel,
    StaffModel,
    UserModel,
)
from app.core.security import create_access_token, hash_password


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _seed_ops_env(db_session, seed_test_data):
    salon_a = seed_test_data["salon_a"]
    mgr_a = seed_test_data["mgr_a"]

    br_a = BranchModel(
        id="brn_ent_a1",
        salon_id=salon_a.id,
        name="Bandra Main",
        city="Mumbai",
    )
    db_session.add(br_a)

    srv1 = ServiceModel(
        id="srv_ent_cut",
        salon_id=salon_a.id,
        name="Signature Haircut",
        category="Hair",
        price=1000.0,
        duration_minutes=45,
    )
    srv2 = ServiceModel(
        id="srv_ent_spa",
        salon_id=salon_a.id,
        name="Botanical Hair Spa",
        category="Hair",
        price=2000.0,
        duration_minutes=60,
    )
    prod1 = InventoryModel(
        id="inv_ent_serum",
        salon_id=salon_a.id,
        name="Argan Elixir",
        sku="SKU-ARG-001",
        usage_type="Retail Sale",
        current_stock=10,
        min_threshold=3,
        retail_price=500.0,
        selling_price=500.0,
        cost_price=200.0,
    )
    db_session.add_all([srv1, srv2, prod1])

    stf_user = UserModel(
        id="usr_ent_stf1",
        salon_id=salon_a.id,
        branch_id=br_a.id,
        name="Kiran Stylist",
        email="kiran@lumiere.com",
        phone="+919800055555",
        role="SALON_STAFF",
        password_hash=hash_password("password123"),
    )
    stf1 = StaffModel(
        id="stf_ent_1",
        salon_id=salon_a.id,
        branch_id=br_a.id,
        name="Kiran Stylist",
        email="kiran@lumiere.com",
        phone="+919800055555",
        role="Senior Stylist",
        commission_rate=20.0,
        base_salary=15000.0,
        salary_type="base_plus_commission",
    )
    db_session.add_all([stf_user, stf1])

    cust = CustomerModel(
        id="cst_ent_1",
        salon_id=salon_a.id,
        branch_id=br_a.id,
        name="Meera Kapoor",
        phone="+919811199999",
        email="meera@example.com",
        loyalty_points=200,
        wallet_balance=3000.0,
        vip_tier="Standard",
    )
    db_session.add(cust)
    db_session.commit()

    token_staff = create_access_token({
        "sub": stf_user.id,
        "email": stf_user.email,
        "role": stf_user.role,
        "salon_id": salon_a.id,
        "tv": 1,
    })

    return {
        **seed_test_data,
        "branch": br_a,
        "srv1": srv1,
        "srv2": srv2,
        "prod1": prod1,
        "stf1": stf1,
        "stf_user": stf_user,
        "cust": cust,
        "token_staff": token_staff,
    }


def test_bill_editing_rbac_deltas_shift_and_audit(client: TestClient, db_session, seed_test_data):
    env = _seed_ops_env(db_session, seed_test_data)
    mgr_hdr = _auth(env["token_mgr_a"])
    rec_hdr = _auth(env["token_rec_a"])
    other_hdr = _auth(env["token_mgr_b"])

    # Open cash register shift
    sh_res = client.post(
        "/api/v1/register/open",
        json={"branchId": env["branch"].id, "openingFloat": 1000.0},
        headers=mgr_hdr,
    )
    assert sh_res.status_code == 200

    # 1. Create a PENDING invoice via receptionist, then edit it cleanly
    pend_res = client.post(
        "/api/v1/invoices",
        json={
            "branchId": env["branch"].id,
            "customerId": env["cust"].id,
            "status": "pending",
            "paymentMethod": "CASH",
            "items": [
                {"id": env["srv1"].id, "name": env["srv1"].name, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
        },
        headers=rec_hdr,
    )
    assert pend_res.status_code == 200, pend_res.text
    pend_inv = pend_res.json()
    assert pend_inv["status"] == "pending"
    assert pend_inv["grandTotal"] == 1000.0

    # Receptionist edits pending bill before payment
    edit_pend = client.put(
        f"/api/v1/invoices/{pend_inv['id']}",
        json={
            "items": [
                {"id": env["srv2"].id, "name": env["srv2"].name, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
            "discountAmount": 100.0,
            "reason": "Client upgraded from haircut to spa",
        },
        headers=rec_hdr,
    )
    assert edit_pend.status_code == 200, edit_pend.text
    assert edit_pend.json()["invoice"]["grandTotal"] == 1900.0
    assert len(edit_pend.json()["invoice"]["editHistory"]) == 1

    # 2. Create a PAID invoice with retail product + service + loyalty redemption + WALLET split
    paid_res = client.post(
        "/api/v1/invoices",
        json={
            "branchId": env["branch"].id,
            "customerId": env["cust"].id,
            "status": "paid",
            "paymentMethod": "SPLIT",
            "paymentBreakdown": {"cash": 900.0, "wallet": 500.0},
            "loyaltyPointsRedeemed": 100,
            "items": [
                {"id": env["srv1"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
                {"id": env["prod1"].id, "type": "product", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
        },
        headers=mgr_hdr,
    )
    assert paid_res.status_code == 200, paid_res.text
    paid_inv = paid_res.json()
    # Subtotal = 1500, redeemed 100 -> grandTotal = 1400 (earned 5% = 70 pts)
    assert paid_inv["grandTotal"] == 1400.0

    db_session.refresh(env["prod1"])
    db_session.refresh(env["cust"])
    db_session.refresh(env["stf1"])
    assert env["prod1"].current_stock == 9
    assert env["cust"].wallet_balance == 2500.0
    assert env["cust"].loyalty_points == 200 - 100 + 70  # 170
    assert env["stf1"].today_revenue == 1500.0

    # Receptionist CANNOT edit a settled PAID bill (403)
    rec_paid_block = client.put(
        f"/api/v1/invoices/{paid_inv['id']}",
        json={"items": paid_inv["items"], "reason": "Try unauthorized paid edit"},
        headers=rec_hdr,
    )
    assert rec_paid_block.status_code == 403

    # Tenant B manager CANNOT edit Tenant A bill
    cross_tenant = client.put(
        f"/api/v1/invoices/{paid_inv['id']}",
        json={"items": paid_inv["items"], "reason": "Cross tenant"},
        headers=other_hdr,
    )
    assert cross_tenant.status_code == 404

    # Insufficient extra stock should reject cleanly with 400 and mutate nothing
    too_many_prods = client.put(
        f"/api/v1/invoices/{paid_inv['id']}",
        json={
            "items": [
                {"id": env["prod1"].id, "type": "product", "quantity": 50, "staffId": env["stf1"].id},
            ],
            "paymentMethod": "CASH",
            "reason": "Too much stock",
        },
        headers=mgr_hdr,
    )
    assert too_many_prods.status_code == 400

    # Manager edits PAID bill: adds 2nd bottle (+1 qty) + swaps srv1 -> srv2, full CASH, 50 pts redeemed
    edit_paid = client.put(
        f"/api/v1/invoices/{paid_inv['id']}",
        json={
            "items": [
                {"id": env["srv2"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
                {"id": env["prod1"].id, "type": "product", "quantity": 2, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
            "loyaltyPointsRedeemed": 50,
            "tipAmount": 100.0,
            "paymentMethod": "CASH",
            "reason": "Customer added extra serum & upgraded spa",
        },
        headers=mgr_hdr,
    )
    assert edit_paid.status_code == 200, edit_paid.text
    edited_inv = edit_paid.json()["invoice"]
    # New subtotal: 2000 + (2*500)=3000 - 50 pts + 100 tip = 3050 (earned 5% = 152 pts)
    assert edited_inv["subtotal"] == 3000.0
    assert edited_inv["grandTotal"] == 3050.0
    assert edited_inv["editedByName"] == env["mgr_a"].name
    assert len(edited_inv["editHistory"]) == 1

    db_session.refresh(env["prod1"])
    db_session.refresh(env["cust"])
    db_session.refresh(env["stf1"])
    assert env["prod1"].current_stock == 8  # 10 -> 9 -> 8
    assert env["cust"].wallet_balance == 3000.0  # Old 500 wallet split refunded back
    assert env["cust"].total_spend == 3050.0
    # Points: started 200 -> old paid 170 -> +50 returned redeemed + (152-70)=82 earned = 302
    assert env["cust"].loyalty_points == 302
    assert env["stf1"].today_revenue == 3000.0

    # Open shift cash drawer reconciled to 1000 opening + 3050 cash = 4050
    reg = client.get(f"/api/v1/register/current?branch_id={env['branch'].id}", headers=mgr_hdr).json()
    assert reg["shift"]["cashSales"] == 3050.0
    assert reg["shift"]["expectedCash"] == 4050.0

    # Refund invoice and verify refunded bill CANNOT be edited
    ref_res = client.post(
        f"/api/v1/invoices/{paid_inv['id']}/refund",
        json={"reason": "Cancelled order"},
        headers=mgr_hdr,
    )
    assert ref_res.status_code == 200
    edit_after_ref = client.put(
        f"/api/v1/invoices/{paid_inv['id']}",
        json={"items": edited_inv["items"], "reason": "Edit after refund"},
        headers=mgr_hdr,
    )
    assert edit_after_ref.status_code == 400


def test_memberships_plans_enrollment_pos_discount_and_loyalty_card(client: TestClient, db_session, seed_test_data):
    env = _seed_ops_env(db_session, seed_test_data)
    mgr_hdr = _auth(env["token_mgr_a"])
    rec_hdr = _auth(env["token_rec_a"])

    # 1. Configure Loyalty Card Rules
    cfg_res = client.put(
        "/api/v1/loyalty/config",
        json={
            "cardTitle": "Lumiere Royal Card",
            "earnRatePercent": 10.0,
            "pointValueInr": 1.0,
            "minRedeemPoints": 50,
            "stampTarget": 2,
            "stampRewardTitle": "Free Hair Spa Ritual",
            "welcomeBonusPoints": 75,
        },
        headers=mgr_hdr,
    )
    assert cfg_res.status_code == 200, cfg_res.text
    assert cfg_res.json()["earnRatePercent"] == 10.0
    assert cfg_res.json()["stampTarget"] == 2

    # 2. Receptionist cannot create membership plans (manager-only)
    rec_plan = client.post(
        "/api/v1/memberships/plans",
        json={"name": "Blocked Plan", "price": 999.0},
        headers=rec_hdr,
    )
    assert rec_plan.status_code == 403

    # 3. Manager creates Platinum Membership Plan (15% off + 2x points)
    plan_res = client.post(
        "/api/v1/memberships/plans",
        json={
            "name": "Lumiere Platinum Circle",
            "tierCode": "Platinum VIP",
            "description": "15% off all services + 2x loyalty points across all branches",
            "price": 1999.0,
            "durationDays": 365,
            "discountPercent": 15.0,
            "pointsMultiplier": 2.0,
            "perks": ["Priority Chair", "Complimentary Blowdry"],
            "allBranches": True,
        },
        headers=mgr_hdr,
    )
    assert plan_res.status_code == 200, plan_res.text
    plan = plan_res.json()
    assert plan["discountPercent"] == 15.0

    # 4. Enroll customer into Platinum plan -> updates vipTier + card number + invoice
    enroll_res = client.post(
        "/api/v1/memberships/enroll",
        json={
            "customerId": env["cust"].id,
            "planId": plan["id"],
            "paymentMethod": "UPI",
            "branchId": env["branch"].id,
        },
        headers=rec_hdr,
    )
    assert enroll_res.status_code == 200, enroll_res.text
    enroll_data = enroll_res.json()
    assert enroll_data["customer"]["vipTier"] == "Platinum VIP"
    card_num = enroll_data["customer"]["loyaltyCardNumber"]
    assert card_num.startswith("RVX-")
    assert enroll_data["invoice"]["grandTotal"] == 1999.0

    # 5. Checkout service for enrolled member -> automatically applies 15% membership discount & 2x points!
    pos_res = client.post(
        "/api/v1/invoices",
        json={
            "branchId": env["branch"].id,
            "customerId": env["cust"].id,
            "paymentMethod": "CASH",
            "items": [
                {"id": env["srv2"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
        },
        headers=rec_hdr,
    )
    assert pos_res.status_code == 200, pos_res.text
    inv = pos_res.json()
    # 2000 * 15% = 300 discount -> 1700 grand total; 10% earn rate * 2x multiplier = 340 pts
    assert inv["discountAmount"] == 300.0
    assert inv["membershipDiscountPercent"] == 15.0
    assert inv["grandTotal"] == 1700.0
    assert inv["pointsEarned"] == 340

    # 6. Digital Loyalty Card & Stamp progress + Manual bonus + Public masked card
    card_res = client.get(f"/api/v1/loyalty/customers/{env['cust'].id}/card", headers=mgr_hdr)
    assert card_res.status_code == 200
    card = card_res.json()
    assert card["cardNumber"] == card_num
    assert card["pointsBalance"] == 200 + 340
    assert card["stampsCount"] == 1
    assert len(card["transactions"]) >= 1

    # Lookup by card number works
    lk_res = client.get(f"/api/v1/loyalty/lookup?code={card_num}", headers=rec_hdr)
    assert lk_res.status_code == 200
    assert lk_res.json()["customerId"] == env["cust"].id

    # Award 1 stamp & redeem 2-stamp reward
    adj_res = client.post(
        f"/api/v1/loyalty/customers/{env['cust'].id}/adjust",
        json={"pointsDelta": 50, "stampsDelta": 1, "reason": "Birthday treat"},
        headers=mgr_hdr,
    )
    assert adj_res.status_code == 200
    assert adj_res.json()["stampsCount"] == 2
    assert adj_res.json()["rewardsAvailable"] == 1

    redeem_stamp = client.post(
        f"/api/v1/loyalty/customers/{env['cust'].id}/redeem-stamp",
        json={"notes": "Claimed free hair spa"},
        headers=rec_hdr,
    )
    assert redeem_stamp.status_code == 200
    assert redeem_stamp.json()["stampsCount"] == 0

    # Public card endpoint masks phone & omits sensitive email/notes
    pub_card = client.get(f"/api/v1/public/salons/{env['salon_a'].slug}/loyalty-card/{card_num}")
    assert pub_card.status_code == 200
    pub_json = pub_card.json()
    assert pub_json["maskedPhone"] == "******9999"
    assert "email" not in pub_json

    # 7. Bootstrap includes plans, loyaltyConfig, and activeMemberships
    boot = client.get(f"/api/v1/bootstrap?branch_id={env['branch'].id}", headers=mgr_hdr).json()
    assert len(boot["membershipPlans"]) == 1
    assert boot["loyaltyConfig"]["cardTitle"] == "Lumiere Royal Card"
    assert len(boot["activeMemberships"]) == 1

    # 8. Cancel membership restores tier
    cancel_res = client.post(
        f"/api/v1/memberships/{enroll_data['membership']['id']}/cancel",
        headers=mgr_hdr,
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["customer"]["vipTier"] == "Standard"


def test_staff_payroll_attendance_role_and_rbac(client: TestClient, db_session, seed_test_data):
    env = _seed_ops_env(db_session, seed_test_data)
    mgr_hdr = _auth(env["token_mgr_a"])
    stf_hdr = _auth(env["token_staff"])
    rec_hdr = _auth(env["token_rec_a"])

    today_month = datetime.utcnow().strftime("%Y-%m")
    today_date = datetime.utcnow().strftime("%Y-%m-%d")

    # 1. Manager edits staff: change phone, baseSalary, salaryType, and switch systemRole SALON_STAFF -> SALON_RECEPTIONIST -> SALON_STAFF
    upd_stf = client.put(
        f"/api/v1/staff/{env['stf1'].id}",
        json={
            "phone": "+919800055555",
            "baseSalary": 18000.0,
            "salaryType": "base_plus_commission",
            "payoutUpi": "kiran@oksbi",
            "systemRole": "SALON_RECEPTIONIST",
        },
        headers=mgr_hdr,
    )
    assert upd_stf.status_code == 200, upd_stf.text
    assert upd_stf.json()["baseSalary"] == 18000.0
    assert upd_stf.json()["systemRole"] == "SALON_RECEPTIONIST"

    db_session.refresh(env["stf_user"])
    assert env["stf_user"].role == "SALON_RECEPTIONIST"

    # Switch back to SALON_STAFF
    upd_back = client.put(
        f"/api/v1/staff/{env['stf1'].id}",
        json={"systemRole": "SALON_STAFF"},
        headers=mgr_hdr,
    )
    assert upd_back.status_code == 200
    db_session.refresh(env["stf_user"])
    assert env["stf_user"].role == "SALON_STAFF"

    # Non-manager /staff response MUST strip salary/payoutUpi/commissionRate
    rec_staff_list = client.get("/api/v1/staff", headers=rec_hdr).json()
    assert len(rec_staff_list) >= 1
    assert "baseSalary" not in rec_staff_list[0]
    assert "payoutUpi" not in rec_staff_list[0]
    assert "commissionRate" not in rec_staff_list[0]

    # 2. Record sales & tip via invoice + mark attendance
    inv_res = client.post(
        "/api/v1/invoices",
        json={
            "branchId": env["branch"].id,
            "customerId": env["cust"].id,
            "paymentMethod": "CASH",
            "tipAmount": 150.0,
            "items": [
                {"id": env["srv2"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id, "staffName": env["stf1"].name},
            ],
        },
        headers=mgr_hdr,
    )
    assert inv_res.status_code == 200

    att_res = client.post(
        "/api/v1/payroll/attendance",
        json={"staffId": env["stf1"].id, "workDate": today_date, "status": "present", "hoursWorked": 9.0},
        headers=mgr_hdr,
    )
    assert att_res.status_code == 200, att_res.text

    # Receptionist & Staff blocked from manager payroll endpoints (403)
    assert client.get("/api/v1/payroll/summary", headers=rec_hdr).status_code == 403
    assert client.get("/api/v1/payroll/summary", headers=stf_hdr).status_code == 403

    # Staff can only see their own summary via /payroll/my-summary
    my_sum = client.get(f"/api/v1/payroll/my-summary?month={today_month}", headers=stf_hdr)
    assert my_sum.status_code == 200
    assert len(my_sum.json()["staffPayroll"]) == 1

    # 3. Manager Payroll Summary verifies base + 20% commission on 2000 = 400 + 150 tip = 18550
    pay_sum = client.get(f"/api/v1/payroll/summary?month={today_month}&branch_id={env['branch'].id}", headers=mgr_hdr)
    assert pay_sum.status_code == 200, pay_sum.text
    row = pay_sum.json()["staffPayroll"][0]
    assert row["salesRevenue"] == 2000.0
    assert row["commissionEarned"] == 400.0
    assert row["baseSalaryEarned"] == 18000.0
    assert row["tipsEarned"] == 150.0
    assert row["netPayable"] == 18550.0

    # 4. Settle Payroll Payout -> records ExpenseModel & updates balanceDue
    payout_res = client.post(
        "/api/v1/payroll/payouts",
        json={
            "staffId": env["stf1"].id,
            "periodMonth": today_month,
            "bonusAmount": 500.0,
            "deductionAmount": 50.0,
            "paymentMethod": "Bank Transfer",
            "paymentReference": "NEFT-99881",
            "status": "paid",
        },
        headers=mgr_hdr,
    )
    assert payout_res.status_code == 200, payout_res.text
    payout = payout_res.json()
    assert payout["paidAmount"] == 19000.0
    assert payout["expenseId"] is not None

    exp = db_session.query(ExpenseModel).filter(ExpenseModel.id == payout["expenseId"]).first()
    assert exp is not None
    assert exp.category == "Staff Payroll"
    assert exp.amount == 19000.0

    # Verify balanceDue is now 0
    pay_sum2 = client.get(f"/api/v1/payroll/summary?month={today_month}", headers=mgr_hdr).json()
    assert pay_sum2["staffPayroll"][0]["balanceDue"] == 0.0
    assert pay_sum2["staffPayroll"][0]["payoutStatus"] == "settled"
