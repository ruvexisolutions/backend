from app.core.models import BranchModel, CustomerModel, ServiceModel, StaffModel, UserModel
from app.core.security import create_access_token, hash_password


def test_staff_and_team_users_excluded_from_customer_lists_and_creation(client, seed_test_data, db_session):
    salon_a = seed_test_data["salon_a"]
    branch = BranchModel(
        id="brn_cust_excl_1",
        salon_id=salon_a.id,
        name="Flagship Studio",
    )
    google_owner = UserModel(
        id="usr_owner_google_excl",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Darshan Urs",
        email="darshan.owner@lumiere.com",
        phone="",
        role="SALON_MANAGER",
        password_hash=hash_password("Pass123!"),
    )
    rec_user = UserModel(
        id="usr_rec_excl",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Anjali Desk",
        email="anjali.desk@lumiere.com",
        phone="+919876501111",
        role="SALON_RECEPTIONIST",
        password_hash=hash_password("Pass123!"),
    )
    stylist = StaffModel(
        id="stf_excl_1",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Riya Stylist",
        phone="+91 98765 02222",
        email="riya.stylist@lumiere.com",
        role="Senior Stylist",
    )
    contactless_staff = StaffModel(
        id="stf_excl_contactless",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Kabir Therapist",
        phone="",
        email="",
        role="Therapist",
    )
    srv = ServiceModel(
        id="srv_excl_1",
        salon_id=salon_a.id,
        name="Haircut",
        category="Hair",
        price=500.0,
        duration_minutes=30,
        is_active=True,
    )

    # Pre-existing polluted CustomerModel rows (e.g. from test checkout / online booking / invite overlap)
    stale_by_staff_phone = CustomerModel(
        id="cst_stale_phone",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Riya S.",
        phone="9876502222",
    )
    stale_by_user_email = CustomerModel(
        id="cst_stale_email",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Anjali Guest",
        phone="9111122222",
        email="ANJALI.DESK@lumiere.com",
    )
    stale_google_owner_checkout = CustomerModel(
        id="cst_stale_owner_checkout",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Darshan Urs",
        phone="+91 9845099999",
        notes="Auto-registered during checkout",
    )
    stale_contactless_staff = CustomerModel(
        id="cst_stale_contactless",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Kabir Therapist",
        phone="",
    )
    legit_client = CustomerModel(
        id="cst_legit_1",
        salon_id=salon_a.id,
        branch_id=branch.id,
        name="Riya Stylist",  # Shares name with stylist, but has distinct phone and email
        phone="+919988776655",
        email="real.client@example.com",
    )

    db_session.add_all([
        branch,
        google_owner,
        rec_user,
        stylist,
        contactless_staff,
        srv,
        stale_by_staff_phone,
        stale_by_user_email,
        stale_google_owner_checkout,
        stale_contactless_staff,
        legit_client,
    ])
    db_session.commit()

    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    # 1. Read endpoints (/customers, /bootstrap, /customers/export) exclude all staff/team records
    cust_res = client.get("/api/v1/customers", headers=hdr_mgr)
    assert cust_res.status_code == 200
    cust_ids = {c["id"] for c in cust_res.json()}
    assert cust_ids == {legit_client.id}

    boot_res = client.get("/api/v1/bootstrap", headers=hdr_mgr)
    assert boot_res.status_code == 200
    boot_ids = {c["id"] for c in boot_res.json()["customers"]}
    assert boot_ids == {legit_client.id}

    export_res = client.get("/api/v1/customers/export", headers=hdr_mgr)
    assert export_res.status_code == 200
    assert legit_client.id in export_res.text
    for hidden_id in (
        stale_by_staff_phone.id,
        stale_by_user_email.id,
        stale_google_owner_checkout.id,
        stale_contactless_staff.id,
    ):
        assert hidden_id not in export_res.text

    # 2. Manual POST /customers rejects staff phone or email, allows genuine distinct client
    bad_phone_res = client.post(
        "/api/v1/customers",
        headers=hdr_mgr,
        json={"name": "Riya Stylist", "phone": "+91 9876502222"},
    )
    assert bad_phone_res.status_code == 400

    bad_email_res = client.post(
        "/api/v1/customers",
        headers=hdr_mgr,
        json={"name": "Front Desk Person", "phone": "+919000011111", "email": "anjali.desk@lumiere.com"},
    )
    assert bad_email_res.status_code == 400

    ok_cust_res = client.post(
        "/api/v1/customers",
        headers=hdr_mgr,
        json={"name": "Kavya Client", "phone": "+919000022222"},
    )
    assert ok_cust_res.status_code == 200

    # 3. Bulk import skips staff phone/email without creating customer rows
    imp_res = client.post(
        "/api/v1/customers/import",
        headers=hdr_mgr,
        json={
            "customers": [
                {"name": "Anjali Desk", "phone": "9876501111"},
                {"name": "Riya Stylist", "phone": "9876502222"},
                {"name": "Fresh Imported Guest", "phone": "9000033333"},
            ]
        },
    )
    assert imp_res.status_code == 200
    imp_data = imp_res.json()
    assert imp_data["imported"] == 1
    assert imp_data["skippedDuplicates"] == 2

    # 4. POS/checkout does not auto-register staff/owner names/phones into CustomerModel
    inv_res = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": "cst_walkin",
            "customerName": "Darshan Urs",
            "customerPhone": "9845088888",
            "items": [{"id": srv.id, "name": "Haircut", "type": "service", "price": 500.0, "quantity": 1}],
            "paymentMethod": "CASH",
        },
    )
    assert inv_res.status_code == 200

    # 5. Public booking does not auto-register staff phones into CustomerModel
    book_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Riya Stylist",
            "customerPhone": "+91 9876502222",
            "serviceId": srv.id,
            "date": "2026-12-20",
            "startTime": "11:00",
        },
    )
    assert book_res.status_code == 200

    after_ids = {c["id"] for c in client.get("/api/v1/customers", headers=hdr_mgr).json()}
    assert ok_cust_res.json()["id"] in after_ids
    assert len(after_ids) == 3  # legit_client + ok_cust_res + Fresh Imported Guest
