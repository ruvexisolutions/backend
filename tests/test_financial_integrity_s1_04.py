"""S1-04 Financial Integrity & POS Security Tests."""

from datetime import datetime, timedelta
import hashlib
import hmac
import json
import pytest

from app.core.models import (
    BranchModel,
    CashRegisterShiftModel,
    CustomerModel,
    InventoryLedgerModel,
    InventoryModel,
    InvoiceModel,
    PaymentModel,
    RefundModel,
    ServiceModel,
    StaffModel,
    UserModel,
    WalletTransactionModel,
)
from app.core.security import create_access_token, hash_password


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def fin_env(db_session, seed_test_data):
    salon_a = seed_test_data["salon_a"]
    salon_b = seed_test_data["salon_b"]

    br_a1 = BranchModel(id="brn_s104_a1", salon_id=salon_a.id, name="Bandra Main")
    br_a2 = BranchModel(id="brn_s104_a2", salon_id=salon_a.id, name="Juhu Studio")
    db_session.add_all([br_a1, br_a2])
    db_session.flush()

    rec_a1 = UserModel(
        id="usr_s104_rec_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Receptionist A1",
        email="rec.s104.a1@lumiere.com",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
    )
    db_session.add(rec_a1)

    srv_hair = ServiceModel(
        id="srv_s104_hair",
        salon_id=salon_a.id,
        name="Signature Haircut",
        price=1000.0,
    )
    srv_b = ServiceModel(
        id="srv_s104_b",
        salon_id=salon_b.id,
        name="Salon B Service",
        price=2500.0,
    )
    prod_serum = InventoryModel(
        id="inv_s104_serum",
        salon_id=salon_a.id,
        name="Argan Serum",
        sku="SKU-S104-SERUM",
        current_stock=5,
        cost_price=300.0,
        selling_price=600.0,
        retail_price=600.0,
    )
    prod_b = InventoryModel(
        id="inv_s104_b",
        salon_id=salon_b.id,
        name="Salon B Mask",
        sku="SKU-S104-B",
        current_stock=10,
        selling_price=800.0,
        retail_price=800.0,
    )
    cust_a1 = CustomerModel(
        id="cst_s104_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Tara Sutaria",
        phone="+919820010001",
        wallet_balance=1200.0,
        loyalty_points=100,
    )
    cust_b = CustomerModel(
        id="cst_s104_b",
        salon_id=salon_b.id,
        name="Salon B Client",
        phone="+919820020002",
        wallet_balance=5000.0,
    )
    staff_a1 = StaffModel(
        id="stf_s104_a1",
        salon_id=salon_a.id,
        branch_id=br_a1.id,
        name="Meera Stylist",
        phone="+919820030001",
        email="meera@lumiere.com",
        role="Senior Stylist",
        commission_rate=10.0,
    )
    db_session.add_all([srv_hair, srv_b, prod_serum, prod_b, cust_a1, cust_b, staff_a1])
    db_session.commit()

    return {
        "br_a1": br_a1,
        "br_a2": br_a2,
        "rec_a1": rec_a1,
        "tok_rec_a1": create_access_token({
            "sub": rec_a1.id,
            "email": rec_a1.email,
            "role": rec_a1.role,
            "salon_id": salon_a.id,
            "tv": getattr(rec_a1, "token_version", 1),
        }),
        "tok_mgr_a": seed_test_data["token_mgr_a"],
        "tok_mgr_b": seed_test_data["token_mgr_b"],
        "srv_hair": srv_hair,
        "srv_b": srv_b,
        "prod_serum": prod_serum,
        "prod_b": prod_b,
        "cust_a1": cust_a1,
        "cust_b": cust_b,
        "staff_a1": staff_a1,
    }


def test_1_to_8_server_authoritative_pricing_gst_and_discounts(client, fin_env):
    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])

    # 1, 2, 3, 7, 8: Client injects fake subtotal, grandTotal, taxPercent, service price & product price
    res = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [
                {"id": fin_env["srv_hair"].id, "type": "service", "price": 1.0, "quantity": 1},
                {"id": fin_env["prod_serum"].id, "type": "product", "price": 2.0, "quantity": 2},
            ],
            "subtotal": 5.0,
            "taxPercent": 18.0,
            "taxAmount": 999.0,
            "grandTotal": 5.0,
            "paymentMethod": "CASH",
            "amountReceived": 2200.0,
        },
    )
    assert res.status_code == 200
    inv = res.json()
    # Authoritative: 1000*1 + 600*2 = 2200.00; GST preserved at 0.0
    assert inv["subtotal"] == 2200.0
    assert inv["taxPercent"] == 0.0
    assert inv["taxAmount"] == 0.0
    assert inv["grandTotal"] == 2200.0

    # Fake / uncatalogued service ID or product ID rejected
    fake_srv = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": "srv_injected_fake", "name": "Free Haircut", "type": "service", "price": 1.0, "quantity": 1}],
            "paymentMethod": "CASH",
        },
    )
    assert fake_srv.status_code == 404

    # 4. Authorized receptionist & manager discounts computed server-side; client override flags ignored
    rec_disc = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "discountPercent": 10.0,
            "discountAmount": 999.0,  # ignored when discountPercent > 0
            "paymentMethod": "CASH",
        },
    )
    assert rec_disc.status_code == 200
    assert rec_disc.json()["discountAmount"] == 100.0
    assert rec_disc.json()["grandTotal"] == 900.0

    # Unauthenticated discount request rejected
    unauth_disc = client.post(
        "/api/v1/invoices",
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "discountPercent": 50.0,
            "paymentMethod": "CASH",
        },
    )
    assert unauth_disc.status_code == 401

    # 5. Negative discount rejected
    neg_disc = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "discountAmount": -100.0,
            "paymentMethod": "CASH",
        },
    )
    assert neg_disc.status_code == 400

    # 6. Excessive discount (> subtotal or > 100%) rejected
    exc_disc = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "discountAmount": 1500.0,
            "paymentMethod": "CASH",
        },
    )
    assert exc_disc.status_code == 400


