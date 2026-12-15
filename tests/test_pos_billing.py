import pytest

from app.core.models import BranchModel, CustomerModel, ServiceModel, StaffModel, UserModel
from app.core.security import create_access_token, hash_password


def test_pos_invoice_server_recalculation_and_inventory(client, seed_test_data, db_session):
    headers_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_b']}"}
    salon_b = seed_test_data["salon_b"]
    db_session.add(
        ServiceModel(
            id="srv_hair", salon_id=salon_b.id, name="Global Color",
            category="Hair", price=3000.0, duration_minutes=90, is_active=True,
        )
    )
    db_session.commit()

    # 1. Create a retail inventory product
    prod_res = client.post(
        "/api/v1/inventory",
        headers=headers_mgr,
        json={
            "name": "Kerastase Elixir Ultime 100ml",
            "currentStock": 10,
            "sellingPrice": 2000.0,
            "costPrice": 1200.0,
        },
    )
    assert prod_res.status_code == 200
    prod = prod_res.json()
    prod_id = prod["id"]

    # 2. Create customer
    cust_res = client.post(
        "/api/v1/customers",
        headers=headers_mgr,
        json={"name": "Alia Bhatt", "phone": "+919811122233", "loyaltyPoints": 50},
    )
    assert cust_res.status_code == 200
    cust_id = cust_res.json()["id"]

    # 3. Create POS invoice with tampered client prices (server must recalculate from catalog):
    # Service: ₹3,000 x 1
    # Product: ₹2,000 x 2 (Kerastase)
    # Expected subtotal: ₹7,000
    # Discount: 10% -> ₹700
    # Server-authoritative 0% GST -> Expected grand total: ₹6,300.00
    inv_res = client.post(
        "/api/v1/invoices",
        headers=headers_mgr,
        json={
            "customerId": cust_id,
            "customerName": "Alia Bhatt",
            "items": [
                {"id": "srv_hair", "name": "Global Color", "type": "service", "price": 1.0, "quantity": 1},
                {"id": prod_id, "name": "Kerastase Elixir", "type": "product", "price": 1.0, "quantity": 2},
            ],
            "discountPercent": 10.0,
            "taxPercent": 5.0,
            "paymentMethod": "UPI",
        },
    )
    assert inv_res.status_code == 200
    inv_data = inv_res.json()

    assert inv_data["subtotal"] == 7000.0
    assert inv_data["discountAmount"] == 700.0
    assert inv_data["taxAmount"] == 0.0
    assert inv_data["grandTotal"] == 6300.0

    # 4. Verify inventory stock was automatically deducted by 2 (10 -> 8)
    inv_check = client.get("/api/v1/inventory", headers=headers_mgr)
    updated_prod = next(i for i in inv_check.json() if i["id"] == prod_id)
    assert updated_prod["currentStock"] == 8

    # 5. Verify customer total spend and loyalty points were credited
    cust_check = client.get("/api/v1/customers", headers=headers_mgr)
    updated_cust = next(c for c in cust_check.json() if c["id"] == cust_id)
    assert updated_cust["totalVisits"] == 1
    assert updated_cust["totalSpend"] == 6300.0
    assert updated_cust["loyaltyPoints"] == 50 + int(6300 * 0.05)


def test_receptionist_invoice_visible_to_owner_across_views(client, seed_test_data, db_session):
    salon_a = seed_test_data["salon_a"]
    branch_2 = BranchModel(
        id="brn_pos_rec_2",
        salon_id=salon_a.id,
        name="Indiranagar Studio",
    )
    rec_user = UserModel(
        id="usr_rec_pos_2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        name="Priya Desk",
        email="priya.desk@lumiere.com",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
    )
    cust_2 = CustomerModel(
        id="cst_pos_rec_2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        name="Ananya Client",
        phone="+919822233344",
    )
    srv_2 = ServiceModel(
        id="srv_pos_rec_2",
        salon_id=salon_a.id,
        name="Royal Blowout",
        category="Hair",
        price=1250.0,
        duration_minutes=45,
        is_active=True,
    )
    stf_2 = StaffModel(
        id="stf_pos_rec_2",
        salon_id=salon_a.id,
        branch_id=branch_2.id,
        name="Aarav Stylist",
        email="aarav.stylist@lumiere.com",
        role="Stylist",
        commission_rate=10.0,
    )
    db_session.add_all([branch_2, rec_user, cust_2, srv_2, stf_2])
    db_session.commit()

    tok_rec = create_access_token({
        "sub": rec_user.id,
        "email": rec_user.email,
        "role": rec_user.role,
        "salon_id": salon_a.id,
        "tv": 1,
    })
    hdr_rec = {"Authorization": f"Bearer {tok_rec}"}
    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    # Receptionist submits checkout with fallback appointment/front-desk item id & qty alias
    inv_res = client.post(
        "/api/v1/invoices",
        headers=hdr_rec,
        json={
            "customerId": cust_2.id,
            "customerName": cust_2.name,
            "customerPhone": cust_2.phone,
            "items": [
                {"id": "item_1", "name": "royal blowout", "type": "service", "price": 99.0, "qty": 2, "staffName": "Aarav Stylist"}
            ],
            "paymentMethod": "CASH",
            "amountReceived": 2500.0,
        },
    )
    assert inv_res.status_code == 200
    created_inv = inv_res.json()
    assert created_inv["branchId"] == branch_2.id
    assert created_inv["grandTotal"] == 2500.0
    assert created_inv["status"] == "paid"

    # Owner immediately sees invoice in consolidated and branch-filtered invoices, bootstrap, and reports
    mgr_invs = client.get("/api/v1/invoices", headers=hdr_mgr).json()
    assert any(i["id"] == created_inv["id"] for i in mgr_invs)

    mgr_branch_invs = client.get(f"/api/v1/invoices?branch_id={branch_2.id}", headers=hdr_mgr).json()
    assert any(i["id"] == created_inv["id"] for i in mgr_branch_invs)

    mgr_boot = client.get("/api/v1/bootstrap", headers=hdr_mgr).json()
    assert any(i["id"] == created_inv["id"] for i in mgr_boot["invoices"])

    mgr_summary = client.get(f"/api/v1/reports/summary?range=today&branch_id={branch_2.id}", headers=hdr_mgr).json()
    assert mgr_summary["metrics"]["invoicesCount"] >= 1
    assert mgr_summary["metrics"]["grossRevenue"] >= 2500.0
