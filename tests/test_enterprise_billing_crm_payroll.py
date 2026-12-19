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

    # Old JWT MUST be revoked (401) after role changes bumped token_version
    assert client.get("/api/v1/payroll/summary", headers=stf_hdr).status_code == 401
    from app.core.security import create_access_token
    fresh_stf_tok = create_access_token({
        "sub": env["stf_user"].id,
        "email": env["stf_user"].email,
        "salon_id": env["salon_a"].id,
        "role": env["stf_user"].role,
        "tv": env["stf_user"].token_version,
    })
    stf_hdr = _auth(fresh_stf_tok)

    # Receptionist & Staff (with valid fresh JWT) blocked from manager payroll endpoints (403)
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


def test_audit_security_and_integrity_regressions(client: TestClient, db_session, seed_test_data):
    from datetime import timedelta
    from app.core.models import (
        FeedbackModel,
        LoyaltyConfigModel,
        MembershipPlanModel,
        CustomerMembershipModel,
        WalletTransactionModel,
        StaffAttendanceLogModel,
    )
    env = _seed_ops_env(db_session, seed_test_data)
    mgr_hdr = _auth(env["token_mgr_a"])
    rec_hdr = _auth(env["token_rec_a"])

    # 1. update_branch / update_service / update_inventory with phone do not raise NameError
    assert client.put(
        f"/api/v1/branches/{env['branch'].id}",
        json={"phone": "+919000011122"},
        headers=mgr_hdr,
    ).status_code == 200
    assert client.put(
        f"/api/v1/services/{env['srv1'].id}",
        json={"phone": "+919000011122"},
        headers=mgr_hdr,
    ).status_code == 200
    assert client.put(
        f"/api/v1/inventory/{env['prod1'].id}",
        json={"phone": "+919000011122"},
        headers=mgr_hdr,
    ).status_code == 200

    # 2. Receptionist cannot mint loyaltyPoints / totalVisits / totalSpend on POST /customers
    mint_res = client.post(
        "/api/v1/customers",
        json={
            "name": "Mint Test",
            "phone": "+919777766655",
            "loyaltyPoints": 999999,
            "totalVisits": 500,
            "totalSpend": 500000,
        },
        headers=rec_hdr,
    )
    assert mint_res.status_code == 200, mint_res.text
    minted = mint_res.json()
    assert minted["loyaltyPoints"] == 50
    assert minted["totalVisits"] == 0
    assert minted["totalSpend"] == 0.0

    # 3. custom_* ad-hoc POS service accepted on create_invoice, while arbitrary fake item on edit_invoice rejected
    custom_inv_res = client.post(
        "/api/v1/invoices",
        json={
            "customerId": env["cust"].id,
            "branchId": env["branch"].id,
            "items": [
                {"id": "custom_bridal_drape", "name": "Bridal Draping", "type": "service", "price": 750.0, "quantity": 1, "staffId": env["stf1"].id},
            ],
            "paymentMethod": "CASH",
            "status": "paid",
        },
        headers=mgr_hdr,
    )
    assert custom_inv_res.status_code == 200, custom_inv_res.text
    custom_inv = custom_inv_res.json()
    assert custom_inv["grandTotal"] == 750.0

    tamper_srv = client.put(
        f"/api/v1/invoices/{custom_inv['id']}",
        json={
            "items": [{"id": "srv_fake_999", "name": "Fake Service", "type": "service", "price": 1.0, "quantity": 1}],
            "reason": "Tamper test",
        },
        headers=mgr_hdr,
    )
    assert tamper_srv.status_code == 404

    tamper_mem = client.put(
        f"/api/v1/invoices/{custom_inv['id']}",
        json={
            "items": [{"id": "mem_fake_1", "name": "Membership Hack", "type": "membership", "price": 0.0, "quantity": 1}],
            "reason": "Mem tamper",
        },
        headers=mgr_hdr,
    )
    assert tamper_mem.status_code == 400

    # 4. confirm_invoice_payment enforces WALLET atomic debit & SPLIT validation
    pend_wallet = client.post(
        "/api/v1/invoices",
        json={
            "customerId": env["cust"].id,
            "branchId": env["branch"].id,
            "items": [{"id": env["srv1"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id}],
            "paymentMethod": "WALLET",
            "status": "pending",
        },
        headers=rec_hdr,
    )
    assert pend_wallet.status_code == 200, pend_wallet.text
    pw_id = pend_wallet.json()["id"]
    bal_before_confirm = env["cust"].wallet_balance
    db_session.refresh(env["cust"])
    bal_before_confirm = env["cust"].wallet_balance

    conf_w = client.post(
        f"/api/v1/invoices/{pw_id}/payments/confirm",
        json={"paymentMethod": "WALLET"},
        headers=rec_hdr,
    )
    assert conf_w.status_code == 200, conf_w.text
    db_session.refresh(env["cust"])
    assert env["cust"].wallet_balance == bal_before_confirm - 1000.0
    w_txn = db_session.query(WalletTransactionModel).filter(WalletTransactionModel.invoice_id == pw_id).first()
    assert w_txn is not None

    pend_split = client.post(
        "/api/v1/invoices",
        json={
            "customerId": env["cust"].id,
            "branchId": env["branch"].id,
            "items": [{"id": env["srv1"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id}],
            "paymentMethod": "SPLIT",
            "paymentBreakdown": {"cash": 600, "wallet": 400},
            "status": "pending",
        },
        headers=rec_hdr,
    )
    assert pend_split.status_code == 200
    bad_split = client.post(
        f"/api/v1/invoices/{pend_split.json()['id']}/payments/confirm",
        json={"paymentMethod": "SPLIT", "paymentBreakdown": {"cash": 100, "wallet": 100}},
        headers=rec_hdr,
    )
    assert bad_split.status_code == 400

    # 5. Membership enrollment: inactive rejected, non-manager price locked, wallet debited, full refund cancels membership
    inactive_plan = MembershipPlanModel(
        id="mpn_inactive",
        salon_id=env["salon_a"].id,
        name="Old Plan",
        tier_code="Old",
        price=999.0,
        duration_days=30,
        discount_percent=5.0,
        is_active=False,
    )
    active_plan = MembershipPlanModel(
        id="mpn_active_w",
        salon_id=env["salon_a"].id,
        name="Platinum Club",
        tier_code="Platinum",
        price=500.0,
        duration_days=180,
        discount_percent=15.0,
        is_active=True,
    )
    db_session.add_all([inactive_plan, active_plan])
    db_session.commit()

    assert client.post(
        "/api/v1/memberships/enroll",
        json={"customerId": env["cust"].id, "planId": inactive_plan.id, "paymentMethod": "CASH"},
        headers=rec_hdr,
    ).status_code == 400

    bal_pre_mem = env["cust"].wallet_balance
    enroll_res = client.post(
        "/api/v1/memberships/enroll",
        json={
            "customerId": env["cust"].id,
            "planId": active_plan.id,
            "amountPaid": 0.0,  # Attempted override by receptionist
            "recordInvoice": False,  # Attempted suppression
            "paymentMethod": "WALLET",
        },
        headers=rec_hdr,
    )
    assert enroll_res.status_code == 200, enroll_res.text
    enr = enroll_res.json()
    assert enr["membership"]["amountPaid"] == 500.0
    assert "invoice" in enr
    db_session.refresh(env["cust"])
    assert env["cust"].wallet_balance == bal_pre_mem - 500.0

    # Full refund of RVX-MEM invoice cancels membership
    mem_ref = client.post(
        f"/api/v1/invoices/{enr['invoice']['id']}/refund",
        json={"reason": "Customer cancelled membership"},
        headers=mgr_hdr,
    )
    assert mem_ref.status_code == 200
    db_session.refresh(env["cust"])
    assert env["cust"].vip_tier == "Standard"
    cm_row = db_session.query(CustomerMembershipModel).filter(CustomerMembershipModel.id == enr["membership"]["id"]).first()
    assert cm_row.status == "cancelled"

    # 6. Public loyalty card rejects phone enumeration, accepts opaque card number
    card_num = env["cust"].loyalty_card_number
    assert card_num and card_num.startswith("RVX-")
    pub_phone = client.get(f"/api/v1/public/salons/{env['salon_a'].slug}/loyalty-card/{env['cust'].phone}")
    assert pub_phone.status_code == 404
    pub_card = client.get(f"/api/v1/public/salons/{env['salon_a'].slug.upper()}/loyalty-card/{card_num}")
    assert pub_card.status_code == 200
    assert pub_card.json()["cardNumber"] == card_num

    # 7. Loyalty config rules enforced on create_invoice, edit_invoice, and redeem-stamp
    db_session.add(LoyaltyConfigModel(
        id="lcfg_strict",
        salon_id=env["salon_a"].id,
        is_enabled=True,
        min_redeem_points=100,
        max_redeem_percent=20.0,
        stamp_target=2,
        point_value_inr=1.0,
    ))
    db_session.commit()
    assert client.post(
        "/api/v1/invoices",
        json={
            "customerId": env["cust"].id,
            "branchId": env["branch"].id,
            "items": [{"id": env["srv1"].id, "type": "service", "quantity": 1, "staffId": env["stf1"].id}],
            "loyaltyPointsRedeemed": 50,
            "paymentMethod": "CASH",
        },
        headers=mgr_hdr,
    ).status_code == 400

    # Disable loyalty -> redeem-stamp blocked
    db_session.query(LoyaltyConfigModel).filter(LoyaltyConfigModel.salon_id == env["salon_a"].id).update({"is_enabled": False})
    db_session.commit()
    env["cust"].loyalty_stamps = 5
    db_session.commit()
    assert client.post(
        f"/api/v1/loyalty/customers/{env['cust'].id}/redeem-stamp",
        headers=mgr_hdr,
    ).status_code == 400

    # 8. toggle-clock preserves manager-marked absent
    ist_today = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    assert client.post(
        "/api/v1/payroll/attendance",
        json={"staffId": env["stf1"].id, "workDate": ist_today, "status": "absent", "hoursWorked": 0},
        headers=mgr_hdr,
    ).status_code == 200
    assert client.post(f"/api/v1/staff/{env['stf1'].id}/toggle-clock", headers=mgr_hdr).status_code == 200
    att_check = db_session.query(StaffAttendanceLogModel).filter(
        StaffAttendanceLogModel.staff_id == env["stf1"].id,
        StaffAttendanceLogModel.work_date == ist_today,
    ).first()
    assert att_check.status == "absent"

    # 9. Staff validation: invalid systemRole rejected (400)
    bad_role = client.put(
        f"/api/v1/staff/{env['stf1'].id}",
        json={"systemRole": "OWNER"},
        headers=mgr_hdr,
    )
    assert bad_role.status_code == 400

    # 10. Payroll validation: bad month -> 400; cancel payout removes linked expense
    assert client.get("/api/v1/payroll/summary?month=bad-month", headers=mgr_hdr).status_code == 400
    cur_m = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m")
    draft_pay = client.post(
        "/api/v1/payroll/payouts",
        json={"staffId": env["stf1"].id, "periodMonth": cur_m, "bonusAmount": 100.0, "status": "draft", "paidAmount": 0},
        headers=mgr_hdr,
    )
    assert draft_pay.status_code == 200
    my_sum = client.get(f"/api/v1/payroll/my-summary?month={cur_m}", headers=rec_hdr)
    assert my_sum.status_code == 200
    assert "totals" in my_sum.json()

    paid_pay = client.post(
        "/api/v1/payroll/payouts",
        json={"staffId": env["stf1"].id, "periodMonth": cur_m, "bonusAmount": 200.0, "paidAmount": 100.0, "status": "paid"},
        headers=mgr_hdr,
    )
    assert paid_pay.status_code == 200, paid_pay.text
    exp_id = paid_pay.json()["expenseId"]
    assert exp_id is not None
    upd_cancel = client.put(
        f"/api/v1/payroll/payouts/{paid_pay.json()['id']}",
        json={"status": "cancelled"},
        headers=mgr_hdr,
    )
    assert upd_cancel.status_code == 200
    assert db_session.query(ExpenseModel).filter(ExpenseModel.id == exp_id).first() is None

    # 11. reports/summary?branch_id=... with FeedbackModel & partially_refunded does NOT crash or double-subtract
    db_session.add(FeedbackModel(
        id="fb_branch_1",
        salon_id=env["salon_a"].id,
        customer_name=env["cust"].name,
        customer_phone=env["cust"].phone,
        staff_name=env["stf1"].name,
        rating=5,
        comment="Great!",
    ))
    env["stf1"].commission_rate = 0.0
    db_session.commit()

    # Partial refund on custom_inv (750 -> refund 250)
    pr_res = client.post(
        f"/api/v1/invoices/{custom_inv['id']}/refund",
        json={"amount": 250.0, "reason": "Partial adjustment"},
        headers=mgr_hdr,
    )
    assert pr_res.status_code == 200

    rep = client.get(f"/api/v1/reports/summary?range=month&branch_id={env['branch'].id}", headers=mgr_hdr)
    assert rep.status_code == 200, rep.text
    rep_data = rep.json()
    stf_row = next(s for s in rep_data["staffPerformance"] if s["staffId"] == env["stf1"].id)
    assert stf_row["commissionRate"] == 0.0
    assert stf_row["commissionEarned"] == 0.0
    assert rep_data["metrics"]["netRevenue"] == round(rep_data["metrics"]["grossRevenue"] - rep_data["metrics"]["refundsTotal"], 2)

    # 12. OpenAPI schema has no duplicate upload_salon_media_file warning
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client.app.openapi_schema = None
        client.get("/openapi.json")
        dup_warns = [w for w in caught if "Duplicate Operation ID" in str(w.message)]
        assert len(dup_warns) == 0, [str(w.message) for w in dup_warns]