def test_9_to_11_inventory_stock_oversell_and_invoice_idempotency(client, db_session, fin_env):
    hdr_rec = _h(fin_env["tok_rec_a1"])
    prod = fin_env["prod_serum"]  # stock = 5

    # 9. Insufficient inventory prevents sale
    too_many = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": prod.id, "type": "product", "quantity": 10}],
            "paymentMethod": "CASH",
        },
    )
    assert too_many.status_code == 400
    db_session.refresh(prod)
    assert prod.current_stock == 5

    # 10 & 11. Duplicate invoice request with same Idempotency-Key does not double-charge or double-deduct
    idem_headers = {**hdr_rec, "Idempotency-Key": "idem-inv-s104-001"}
    payload = {
        "customerId": fin_env["cust_a1"].id,
        "items": [{"id": prod.id, "type": "product", "quantity": 3}],
        "paymentMethod": "CASH",
        "amountReceived": 1800.0,
    }
    r1 = client.post("/api/v1/invoices", headers=idem_headers, json=payload)
    r2 = client.post("/api/v1/invoices", headers=idem_headers, json=payload)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]

    db_session.refresh(prod)
    assert prod.current_stock == 2  # Deducted once (5 -> 2), not twice

    # Second sale for 3 when only 2 remain fails cleanly (prevents overselling)
    oversell = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": prod.id, "type": "product", "quantity": 3}],
            "paymentMethod": "CASH",
        },
    )
    assert oversell.status_code == 400
    db_session.refresh(prod)
    assert prod.current_stock == 2


def test_12_to_15_wallet_balance_atomicity_and_idempotency(client, db_session, fin_env):
    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])
    cust = fin_env["cust_a1"]  # wallet = 1200.0

    # 15. Idempotent wallet top-up prevents duplicate credits
    topup_hdr = {**hdr_mgr, "Idempotency-Key": "idem-topup-001"}
    t1 = client.post(f"/api/v1/customers/{cust.id}/wallet", headers=topup_hdr, json={"amount": 300.0})
    t2 = client.post(f"/api/v1/customers/{cust.id}/wallet", headers=topup_hdr, json={"amount": 300.0})
    assert t1.status_code == 200
    assert t2.status_code == 200
    db_session.refresh(cust)
    assert cust.wallet_balance == 1500.0  # Credited once

    # 12 & 13. Wallet debit validates available balance & cannot go negative
    over_wallet = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 2}],  # 2000 > 1500
            "paymentMethod": "WALLET",
        },
    )
    assert over_wallet.status_code == 400
    db_session.refresh(cust)
    assert cust.wallet_balance == 1500.0

    # 14. First debit 1000 succeeds; second debit 1000 fails (500 left, cannot go negative)
    ok_wallet = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "WALLET",
        },
    )
    assert ok_wallet.status_code == 200
    db_session.refresh(cust)
    assert cust.wallet_balance == 500.0

    txns = db_session.query(WalletTransactionModel).filter(WalletTransactionModel.customer_id == cust.id).all()
    assert len(txns) == 2
    assert {t.txn_type for t in txns} == {"topup", "debit"}

    second_wallet = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "WALLET",
        },
    )
    assert second_wallet.status_code == 400
    db_session.refresh(cust)
    assert cust.wallet_balance == 500.0


