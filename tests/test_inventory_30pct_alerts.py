from app.core.models import CustomerModel, InventoryModel


def test_inventory_below_30_percent_alerts_and_resets_on_restock(client, seed_test_data):
    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}

    create_res = client.post(
        "/api/v1/inventory",
        headers=hdr_mgr,
        json={
            "name": "Keratin Elixir",
            "sku": "KER-100",
            "category": "Hair Care",
            "usageType": "consumable",
            "currentStock": 100,
            "unit": "ml",
            "costPrice": 200.0,
            "sellingPrice": 500.0,
        },
    )
    assert create_res.status_code == 200
    created = create_res.json()
    item_id = created["id"]
    assert created["currentStock"] == 100
    assert created["baselineStock"] == 100
    assert created["stockPercentage"] == 100
    assert created["isLowStock"] is False
    assert created["lowStockMessage"] is None

    # Deduct to exactly 30% remaining -> NOT below 30% yet
    at_30 = client.post(
        f"/api/v1/inventory/{item_id}/adjust-stock",
        headers=hdr_mgr,
        json={"change": -70, "reason": "service_consumption"},
    )
    assert at_30.status_code == 200
    body_30 = at_30.json()
    assert body_30["currentStock"] == 30
    assert body_30["baselineStock"] == 100
    assert body_30["stockPercentage"] == 30
    assert body_30["isLowStock"] is False
    assert body_30["lowStockMessage"] is None

    # Deduct 1 more unit -> 29% remaining (< 30%) -> triggers running-out-of-stock alert
    at_29 = client.post(
        f"/api/v1/inventory/{item_id}/adjust-stock",
        headers=hdr_mgr,
        json={"change": -1, "reason": "service_consumption"},
    )
    assert at_29.status_code == 200
    body_29 = at_29.json()
    assert body_29["currentStock"] == 29
    assert body_29["baselineStock"] == 100
    assert body_29["stockPercentage"] == 29
    assert body_29["isLowStock"] is True
    assert body_29["lowStockMessage"] is not None
    assert "Keratin Elixir is running out of stock" in body_29["lowStockMessage"]
    assert "29% left" in body_29["lowStockMessage"]

    # Bootstrap and AI low-stock endpoint reflect the alert
    boot = client.get("/api/v1/bootstrap", headers=hdr_mgr).json()
    boot_item = next(i for i in boot["inventory"] if i["id"] == item_id)
    assert boot_item["isLowStock"] is True
    assert "running out of stock" in boot_item["lowStockMessage"]

    ai_low = client.get("/api/v1/ai/inventory/low-stock", headers=hdr_mgr)
    assert ai_low.status_code == 200
    low_ids = {row["item_id"] for row in ai_low.json().get("items", [])}
    assert item_id in low_ids

    # Restock back to 200 raises baselineStock to 200 and clears low-stock flag
    restocked = client.post(
        f"/api/v1/inventory/{item_id}/adjust-stock",
        headers=hdr_mgr,
        json={"change": 171, "reason": "manual_restock"},
    )
    assert restocked.status_code == 200
    body_restocked = restocked.json()
    assert body_restocked["currentStock"] == 200
    assert body_restocked["baselineStock"] == 200
    assert body_restocked["stockPercentage"] == 100
    assert body_restocked["isLowStock"] is False
    assert body_restocked["lowStockMessage"] is None

    # Deduct 141 out of 200 -> 59 left (29.5% < 30%) -> triggers alert relative to 200
    at_59 = client.post(
        f"/api/v1/inventory/{item_id}/adjust-stock",
        headers=hdr_mgr,
        json={"change": -141, "reason": "service_consumption"},
    )
    assert at_59.status_code == 200
    body_59 = at_59.json()
    assert body_59["currentStock"] == 59
    assert body_59["baselineStock"] == 200
    assert body_59["isLowStock"] is True
    assert "running out of stock" in body_59["lowStockMessage"]


def test_pos_sale_deduction_preserves_baseline_and_triggers_30pct_alert(
    client, seed_test_data, db_session
):
    hdr_mgr = {"Authorization": f"Bearer {seed_test_data['token_mgr_a']}"}
    salon_a = seed_test_data["salon_a"]

    prod = client.post(
        "/api/v1/inventory",
        headers=hdr_mgr,
        json={
            "name": "Argan Glow Serum",
            "sku": "ARG-10",
            "category": "Retail",
            "usageType": "retail",
            "currentStock": 10,
            "unit": "bottles",
            "sellingPrice": 800.0,
        },
    ).json()

    customer = CustomerModel(
        id="cst_inv_pos",
        salon_id=salon_a.id,
        name="Rhea Sharma",
        phone="+919822211100",
    )
    db_session.add(customer)
    db_session.commit()

    # Selling 7 leaves 3 (30%) -> still safe; sell 8 leaves 2 (20% < 30%) -> running out
    inv_res = client.post(
        "/api/v1/invoices",
        headers=hdr_mgr,
        json={
            "customerId": customer.id,
            "customerName": customer.name,
            "customerPhone": customer.phone,
            "items": [
                {
                    "id": prod["id"],
                    "productId": prod["id"],
                    "name": prod["name"],
                    "type": "product",
                    "price": 800.0,
                    "quantity": 8,
                }
            ],
            "paymentMethod": "UPI",
        },
    )
    assert inv_res.status_code == 200

    items = client.get("/api/v1/inventory", headers=hdr_mgr).json()
    updated = next(i for i in items if i["id"] == prod["id"])
    assert updated["currentStock"] == 2
    assert updated["baselineStock"] == 10
    assert updated["stockPercentage"] == 20
    assert updated["isLowStock"] is True
    assert "Argan Glow Serum is running out of stock" in updated["lowStockMessage"]
