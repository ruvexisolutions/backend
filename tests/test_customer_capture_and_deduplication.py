"""Tests for automatic CRM customer capture and canonical phone deduplication across all entry points."""

import pytest

from app.core.models import (
    BranchModel,
    CustomerModel,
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


def test_create_appointment_registers_new_customer_and_deduplicates_phone_formats(
    client, db_session, seed_test_data
):
    headers = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    # 1. Appointment with new customer (spaced +91 format) creates CRM customer
    res1 = client.post(
        "/api/v1/appointments",
        headers=headers,
        json={
            "customerName": "Vaishnav Rao",
            "customerPhone": "+91 98765 43210",
            "staffName": "Master Stylist Rohit",
            "serviceName": "Haircut",
            "date": "2026-12-20",
            "startTime": "10:00",
            "durationMinutes": 45,
            "price": 500,
        },
    )
    assert res1.status_code == 200, res1.text
    apt1 = res1.json()
    assert apt1["customerId"].startswith("cst_")
    assert apt1["customer"]["name"] == "Vaishnav Rao"

    custs = client.get("/api/v1/customers", headers=headers).json()
    matches = [c for c in custs if "98765" in (c.get("phone") or "") or c.get("id") == apt1["customerId"]]
    assert len(matches) == 1
    cust_id = matches[0]["id"]

    # 2. Another appointment with bare 10-digit phone reuses the exact same customerId (no duplicate)
    res2 = client.post(
        "/api/v1/appointments",
        headers=headers,
        json={
            "customerName": "Vaishnav R",
            "customerPhone": "9876543210",
            "staffName": "Master Stylist Rohit",
            "serviceName": "Beard Trim",
            "date": "2026-12-20",
            "startTime": "12:00",
            "durationMinutes": 30,
            "price": 300,
        },
    )
    assert res2.status_code == 200, res2.text
    assert res2.json()["customerId"] == cust_id

    # 3. Appointment with explicit existing customerId works and keeps single row
    res3 = client.post(
        "/api/v1/appointments",
        headers=headers,
        json={
            "customerId": cust_id,
            "serviceName": "Spa",
            "staffName": "Master Stylist Rohit",
            "date": "2026-12-20",
            "startTime": "15:00",
            "durationMinutes": 45,
        },
    )
    assert res3.status_code == 200, res3.text
    assert res3.json()["customerId"] == cust_id
    assert res3.json()["customerName"] == "Vaishnav Rao"

    # 4. Block time slot does NOT create a CustomerModel
    res_block = client.post(
        "/api/v1/appointments",
        headers=headers,
        json={
            "customerName": "Time Block",
            "customerPhone": "",
            "serviceName": "Lunch Break",
            "staffName": "Master Stylist Rohit",
            "date": "2026-12-20",
            "startTime": "13:00",
            "durationMinutes": 30,
            "status": "blocked",
            "type": "block",
        },
    )
    assert res_block.status_code == 200

    custs_after = client.get("/api/v1/customers", headers=headers).json()
    assert len([c for c in custs_after if c["id"] == cust_id]) == 1
    assert all((c.get("name") or "").lower() != "time block" for c in custs_after)


def test_every_capture_point_stores_once_without_phone_format_duplicates(
    client, db_session, seed_test_data
):
    headers = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    salon_a = seed_test_data["salon_a"]
    srv = ServiceModel(
        id="srv_cap_1",
        salon_id=salon_a.id,
        name="Silk Hair Wash",
        category="Hair",
        price=700.0,
        duration_minutes=30,
        is_active=True,
        is_online_bookable=True,
    )
    db_session.add(srv)
    db_session.commit()

    # A. Public Feedback collects new name + phone -> stored in Customers
    fb_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/feedback",
        json={
            "customerName": "Meera Nair",
            "customerPhone": "09811122233",
            "rating": 5,
            "comment": "Wonderful service",
        },
    )
    assert fb_res.status_code == 200, fb_res.text
    meera_id = fb_res.json()["customer"]["id"]

    # B. Public Booking with +91 98111-22233 -> reuses Meera without duplicate
    book_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/book",
        json={
            "customerName": "Meera Nair",
            "customerPhone": "+91 98111-22233",
            "serviceId": srv.id,
            "serviceName": srv.name,
            "date": "2026-12-22",
            "startTime": "11:00 AM",
        },
    )
    assert book_res.status_code == 200, book_res.text
    assert book_res.json()["appointment"]["customerId"] == meera_id

    # C. Public Consultation with bare 9811122233 -> reuses Meera without duplicate
    cons_res = client.post(
        f"/api/v1/public/salons/{salon_a.slug}/consultation",
        json={
            "clientName": "Meera Nair",
            "contact": "9811122233",
            "preferredDate": "2026-12-23",
            "preferredTime": "03:00 PM",
            "healthNotes": "Sensitive scalp",
        },
    )
    assert cons_res.status_code == 200, cons_res.text
    assert cons_res.json()["appointment"]["customerId"] == meera_id

    # D. Invoice checkout with formatted phone -> reuses Meera without duplicate
    inv_res = client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customerName": "Meera Nair",
            "customerPhone": "+91 98111 22233",
            "items": [
                {
                    "id": srv.id,
                    "name": srv.name,
                    "price": 700.0,
                    "quantity": 1,
                    "type": "service",
                }
            ],
            "paymentMethod": "CASH",
        },
    )
    assert inv_res.status_code == 200, inv_res.text
    assert inv_res.json()["customerId"] == meera_id

    # E. Follow-up & authenticated Feedback -> still 1 Meera
    flw_res = client.post(
        "/api/v1/followups",
        headers=headers,
        json={"customerName": "Meera Nair", "customerPhone": "9811122233"},
    )
    assert flw_res.status_code == 200
    assert flw_res.json()["customerId"] == meera_id

    auth_fb = client.post(
        "/api/v1/feedbacks",
        headers=headers,
        json={"customerName": "Nandini Bose", "customerPhone": "+91 97000 11223", "rating": 5},
    )
    assert auth_fb.status_code == 200

    custs = client.get("/api/v1/customers", headers=headers).json()
    meera_rows = [c for c in custs if c["id"] == meera_id or "98111" in (c.get("phone") or "").replace(" ", "").replace("-", "")]
    assert len(meera_rows) == 1
    assert any(c["name"] == "Nandini Bose" for c in custs)