def test_16_to_19_payment_confirmation_and_overpayment_protection(client, fin_env):
    hdr_rec = _h(fin_env["tok_rec_a1"])

    # Create pending invoice (1000.00)
    pend = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "status": "pending",
            "paymentMethod": "UPI",
        },
    )
    assert pend.status_code == 200
    inv_id = pend.json()["id"]
    assert pend.json()["status"] == "pending"

    # 18. Frontend cannot mark unpaid invoice as paid via fake Razorpay signature
    fake_verify = client.post(
        "/api/v1/payments/verify",
        headers=hdr_rec,
        json={
            "razorpay_order_id": "order_fake",
            "razorpay_payment_id": "pay_fake",
            "razorpay_signature": "bad_sig",
            "invoice_id": inv_id,
        },
    )
    assert fake_verify.status_code == 400
    assert client.get(f"/api/v1/invoices/{inv_id}", headers=hdr_rec).json()["status"] == "pending"

    # 16. UPI confirmation requires explicitVerification=True
    unverified_upi = client.post(
        f"/api/v1/invoices/{inv_id}/payments/confirm",
        headers=hdr_rec,
        json={"paymentMethod": "UPI", "explicitVerification": False},
    )
    assert unverified_upi.status_code == 400

    # 19. Overpayment on non-cash UPI is rejected
    overpay_upi = client.post(
        f"/api/v1/invoices/{inv_id}/payments/confirm",
        headers=hdr_rec,
        json={
            "paymentMethod": "UPI",
            "explicitVerification": True,
            "amountReceived": 1500.0,
        },
    )
    assert overpay_upi.status_code == 400

    # Valid UPI confirmation succeeds
    ok_upi = client.post(
        f"/api/v1/invoices/{inv_id}/payments/confirm",
        headers=hdr_rec,
        json={
            "paymentMethod": "UPI",
            "explicitVerification": True,
            "transactionReference": "UTR-S104-998877",
        },
    )
    assert ok_upi.status_code == 200
    assert ok_upi.json()["invoice"]["status"] == "paid"

    # 17. Payment cannot be confirmed twice
    dup_confirm = client.post(
        f"/api/v1/invoices/{inv_id}/payments/confirm",
        headers=hdr_rec,
        json={"paymentMethod": "UPI", "explicitVerification": True},
    )
    assert dup_confirm.status_code == 400


def test_20_to_30_refund_accounting_register_reconciliation_and_metrics(client, db_session, seed_test_data, fin_env):
    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])
    salon_a = seed_test_data["salon_a"]
    cust = fin_env["cust_a1"]
    prod = fin_env["prod_serum"]
    staff = fin_env["staff_a1"]

    # 25. Seed a historical paid invoice from yesterday (before shift opens)
    hist_inv = InvoiceModel(
        id="inv_s104_historical",
        salon_id=salon_a.id,
        branch_id=fin_env["br_a1"].id,
        invoice_number="RVX-HIST-001",
        customer_id=cust.id,
        customer_name=cust.name,
        grand_total=9999.0,
        payment_method="CASH",
        status="paid",
        paid_at=datetime.utcnow() - timedelta(days=1),
    )
    db_session.add(hist_inv)
    db_session.commit()

    # Open a new shift for Branch A1 with float 2000
    open_res = client.post(
        "/api/v1/register/open",
        headers=hdr_rec,
        json={"openingFloat": 2000.0},
    )
    assert open_res.status_code == 200

    # Historical invoice must NOT inflate the newly opened shift
    cur_before = client.get("/api/v1/register/current", headers=hdr_rec).json()
    assert cur_before["shift"]["totalSales"] == 0.0
    assert cur_before["shift"]["cashSales"] == 0.0
    assert cur_before["shift"]["expectedCash"] == 2000.0

    # Create paid CASH invoice (service 1000 + product 600 = 1600) with staff attribution
    sale_cash = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "staffId": staff.id,
            "staffName": staff.name,
            "items": [
                {"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1, "staffId": staff.id, "staffName": staff.name},
                {"id": prod.id, "type": "product", "quantity": 1, "staffId": staff.id, "staffName": staff.name},
            ],
            "paymentMethod": "CASH",
            "amountReceived": 2000.0,
        },
    )
    assert sale_cash.status_code == 200
    cash_inv_id = sale_cash.json()["id"]

    # Create paid UPI invoice (1000)
    sale_upi = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "UPI",
            "transactionReference": "UTR-S104-SHIFT-1",
        },
    )
    assert sale_upi.status_code == 200

    # 26. Cash and UPI totals reconcile correctly
    cur_mid = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert cur_mid["cashSales"] == 1600.0
    assert cur_mid["upiSales"] == 1000.0
    assert cur_mid["totalSales"] == 2600.0
    assert cur_mid["expectedCash"] == 3600.0

    # 28 & 30. Customer & staff metrics updated
    db_session.refresh(cust)
    db_session.refresh(prod)
    db_session.refresh(staff)
    assert cust.total_visits == 2
    assert cust.total_spend == 2600.0
    assert prod.current_stock == 4
    assert staff.today_revenue == 1600.0
    assert staff.today_services_count == 1

    # 20. Refund exceeding refundable amount rejected
    over_refund = client.post(
        f"/api/v1/invoices/{cash_inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 5000.0},
    )
    assert over_refund.status_code == 400

    # Refund CASH invoice
    ok_refund = client.post(
        f"/api/v1/invoices/{cash_inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 1600.0, "reason": "Test full refund"},
    )
    assert ok_refund.status_code == 200
    assert ok_refund.json()["invoice"]["status"] == "refunded"

    # 21. Duplicate refund prevented
    dup_refund = client.post(
        f"/api/v1/invoices/{cash_inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 1600.0},
    )
    assert dup_refund.status_code == 400

    # 22, 24, 29, 30. Inventory restored, shift reconciled, customer & staff reversed
    db_session.refresh(cust)
    db_session.refresh(prod)
    db_session.refresh(staff)
    assert prod.current_stock == 5
    assert cust.total_visits == 1
    assert cust.total_spend == 1000.0
    assert staff.today_revenue == 0.0
    assert staff.today_services_count == 0

    cur_after_refund = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert cur_after_refund["cashSales"] == 0.0
    assert cur_after_refund["upiSales"] == 1000.0
    assert cur_after_refund["totalSales"] == 1000.0
    assert cur_after_refund["expectedCash"] == 2000.0

    # 23. Wallet payment refund credits wallet back & logs WalletTransactionModel
    w_inv = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "WALLET",
        },
    )
    assert w_inv.status_code == 200
    db_session.refresh(cust)
    assert cust.wallet_balance == 200.0
    assert client.post(
        f"/api/v1/invoices/{w_inv.json()['id']}/refund",
        headers=hdr_mgr,
        json={"amount": 1000.0},
    ).status_code == 200
    db_session.refresh(cust)
    assert cust.wallet_balance == 1200.0

    # 27. Shift closure cannot be duplicated
    close_1 = client.post("/api/v1/register/close", headers=hdr_rec, json={"countedCash": 2000.0})
    assert close_1.status_code == 200
    assert close_1.json()["shift"]["cashVariance"] == 0.0
    close_2 = client.post("/api/v1/register/close", headers=hdr_rec, json={"countedCash": 2000.0})
    assert close_2.status_code == 400


