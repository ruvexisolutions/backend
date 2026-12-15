from datetime import datetime

from app.core.models import CustomerModel, ServiceModel, StaffModel


def test_multi_stylist_checkin_combined_bill_and_per_stylist_crm(client, seed_test_data, db_session):
    salon_a = seed_test_data["salon_a"]
    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    stylist_a = StaffModel(
        id="stf_visit_a",
        salon_id=salon_a.id,
        name="Meera Kapoor",
        email="meera@lumiere.com",
        phone="+919811100001",
        role="Senior Stylist",
        commission_rate=20.0,
    )
    stylist_b = StaffModel(
        id="stf_visit_b",
        salon_id=salon_a.id,
        name="Kabir Malhotra",
        email="kabir@lumiere.com",
        phone="+919811100002",
        role="Color Specialist",
        commission_rate=15.0,
    )
    stylist_c = StaffModel(
        id="stf_visit_c",
        salon_id=salon_a.id,
        name="Zoya Khan",
        email="zoya@lumiere.com",
        phone="+919811100003",
        role="Spa Therapist",
        commission_rate=10.0,
    )
    srv_cut = ServiceModel(
        id="srv_visit_cut",
        salon_id=salon_a.id,
        name="Classic Haircut",
        category="Hair",
        price=800.0,
        duration_minutes=30,
        is_active=True,
    )
    srv_color = ServiceModel(
        id="srv_visit_color",
        salon_id=salon_a.id,
        name="Global Color",
        category="Color",
        price=2500.0,
        duration_minutes=60,
        is_active=True,
    )
    srv_spa = ServiceModel(
        id="srv_visit_spa",
        salon_id=salon_a.id,
        name="Keratin Hair Spa",
        category="Spa",
        price=1200.0,
        duration_minutes=45,
        is_active=True,
    )
    customer = CustomerModel(
        id="cst_visit_1",
        salon_id=salon_a.id,
        name="Nandini Rao",
        phone="+919811199999",
    )
    db_session.add_all([stylist_a, stylist_b, stylist_c, srv_cut, srv_color, srv_spa, customer])
    db_session.commit()

    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    apt_res = client.post(
        "/api/v1/appointments",
        headers=hdr_mgr,
        json={
            "customerId": customer.id,
            "customerName": customer.name,
            "customerPhone": customer.phone,
            "serviceId": srv_cut.id,
            "serviceName": srv_cut.name,
            "price": srv_cut.price,
            "durationMinutes": srv_cut.duration_minutes,
            "staffId": stylist_a.id,
            "staffName": stylist_a.name,
            "date": today_str,
            "time": "11:00",
            "status": "In-Service",
        },
    )
    assert apt_res.status_code == 200
    apt = apt_res.json()
    apt_id = apt["id"]
    assert len(apt["servicesList"]) == 1
    assert apt["servicesList"][0]["staffId"] == stylist_a.id

    # Stylist B performs Service 2 for the same visit
    add_2 = client.post(
        f"/api/v1/appointments/{apt_id}/services",
        headers=hdr_mgr,
        json={
            "serviceId": srv_color.id,
            "name": srv_color.name,
            "price": srv_color.price,
            "durationMinutes": srv_color.duration_minutes,
            "staffId": stylist_b.id,
            "staffName": stylist_b.name,
            "markPreviousDone": True,
        },
    )
    assert add_2.status_code == 200
    apt2 = add_2.json()
    assert apt2["staffId"] == stylist_a.id
    assert apt2["staffName"] == stylist_a.name
    assert apt2["price"] == 3300.0
    assert apt2["durationMinutes"] == 90
    assert len(apt2["servicesList"]) == 2
    assert apt2["servicesList"][0]["status"] == "done"
    assert apt2["servicesList"][0]["staffId"] == stylist_a.id
    assert apt2["servicesList"][1]["status"] == "in_service"
    assert apt2["servicesList"][1]["staffId"] == stylist_b.id

    # Stylist C performs Service 3 for the same visit
    add_3 = client.post(
        f"/api/v1/appointments/{apt_id}/services",
        headers=hdr_mgr,
        json={
            "serviceId": srv_spa.id,
            "name": srv_spa.name,
            "price": srv_spa.price,
            "durationMinutes": srv_spa.duration_minutes,
            "staffId": stylist_c.id,
            "staffName": stylist_c.name,
            "markPreviousDone": True,
        },
    )
    assert add_3.status_code == 200

    listed = client.get("/api/v1/appointments", headers=hdr_mgr).json()
    stored_apt = next(a for a in listed if a["id"] == apt_id)
    assert stored_apt["price"] == 4500.0
    assert stored_apt["durationMinutes"] == 135
    assert stored_apt["serviceName"] == "Classic Haircut + Global Color + Keratin Hair Spa"
    assert [s["status"] for s in stored_apt["servicesList"]] == ["done", "done", "in_service"]
    assert [s["staffId"] for s in stored_apt["servicesList"]] == [
        stylist_a.id,
        stylist_b.id,
        stylist_c.id,
    ]

    # Single combined bill for all 3 services attributed to their respective stylists
    inv_res = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": customer.id,
            "customerName": customer.name,
            "customerPhone": customer.phone,
            "appointmentId": apt_id,
            "items": [
                {
                    "id": item["serviceId"],
                    "name": item["name"],
                    "type": "service",
                    "price": item["price"],
                    "quantity": 1,
                    "staffId": item["staffId"],
                    "staffName": item["staffName"],
                }
                for item in stored_apt["servicesList"]
            ],
            "paymentMethod": "UPI",
        },
    )
    assert inv_res.status_code == 200
    inv = inv_res.json()
    assert inv["grandTotal"] == 4500.0
    assert len(inv["items"]) == 3

    # Verify per-stylist CRM totals on /staff (and S1-04 zero commission/earnings invariant)
    staff_rows = {s["id"]: s for s in client.get("/api/v1/staff", headers=hdr_mgr).json()}
    assert staff_rows[stylist_a.id]["todayRevenue"] == 800.0
    assert staff_rows[stylist_a.id]["todayServicesCount"] == 1
    assert staff_rows[stylist_a.id]["totalServicesCompleted"] == 1
    assert staff_rows[stylist_a.id]["todayCommission"] == 0.0
    assert staff_rows[stylist_a.id]["todayEarnings"] == 0.0

    assert staff_rows[stylist_b.id]["todayRevenue"] == 2500.0
    assert staff_rows[stylist_b.id]["todayServicesCount"] == 1
    assert staff_rows[stylist_b.id]["todayCommission"] == 0.0

    assert staff_rows[stylist_c.id]["todayRevenue"] == 1200.0
    assert staff_rows[stylist_c.id]["todayServicesCount"] == 1
    assert staff_rows[stylist_c.id]["todayCommission"] == 0.0

    # Verify /reports/summary staffPerformance matches each stylist's portion
    summary = client.get("/api/v1/reports/summary?range=today", headers=hdr_mgr).json()
    perf_by_id = {row["staffId"]: row for row in summary["staffPerformance"]}
    assert perf_by_id[stylist_a.id]["revenue"] == 800.0
    assert perf_by_id[stylist_a.id]["servicesCount"] == 1
    assert perf_by_id[stylist_a.id]["commissionEarned"] == 160.0

    assert perf_by_id[stylist_b.id]["revenue"] == 2500.0
    assert perf_by_id[stylist_b.id]["servicesCount"] == 1
    assert perf_by_id[stylist_b.id]["commissionEarned"] == 375.0

    assert perf_by_id[stylist_c.id]["revenue"] == 1200.0
    assert perf_by_id[stylist_c.id]["servicesCount"] == 1
    assert perf_by_id[stylist_c.id]["commissionEarned"] == 120.0

    # Verify refund reverses each stylist cleanly without leaving residual credits
    refund_res = client.post(
        f"/api/v1/invoices/{inv['id']}/refund",
        headers=hdr_mgr,
        json={"reason": "Customer requested refund"},
    )
    assert refund_res.status_code == 200

    staff_after_refund = {s["id"]: s for s in client.get("/api/v1/staff", headers=hdr_mgr).json()}
    for sid in (stylist_a.id, stylist_b.id, stylist_c.id):
        assert staff_after_refund[sid]["todayRevenue"] == 0.0
        assert staff_after_refund[sid]["todayServicesCount"] == 0
        assert staff_after_refund[sid]["totalServicesCompleted"] == 0
