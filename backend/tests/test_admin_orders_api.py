import os
import pytest
from fastapi.testclient import TestClient

# Mock the admin api key before importing the app
os.environ["ADMIN_API_KEY"] = "super-secret-admin"
os.environ["TESTING"] = "1"
os.environ["TEST_DATABASE_URL"] = "sqlite:///:memory:"

from src.entrypoints.api.main import app, sql_adapter
from src.adapters.db.models import OrderModel
from datetime import datetime, timezone

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_test_db():
    # Clear the orders table
    with sql_adapter._get_session() as session:
        session.query(OrderModel).delete()
        session.commit()
    yield

def test_admin_orders_unauthorized():
    # AC-1: missing or wrong key
    response = client.get("/api/v1/admin/orders")
    assert response.status_code == 401
    
    response = client.get("/api/v1/admin/orders", headers={"X-Admin-Api-Key": "wrong-key"})
    assert response.status_code == 401

def test_admin_orders_authorized_and_economics():
    # AC-2 & AC-3: create orders and verify correctly calculated fields
    
    # Order 1: High Yield, COP currency
    # gross_revenue_cop = 5000000 / 100.0 = 50000.0
    # estimated_api_cost_cop = 5000.0
    # net_margin_cop = 50000.0 - 5000.0 = 45000.0
    # net_margin_pct = (45000.0 / 50000.0) * 100 = 90.0%
    # yield_pct = (150 / 200) * 100 = 75.0%
    order1 = sql_adapter.create_order(
        client_name="Test Client 1",
        client_email="client1@test.com",
        campaign_id="camp-1",
        tier=1,
        limit=200,
        currency="COP",
        country="CO"
    )
    with sql_adapter._get_session() as session:
        o1 = session.query(OrderModel).filter_by(order_id=order1["order_id"]).first()
        o1.payment_status = "paid"
        o1.payment_amount_in_cents = 5000000
        o1.status = "completed"
        o1.verified_yield = 150
        o1.metrics = {"api_cost": 5000.0}
        o1.created_at = datetime(2023, 1, 1, tzinfo=timezone.utc)
        session.commit()

    # Order 2: Low Yield, Non-COP currency
    # gross_revenue_cop = 1000 (no division)
    # api_cost = 200.0
    # net_margin = 800.0
    # net_margin_pct = 80.0%
    # yield = (0 / 50) = 0.0%
    order2 = sql_adapter.create_order(
        client_name="Test Client 2",
        client_email="client2@test.com",
        campaign_id="camp-2",
        tier=2,
        limit=50,
        currency="USD",
        country="US"
    )
    with sql_adapter._get_session() as session:
        o2 = session.query(OrderModel).filter_by(order_id=order2["order_id"]).first()
        o2.payment_status = "pending"
        o2.payment_amount_in_cents = 1000
        o2.status = "failed"
        o2.delivery_total_qualified = 0
        o2.verified_yield = 0
        o2.metrics = {"api_cost": 200.0}
        o2.created_at = datetime(2023, 1, 2, tzinfo=timezone.utc)
        session.commit()

    response = client.get("/api/v1/admin/orders", headers={"X-Admin-Api-Key": "super-secret-admin"})
    assert response.status_code == 200
    data = response.json()
    
    assert data["status"] == "success"
    assert data["count"] == 2
    
    # orders should be ordered by created_at desc (newest first)
    # So Order 2 first, Order 1 second
    orders = data["orders"]
    assert orders[0]["order_id"] == order2["order_id"]
    assert orders[1]["order_id"] == order1["order_id"]

    # Check Order 1 unit economics
    o1_res = orders[1]
    assert o1_res["gross_revenue_cop"] == 50000.0
    assert o1_res["estimated_api_cost_cop"] == 5000.0
    assert o1_res["net_margin_cop"] == 45000.0
    assert o1_res["net_margin_pct"] == 90.0
    assert o1_res["yield_pct"] == 75.0

    # Check Order 2 unit economics
    o2_res = orders[0]
    assert o2_res["gross_revenue_cop"] == 1000.0
    assert o2_res["estimated_api_cost_cop"] == 200.0
    assert o2_res["net_margin_cop"] == 800.0
    assert o2_res["net_margin_pct"] == 80.0
    assert o2_res["yield_pct"] == 0.0

    # Check summary
    summary = data["summary"]
    assert summary["total_orders"] == 2
    assert summary["paid_orders"] == 1
    assert summary["pending_hitl_orders"] == 0
    assert summary["failed_orders"] == 1
    assert summary["total_gross_revenue_cop"] == 51000.0
    assert summary["total_estimated_cost_cop"] == 5200.0
    assert summary["total_net_margin_cop"] == 45800.0
    assert summary["avg_yield_pct"] == 75.0  # Only Order 1 has yield > 0, so average of [75.0]

def test_admin_orders_filtering():
    order1 = sql_adapter.create_order(client_name="c1", client_email="e1@test.com", campaign_id="camp", country="MX")
    with sql_adapter._get_session() as session:
        o1 = session.query(OrderModel).filter_by(order_id=order1["order_id"]).first()
        o1.status = "pending_hitl"
        session.commit()

    order2 = sql_adapter.create_order(client_name="c2", client_email="e2@test.com", campaign_id="camp", country="CO")

    # Filter by country
    response = client.get("/api/v1/admin/orders?country=MX", headers={"X-Admin-Api-Key": "super-secret-admin"})
    data = response.json()
    assert data["count"] == 1
    assert data["orders"][0]["country"] == "MX"

    # Filter by status
    response = client.get("/api/v1/admin/orders?status=pending_hitl", headers={"X-Admin-Api-Key": "super-secret-admin"})
    data = response.json()
    assert data["count"] == 1
    assert data["orders"][0]["status"] == "pending_hitl"

    # Filter by limit
    sql_adapter.create_order(client_name="c3", client_email="e3@test.com", campaign_id="camp", country="PE")
    response = client.get("/api/v1/admin/orders?limit=2", headers={"X-Admin-Api-Key": "super-secret-admin"})
    data = response.json()
    assert data["count"] == 2