def test_31_to_33_cross_salon_cross_branch_and_legitimate_pos(client, fin_env):
    hdr_mgr_a = _h(fin_env["tok_mgr_a"])
    hdr_rec_a1 = _h(fin_env["tok_rec_a1"])

    # 31. Cross-salon financial operations rejected
    assert client.post(
        "/api/v1/invoices",
        headers=hdr_mgr_a,
        json={
            "customerId": fin_env["cust_b"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "CASH",
        },
    ).status_code == 404

    assert client.post(
        "/api/v1/invoices",
        headers=hdr_mgr_a,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["prod_b"].id, "type": "product", "quantity": 1}],
            "paymentMethod": "CASH",
        },
    ).status_code == 404

    # 32. Cross-branch financial operation rejected
    assert client.post(
        "/api/v1/invoices",
        headers=hdr_rec_a1,
        json={
            "branchId": fin_env["br_a2"].id,
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "CASH",
        },
    ).status_code == 403

    # 33. Legitimate POS split checkout (cash + wallet) works
    split_res = client.post(
        "/api/v1/invoices",
        headers=hdr_rec_a1,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "SPLIT",
            "paymentBreakdown": {"cash": 600.0, "wallet": 400.0},
        },
    )
    assert split_res.status_code == 200
    assert split_res.json()["status"] == "paid"
    assert split_res.json()["grandTotal"] == 1000.0


def test_34_to_37_razorpay_verification_and_webhook_integrity(client, db_session, seed_test_data, fin_env, monkeypatch):
    from app.services.razorpay_service import razorpay_service

    hdr_rec = _h(fin_env["tok_rec_a1"])
    hdr_mgr_b = _h(fin_env["tok_mgr_b"])
    salon_a = seed_test_data["salon_a"]

    # Create pending invoice (1000.00)
    pend = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "status": "pending",
            "paymentMethod": "UPI",
        },
    )
    assert pend.status_code == 200
    inv_id = pend.json()["id"]

    # 34. create-order uses authoritative invoice grandTotal, ignoring client amount
    ord_res = client.post(
        "/api/v1/payments/create-order",
        headers=hdr_rec,
        json={"invoice_id": inv_id, "amount": 1.0},
    )
    assert ord_res.status_code == 200
    assert ord_res.json()["amount"] == 1000.0

    secret = "rzp_test_secret_s104"
    wh_secret = "rzp_wh_secret_s104"
    monkeypatch.setattr(razorpay_service, "key_secret", secret)
    monkeypatch.setattr(razorpay_service, "webhook_secret", wh_secret)

    order_id = ord_res.json()["order_id"]
    pay_id = "pay_rzp_s104_001"
    sig = hmac.new(secret.encode(), f"{order_id}|{pay_id}".encode(), hashlib.sha256).hexdigest()

    # 35. Gateway validation rejects mismatched order_id, uncaptured status, wrong currency, wrong amount, wrong salon
    bad_cases = [
        {"order_id": "order_other", "status": "captured", "currency": "INR", "amount": 100000, "salon_id": salon_a.id, "invoice_id": inv_id},
        {"order_id": order_id, "status": "failed", "currency": "INR", "amount": 100000, "salon_id": salon_a.id, "invoice_id": inv_id},
        {"order_id": order_id, "status": "captured", "currency": "USD", "amount": 100000, "salon_id": salon_a.id, "invoice_id": inv_id},
        {"order_id": order_id, "status": "captured", "currency": "INR", "amount": 50000, "salon_id": salon_a.id, "invoice_id": inv_id},
        {"order_id": order_id, "status": "captured", "currency": "INR", "amount": 100000, "salon_id": seed_test_data["salon_b"].id, "invoice_id": inv_id},
    ]
    for case in bad_cases:
        monkeypatch.setattr(
            razorpay_service,
            "fetch_payment_and_order",
            lambda o, p, c=case: {
                "payment": {"id": p, "order_id": c["order_id"], "status": c["status"], "currency": c["currency"], "amount": c["amount"]},
                "order": {"id": o, "notes": {"salon_id": c["salon_id"], "invoice_id": c["invoice_id"]}},
            },
        )
        r = client.post(
            "/api/v1/payments/verify",
            headers=hdr_rec,
            json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig, "invoice_id": inv_id},
        )
        assert r.status_code in (400, 403)

    # Cross-salon verify rejected
    assert client.post(
        "/api/v1/payments/verify",
        headers=hdr_mgr_b,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig, "invoice_id": inv_id},
    ).status_code == 404

    # 36. Valid gateway verification settles invoice & creates PaymentModel atomically; duplicate blocked
    monkeypatch.setattr(
        razorpay_service,
        "fetch_payment_and_order",
        lambda o, p: {
            "payment": {"id": p, "order_id": o, "status": "captured", "currency": "INR", "amount": 100000},
            "order": {"id": o, "notes": {"salon_id": salon_a.id, "invoice_id": inv_id}},
        },
    )
    ok_res = client.post(
        "/api/v1/payments/verify",
        headers=hdr_rec,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig, "invoice_id": inv_id},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["invoice"]["status"] == "paid"
    assert ok_res.json()["payment"]["providerRefId"] == pay_id

    dup_verify = client.post(
        "/api/v1/payments/verify",
        headers=hdr_rec,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig, "invoice_id": inv_id},
    )
    assert dup_verify.status_code == 400

    # 37. Webhook settles pending invoice idempotently once
    pend2 = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": fin_env["cust_a1"].id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "status": "pending",
            "paymentMethod": "UPI",
        },
    ).json()
    wh_payload = json.dumps({
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_rzp_wh_001",
                    "order_id": "order_wh_001",
                    "status": "captured",
                    "currency": "INR",
                    "amount": 100000,
                    "notes": {"salon_id": salon_a.id, "invoice_id": pend2["id"]},
                }
            }
        },
    }).encode("utf-8")
    wh_sig = hmac.new(wh_secret.encode(), wh_payload, hashlib.sha256).hexdigest()

    wh_r1 = client.post("/api/v1/payments/webhook", content=wh_payload, headers={"X-Razorpay-Signature": wh_sig})
    wh_r2 = client.post("/api/v1/payments/webhook", content=wh_payload, headers={"X-Razorpay-Signature": wh_sig})
    assert wh_r1.status_code == 200
    assert wh_r2.status_code == 200
    assert db_session.query(PaymentModel).filter(
        PaymentModel.invoice_id == pend2["id"],
        PaymentModel.status == "completed",
    ).count() == 1