def test_create_update_and_import_customers_prevent_formatted_phone_duplicates(
    client, seed_test_data
):
    headers = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    c1 = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"name": "Riya Sen", "phone": "+91 99887 76655"},
    )
    assert c1.status_code == 200
    c1_id = c1.json()["id"]

    # Formatted variant conflicts with 409 unless merge=True
    c_dup = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"name": "Riya Duplicate", "phone": "9988776655"},
    )
    assert c_dup.status_code == 409

    # Create another customer then try to change phone to duplicate -> 409
    c2 = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"name": "Tara Shah", "phone": "9911223344"},
    )
    assert c2.status_code == 200
    upd_dup = client.put(
        f"/api/v1/customers/{c2.json()['id']}",
        headers=headers,
        json={"phone": "+91-99887-76655"},
    )
    assert upd_dup.status_code == 409

    # Intra-batch + DB formatted duplicates in bulk import are skipped/deduplicated
    imp = client.post(
        "/api/v1/customers/import",
        headers=headers,
        json=[
            {"name": "Riya Existing", "phone": "09988776655"},
            {"name": "Kabir Mehta", "phone": "+91 91234 56789"},
            {"name": "Kabir Duplicate", "phone": "9123456789"},
        ],
    )
    assert imp.status_code == 200
    data = imp.json()
    assert data["imported"] == 1
    assert data["skippedDuplicates"] == 2

    all_custs = client.get("/api/v1/customers", headers=headers).json()
    assert len([c for c in all_custs if "99887" in (c.get("phone") or "").replace(" ", "")]) == 1
    assert len([c for c in all_custs if "91234" in (c.get("phone") or "").replace(" ", "")]) == 1
    assert any(c["id"] == c1_id for c in all_custs)


def test_staff_isolation_and_team_exclusion_preserved_on_capture(
    client, db_session, seed_test_data
):
    salon_a = seed_test_data["salon_a"]
    branch = BranchModel(id="brn_cap_1", salon_id=salon_a.id, name="Main")
    st_1 = StaffModel(id="stf_cap_1", salon_id=salon_a.id, branch_id=branch.id, name="Stylist One", phone="9000011111", email="s1@cap.com")
    st_2 = StaffModel(id="stf_cap_2", salon_id=salon_a.id, branch_id=branch.id, name="Stylist Two", phone="9000022222", email="s2@cap.com")
    usr_1 = UserModel(id="usr_cap_1", salon_id=salon_a.id, branch_id=branch.id, name="Stylist One", email="s1@cap.com", password_hash=hash_password("pw"), role="SALON_STAFF")
    cust_st2 = CustomerModel(id="cst_cap_st2", salon_id=salon_a.id, branch_id=branch.id, name="Client Of Two", phone="+91 96666 55555", assigned_staff_id=st_2.id, preferred_staff=st_2.name)
    db_session.add_all([branch, st_1, st_2, usr_1, cust_st2])
    db_session.commit()

    hdr_1 = {"Authorization": f"Bearer {create_access_token({'sub': usr_1.id, 'role': 'SALON_STAFF', 'tv': 1})}"}
    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    # Stylist 1 trying to book via phone of Stylist 2's client gets 403 and no duplicate is created
    res_other = client.post(
        "/api/v1/appointments",
        headers=hdr_1,
        json={
            "branchId": branch.id,
            "customerName": "Client Of Two",
            "customerPhone": "9666655555",
            "serviceName": "Haircut",
            "date": "2026-12-21",
            "startTime": "11:00",
        },
    )
    assert res_other.status_code == 403

    # Stylist 1 booking a brand new client stores them and attributes them to Stylist 1
    res_own = client.post(
        "/api/v1/appointments",
        headers=hdr_1,
        json={
            "branchId": branch.id,
            "customerName": "Stylist1 Client",
            "customerPhone": "+91 95555 44444",
            "serviceName": "Haircut",
            "date": "2026-12-21",
            "startTime": "12:00",
        },
    )
    assert res_own.status_code == 200, res_own.text
    assert res_own.json()["customer"]["assignedStaffId"] == st_1.id

    # Booking with a staff member's phone does not add the staff member into Customers
    res_team = client.post(
        "/api/v1/appointments",
        headers=hdr_mgr,
        json={
            "branchId": branch.id,
            "customerName": "Stylist Two",
            "customerPhone": "+91 90000 22222",
            "serviceName": "Haircut",
            "date": "2026-12-21",
            "startTime": "14:00",
        },
    )
    assert res_team.status_code == 200
    all_custs = client.get("/api/v1/customers", headers=hdr_mgr).json()
    assert all("9000022222" not in (c.get("phone") or "").replace(" ", "") for c in all_custs)