def test_38_to_41_partial_refunds_and_previous_shift_isolation(client, db_session, seed_test_data, fin_env):
    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])
    salon_a = seed_test_data["salon_a"]
    cust = fin_env["cust_a1"]  # wallet = 1200.0
    staff = fin_env["staff_a1"]

    # Previous shift closed with a historical paid CASH invoice (1000)
    prev_inv = InvoiceModel(
        id="inv_prev_shift_001",
        salon_id=salon_a.id,
        branch_id=fin_env["br_a1"].id,
        invoice_number="RVX-PREV-001",
        customer_id=cust.id,
        customer_name=cust.name,
        grand_total=1000.0,
        payment_method="CASH",
        status="paid",
        paid_at=datetime.utcnow() - timedelta(hours=4),
    )
    db_session.add(prev_inv)
    db_session.commit()

    # Open new shift with 2000 float and create a new 1000 CASH invoice + 1000 WALLET invoice
    assert client.post("/api/v1/register/open", headers=hdr_rec, json={"openingFloat": 2000.0}).status_code == 200
    cash_new = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "CASH",
            "amountReceived": 1000.0,
        },
    )
    assert cash_new.status_code == 200

    wallet_new = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "staffId": staff.id,
            "staffName": staff.name,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1, "staffId": staff.id, "staffName": staff.name}],
            "paymentMethod": "WALLET",
        },
    )
    assert wallet_new.status_code == 200
    w_inv_id = wallet_new.json()["id"]
    db_session.refresh(cust)
    assert cust.wallet_balance == 200.0

    # 38. Partial refund (400 of 1000) -> status 'partially_refunded', wallet +400, proportional staff reversal
    p1 = client.post(
        f"/api/v1/invoices/{w_inv_id}/refund",
        headers={**hdr_mgr, "Idempotency-Key": "idem-pref-1"},
        json={"amount": 400.0, "reason": "Partial service adjustment"},
    )
    assert p1.status_code == 200
    assert p1.json()["invoice"]["status"] == "partially_refunded"
    assert p1.json()["invoice"]["refundAmount"] == 400.0
    assert p1.json()["remainingRefundable"] == 600.0

    # 39. Idempotent replay of partial refund does not double-refund
    p1_replay = client.post(
        f"/api/v1/invoices/{w_inv_id}/refund",
        headers={**hdr_mgr, "Idempotency-Key": "idem-pref-1"},
        json={"amount": 400.0, "reason": "Partial service adjustment"},
    )
    assert p1_replay.status_code == 200
    assert p1_replay.json().get("idempotentReplay") is True

    db_session.refresh(cust)
    db_session.refresh(staff)
    assert cust.wallet_balance == 600.0
    assert staff.today_revenue == 600.0

    # 40. Repeated partial refund exceeding remaining 600 is rejected (400); valid 600 completes full refund
    over_rem = client.post(
        f"/api/v1/invoices/{w_inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 700.0},
    )
    assert over_rem.status_code == 400

    p2 = client.post(
        f"/api/v1/invoices/{w_inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 600.0, "reason": "Final refund"},
    )
    assert p2.status_code == 200
    assert p2.json()["invoice"]["status"] == "refunded"
    assert p2.json()["remainingRefundable"] == 0.0
    db_session.refresh(cust)
    db_session.refresh(staff)
    assert cust.wallet_balance == 1200.0
    assert staff.today_revenue == 0.0
    assert db_session.query(RefundModel).filter(RefundModel.invoice_id == w_inv_id).count() == 2

    # 41. Refunding an invoice from a PREVIOUS shift does NOT reduce current open shift's cashSales (still 1000)
    prev_ref = client.post(
        f"/api/v1/invoices/{prev_inv.id}/refund",
        headers=hdr_mgr,
        json={"amount": 1000.0, "reason": "Prior shift refund"},
    )
    assert prev_ref.status_code == 200
    cur_shift = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert cur_shift["cashSales"] == 1000.0
    assert cur_shift["expectedCash"] == 3000.0


def test_42_to_47_refund_tender_allocation_and_loyalty_precision(client, db_session, seed_test_data, fin_env):
    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])
    cust = fin_env["cust_a1"]  # wallet = 1200.0, loyalty = 100
    staff = fin_env["staff_a1"]

    # Open shift with 2000 float
    assert client.post("/api/v1/register/open", headers=hdr_rec, json={"openingFloat": 2000.0}).status_code == 200

    # Invoice 1: 1000 total -> 800 Cash + 200 Wallet
    inv_cw = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "staffId": staff.id,
            "staffName": staff.name,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1, "staffId": staff.id, "staffName": staff.name}],
            "paymentMethod": "SPLIT",
            "paymentBreakdown": {"cash": 800.0, "wallet": 200.0},
        },
    )
    assert inv_cw.status_code == 200
    cw_id = inv_cw.json()["id"]
    db_session.refresh(cust)
    assert cust.wallet_balance == 1000.0  # 1200 - 200
    # 100 + int(1000 * 0.05) = 150 loyalty points
    assert cust.loyalty_points == 150

    # 42. Cash refund (400) against Cash(800)+Wallet(200) -> Cash=400, Wallet credit=0
    r_cash = client.post(
        f"/api/v1/invoices/{cw_id}/refund",
        headers={**hdr_mgr, "Idempotency-Key": "idem-tender-cash-1"},
        json={"amount": 400.0, "refundMethod": "cash", "reason": "Partial cash refund"},
    )
    assert r_cash.status_code == 200
    assert r_cash.json()["refund"]["tenderBreakdown"] == {"cash": 400.0}
    assert r_cash.json()["remainingByTender"] == {"cash": 400.0, "upi": 0.0, "razorpay": 0.0, "card": 0.0, "wallet": 200.0}
    db_session.refresh(cust)
    assert cust.wallet_balance == 1000.0  # Wallet untouched!

    shift_1 = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert shift_1["cashSales"] == 400.0
    assert shift_1["expectedCash"] == 2400.0

    # 43. Wallet refund (200) against remaining Cash(400)+Wallet(200) -> Wallet=200, Cash untouched
    r_wal = client.post(
        f"/api/v1/invoices/{cw_id}/refund",
        headers=hdr_mgr,
        json={"amount": 200.0, "refundMethod": "wallet", "reason": "Partial wallet refund"},
    )
    assert r_wal.status_code == 200
    assert r_wal.json()["refund"]["tenderBreakdown"] == {"wallet": 200.0}
    assert r_wal.json()["remainingByTender"] == {"cash": 400.0, "upi": 0.0, "razorpay": 0.0, "card": 0.0, "wallet": 0.0}
    db_session.refresh(cust)
    assert cust.wallet_balance == 1200.0  # Wallet credited +200

    shift_2 = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert shift_2["cashSales"] == 400.0  # Physical cash untouched by wallet refund
    assert shift_2["expectedCash"] == 2400.0

    # 44. Repeated refund exceeding one tender's remaining balance (500 cash > 400 remaining cash) rejected
    over_tender = client.post(
        f"/api/v1/invoices/{cw_id}/refund",
        headers=hdr_mgr,
        json={"amount": 400.0, "refundMethod": "wallet"},  # 0 wallet remaining!
    )
    assert over_tender.status_code == 400

    # 45. Duplicate refund request with same Idempotency-Key replays without double-refund
    dup_cash = client.post(
        f"/api/v1/invoices/{cw_id}/refund",
        headers={**hdr_mgr, "Idempotency-Key": "idem-tender-cash-1"},
        json={"amount": 400.0, "refundMethod": "cash"},
    )
    assert dup_cash.status_code == 200
    assert dup_cash.json().get("idempotentReplay") is True

    # Finish remaining 400 cash refund -> full refund, exact loyalty reversal (150 -> 100)
    r_cash_final = client.post(
        f"/api/v1/invoices/{cw_id}/refund",
        headers=hdr_mgr,
        json={"amount": 400.0, "refundMethod": "cash"},
    )
    assert r_cash_final.status_code == 200
    assert r_cash_final.json()["invoice"]["status"] == "refunded"
    db_session.refresh(cust)
    assert cust.loyalty_points == 100  # Exact 50 points reversed across 3 partial refunds!

    # 46. UPI + Wallet split checkout & UPI-only refund (cash register unaffected)
    inv_uw = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "paymentMethod": "SPLIT",
            "paymentBreakdown": {"upi": 700.0, "wallet": 300.0},
        },
    )
    assert inv_uw.status_code == 200
    uw_id = inv_uw.json()["id"]
    r_upi = client.post(
        f"/api/v1/invoices/{uw_id}/refund",
        headers=hdr_mgr,
        json={"amount": 300.0, "refundMethod": "upi"},
    )
    assert r_upi.status_code == 200
    assert r_upi.json()["refund"]["tenderBreakdown"] == {"upi": 300.0}
    shift_3 = client.get("/api/v1/register/current", headers=hdr_rec).json()["shift"]
    assert shift_3["upiSales"] == 400.0
    assert shift_3["cashSales"] == 0.0
    assert shift_3["expectedCash"] == 2000.0  # Physical cash unaffected by UPI or Wallet!

    # 47. Verify no stylist commission was calculated/reversed by refund_invoice
    db_session.refresh(staff)
    assert staff.today_revenue == 0.0


def test_48_to_49_genuine_concurrent_inventory_and_wallet(tmp_path):
    """Executes genuine simultaneous multi-threaded HTTP checkout requests against an isolated SQLite file DB."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.main import app
    from app.core.database import Base, get_db
    from app.core.models import SalonModel

    db_file = tmp_path / "concurrency_s104.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False, "timeout": 30})
    SessionLocalConc = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    Base.metadata.create_all(bind=eng)

    seed_db = SessionLocalConc()
    salon = SalonModel(id="sln_conc", name="Conc Salon", slug="conc-salon", cash_enabled=True, upi_enabled=True, upi_id="conc@icici")
    user = UserModel(
        id="usr_conc_mgr",
        salon_id=salon.id,
        name="Conc Manager",
        email="conc@lumiere.com",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
    )
    prod = InventoryModel(
        id="inv_conc_1",
        salon_id=salon.id,
        name="Limited Serum",
        sku="SKU-CONC-1",
        current_stock=3,
        selling_price=500.0,
        retail_price=500.0,
    )
    srv = ServiceModel(id="srv_conc_1", salon_id=salon.id, name="Conc Haircut", price=1000.0)
    cust = CustomerModel(
        id="cst_conc_1",
        salon_id=salon.id,
        name="Conc Client",
        phone="+919800099999",
        wallet_balance=1500.0,
    )
    seed_db.add_all([salon, user, prod, srv, cust])
    seed_db.commit()
    salon_id = salon.id
    prod_id = prod.id
    srv_id = srv.id
    cust_id = cust.id
    tok = create_access_token({"sub": user.id, "email": user.email, "role": user.role, "salon_id": salon_id, "tv": 1})
    seed_db.close()

    def override_get_db():
        s = SessionLocalConc()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        workers = 4
        barrier_inv = threading.Barrier(workers)

        def buy_inventory(_):
            c = TestClient(app)
            barrier_inv.wait(timeout=10)
            return c.post(
                "/api/v1/invoices",
                headers=_h(tok),
                json={
                    "customerId": cust_id,
                    "items": [{"id": prod_id, "type": "product", "quantity": 2}],
                    "paymentMethod": "CASH",
                    "amountReceived": 1000.0,
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=workers) as pool:
            inv_statuses = list(pool.map(buy_inventory, range(workers)))

        # 48. Stock=3, 4 simultaneous qty=2 purchases -> exactly 1 succeeds, 3 fail; no oversell
        assert inv_statuses.count(200) == 1
        assert inv_statuses.count(400) == 3

        check_db = SessionLocalConc()
        p_after = check_db.query(InventoryModel).filter(InventoryModel.id == prod_id).first()
        assert p_after.current_stock == 1
        assert check_db.query(InventoryLedgerModel).filter(InventoryLedgerModel.item_id == prod_id).count() == 1
        check_db.close()

        # 49. Wallet=1500, 4 simultaneous 1000 WALLET debits -> exactly 1 succeeds, 3 fail; no negative balance
        barrier_wal = threading.Barrier(workers)

        def debit_wallet(_):
            c = TestClient(app)
            barrier_wal.wait(timeout=10)
            return c.post(
                "/api/v1/invoices",
                headers=_h(tok),
                json={
                    "customerId": cust_id,
                    "items": [{"id": srv_id, "type": "service", "quantity": 1}],
                    "paymentMethod": "WALLET",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=workers) as pool:
            wal_statuses = list(pool.map(debit_wallet, range(workers)))

        assert wal_statuses.count(200) == 1
        assert wal_statuses.count(400) == 3

        check_db = SessionLocalConc()
        c_after = check_db.query(CustomerModel).filter(CustomerModel.id == cust_id).first()
        assert c_after.wallet_balance == 500.0
        assert check_db.query(WalletTransactionModel).filter(WalletTransactionModel.customer_id == cust_id).count() == 1
        assert check_db.query(InvoiceModel).filter(InvoiceModel.salon_id == salon_id).count() == 2  # 1 inv + 1 wallet
        check_db.close()
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


def test_50_to_52_no_commission_writes_loyalty_policy_change_and_razorpay_tender(client, db_session, seed_test_data, fin_env, monkeypatch):
    from decimal import Decimal
    from app.api.v1 import router as v1_router
    from app.services.razorpay_service import razorpay_service

    hdr_mgr = _h(fin_env["tok_mgr_a"])
    hdr_rec = _h(fin_env["tok_rec_a1"])
    cust = fin_env["cust_a1"]  # loyalty = 100
    staff = fin_env["staff_a1"]  # today_commission = 0.0, today_earnings = 0.0
    salon_a = seed_test_data["salon_a"]

    # 50. Invoice creation, pending confirmation, and refund NEVER write stylist commissions
    inv_res = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "staffId": staff.id,
            "staffName": staff.name,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1, "staffId": staff.id, "staffName": staff.name}],
            "paymentMethod": "CASH",
            "amountReceived": 1000.0,
        },
    )
    assert inv_res.status_code == 200
    inv_id = inv_res.json()["id"]
    assert inv_res.json()["pointsEarned"] == 50

    db_session.refresh(staff)
    assert staff.today_revenue == 1000.0
    assert staff.today_services_count == 1
    assert staff.today_commission == 0.0
    assert staff.today_earnings == 0.0

    # Pending -> confirm also never writes commission
    pend_res = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "staffId": staff.id,
            "staffName": staff.name,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1, "staffId": staff.id, "staffName": staff.name}],
            "status": "pending",
            "paymentMethod": "CASH",
        },
    ).json()
    assert client.post(
        f"/api/v1/invoices/{pend_res['id']}/payments/confirm",
        headers=hdr_rec,
        json={"paymentMethod": "CASH", "amountReceived": 1000.0},
    ).status_code == 200
    db_session.refresh(staff)
    assert staff.today_revenue == 2000.0
    assert staff.today_commission == 0.0
    assert staff.today_earnings == 0.0

    # 51. Loyalty policy change (5% -> 20%) between invoice creation and refund still reverses exact original 50 points
    db_session.refresh(cust)
    pts_before_policy_change = cust.loyalty_points  # 100 + 50 + 50 = 200
    monkeypatch.setattr(v1_router, "LOYALTY_EARN_RATE", Decimal("0.20"))

    r1 = client.post(
        f"/api/v1/invoices/{inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 500.0, "reason": "Partial refund after policy change"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        f"/api/v1/invoices/{inv_id}/refund",
        headers=hdr_mgr,
        json={"amount": 500.0, "reason": "Final refund after policy change"},
    )
    assert r2.status_code == 200
    db_session.refresh(cust)
    assert cust.loyalty_points == pts_before_policy_change - 50  # Exact original 50, NOT 200!
    db_session.refresh(staff)
    assert staff.today_commission == 0.0
    assert staff.today_earnings == 0.0

    # 52. Razorpay UPI is classified as 'razorpay' tender (separate from ordinary salon 'upi')
    rzp_pend = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust.id,
            "items": [{"id": fin_env["srv_hair"].id, "type": "service", "quantity": 1}],
            "status": "pending",
            "paymentMethod": "UPI",
        },
    ).json()
    ord_res = client.post(
        "/api/v1/payments/create-order",
        headers=hdr_rec,
        json={"invoice_id": rzp_pend["id"]},
    ).json()
    secret = "rzp_secret_tc52"
    monkeypatch.setattr(razorpay_service, "key_secret", secret)
    order_id = ord_res["order_id"]
    pay_id = "pay_rzp_tc52"
    sig = hmac.new(secret.encode(), f"{order_id}|{pay_id}".encode(), hashlib.sha256).hexdigest()
    monkeypatch.setattr(
        razorpay_service,
        "fetch_payment_and_order",
        lambda o, p: {
            "payment": {"id": p, "order_id": o, "status": "captured", "currency": "INR", "amount": 100000},
            "order": {"id": o, "notes": {"salon_id": salon_a.id, "invoice_id": rzp_pend["id"]}},
        },
    )
    assert client.post(
        "/api/v1/payments/verify",
        headers=hdr_rec,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": sig, "invoice_id": rzp_pend["id"]},
    ).status_code == 200

    # Refunding as ordinary 'upi' is rejected (400); refunding as 'razorpay' succeeds
    assert client.post(
        f"/api/v1/invoices/{rzp_pend['id']}/refund",
        headers=hdr_mgr,
        json={"amount": 400.0, "refundMethod": "upi"},
    ).status_code == 400

    rzp_ref = client.post(
        f"/api/v1/invoices/{rzp_pend['id']}/refund",
        headers=hdr_mgr,
        json={"amount": 400.0, "refundMethod": "razorpay"},
    )
    assert rzp_ref.status_code == 200
    assert rzp_ref.json()["refund"]["tenderBreakdown"] == {"razorpay": 400.0}
    assert rzp_ref.json()["remainingByTender"]["razorpay"] == 600.0



