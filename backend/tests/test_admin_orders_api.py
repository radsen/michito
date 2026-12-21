import pytest
from datetime import datetime, timezone
from fastapi.testclient import TestClient

from src.entrypoints.api.main import app, sql_adapter
from src.adapters.db.models import OrderModel, HitlReviewItemModel

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_test_db(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "super-secret-admin")
    monkeypatch.setenv("TESTING", "1")
    with sql_adapter._get_session() as session:
        session.query(HitlReviewItemModel).delete()
        session.query(OrderModel).delete()
        session.commit()
    yield


def test_admin_orders_unauthorized():
    response = client.get("/api/v1/admin/orders")
    assert response.status_code == 401

    response = client.get("/api/v1/admin/orders", headers={"X-Admin-Api-Key": "wrong-key"})
    assert response.status_code == 401


def test_admin_orders_authorized_and_economics():
    # Order 1: COP currency with legacy api_cost metric
    order1 = sql_adapter.create_order(
        client_name="Test Client 1",
        client_email="client1@test.com",
        campaign_id="camp-1",
        tier=1,
        limit=200,
        currency="COP",
        country="CO",
    )
    with sql_adapter._get_session() as session:
        o1 = session.query(OrderModel).filter_by(order_id=order1["order_id"]).first()
        assert o1 is not None
        o1.payment_status = "paid"
        o1.payment_amount_in_cents = 5000000  # 50,000 COP
        o1.status = "completed"
        o1.verified_yield = 150
        o1.metrics = {"api_cost": 5000.0}
        o1.created_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        session.commit()

    # Order 2: DOP currency with financial_telemetry normalized to COP
    order2 = sql_adapter.create_order(
        client_name="Test Client 2",
        client_email="client2@test.com",
        campaign_id="camp-2",
        tier=2,
        limit=50,
        currency="DOP",
        country="DO",
    )
    with sql_adapter._get_session() as session:
        o2 = session.query(OrderModel).filter_by(order_id=order2["order_id"]).first()
        assert o2 is not None
        o2.payment_status = "pending"
        o2.payment_amount_in_cents = 40000  # RD$400 DOP
        o2.status = "failed"
        o2.delivery_total_qualified = 0
        o2.verified_yield = 0
        o2.metrics = {
            "financial_telemetry": {
                "gross_revenue_cop": 27440.0,
                "total_variable_cost_cop": 2440.0,
                "variable_costs": {
                    "gemini_brief_parsing_cop": 40.0,
                    "wompi_gateway_fee_cop": 2400.0,
                },
            }
        }
        o2.created_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
        session.commit()

    response = client.get("/api/v1/admin/orders", headers={"X-Admin-Api-Key": "super-secret-admin"})
    assert response.status_code == 200
    data = response.json()

    assert data["status"] == "success"
    assert data["count"] == 2
    assert data["pagination"] == {"page": 1, "page_size": 50, "total_items": 2, "total_pages": 1}

    # Newest first: Order 2, then Order 1
    orders = data["orders"]
    assert orders[0]["order_id"] == order2["order_id"]
    assert orders[1]["order_id"] == order1["order_id"]

    # Order 1 unit economics
    o1_res = orders[1]
    assert o1_res["gross_revenue_cop"] == 50000.0
    assert o1_res["estimated_api_cost_cop"] == 5000.0
    assert o1_res["net_margin_cop"] == 45000.0
    assert o1_res["net_margin_pct"] == 90.0
    assert o1_res["yield_pct"] == 75.0

    # Order 2 unit economics (uses TRM-normalized financial_telemetry!)
    o2_res = orders[0]
    assert o2_res["gross_revenue_cop"] == 27440.0
    assert o2_res["estimated_api_cost_cop"] == 2440.0
    assert o2_res["net_margin_cop"] == 25000.0
    assert o2_res["yield_pct"] == 0.0
    assert o2_res["variable_costs"]["wompi_gateway_fee_cop"] == 2400.0

    # Summary & analytics
    summary = data["summary"]
    assert summary["total_orders"] == 2
    assert summary["paid_orders"] == 1
    assert summary["failed_orders"] == 1
    assert summary["total_gross_revenue_cop"] == 77440.0
    assert summary["total_estimated_cost_cop"] == 7440.0
    assert summary["total_net_margin_cop"] == 70000.0
    assert summary["avg_yield_pct"] == 75.0

    analytics = data["analytics"]
    assert len(analytics["by_country"]) == 2
    assert len(analytics["by_status"]) == 2
    assert len(analytics["daily_series"]) == 2


def test_admin_orders_filtering_and_pagination():
    for i in range(5):
        o = sql_adapter.create_order(
            client_name=f"Client {i}",
            client_email=f"client{i}@example.com",
            campaign_id="camp",
            country="CO" if i < 3 else "DO",
            limit=25,
        )
        with sql_adapter._get_session() as session:
            row = session.query(OrderModel).filter_by(order_id=o["order_id"]).first()
            assert row is not None
            row.status = "pending_hitl_review" if i == 0 else "completed"
            row.payment_amount_in_cents = 1000000  # 10,000 COP each
            row.created_at = datetime(2026, 12, 1 + i, tzinfo=timezone.utc)
            session.commit()

    # Paginate page 1 (size 2) — summary must reflect all 5 orders, slice has 2!
    r1 = client.get(
        "/api/v1/admin/orders?page=1&page_size=2",
        headers={"X-Admin-Api-Key": "super-secret-admin"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["count"] == 2
    assert d1["pagination"] == {"page": 1, "page_size": 2, "total_items": 5, "total_pages": 3}
    assert d1["summary"]["total_orders"] == 5
    assert d1["summary"]["pending_hitl_orders"] == 1
    assert d1["summary"]["total_gross_revenue_cop"] == 50000.0

    # Page 3 should have 1 remaining item
    r3 = client.get(
        "/api/v1/admin/orders?page=3&page_size=2",
        headers={"X-Admin-Api-Key": "super-secret-admin"},
    )
    d3 = r3.json()
    assert d3["count"] == 1
    assert d3["pagination"]["page"] == 3

    # Country filter
    rc = client.get(
        "/api/v1/admin/orders?country=DO",
        headers={"X-Admin-Api-Key": "super-secret-admin"},
    )
    assert rc.json()["pagination"]["total_items"] == 2

    # Search filter
    rs = client.get(
        "/api/v1/admin/orders?search=client3@example.com",
        headers={"X-Admin-Api-Key": "super-secret-admin"},
    )
    assert rs.json()["pagination"]["total_items"] == 1


def test_admin_hitl_pagination_and_analytics():
    for i in range(4):
        item = sql_adapter.create_hitl_review_item(
            order_id=f"ord_hitl_{i}",
            triggers=["zero_yield"] if i < 3 else ["high_rejection_rate"],
            country="DO" if i < 2 else "CO",
            city="Santo Domingo" if i < 2 else "Medellín",
            requested_limit=50,
            delivered_count=0,
        )
        if i == 3:
            sql_adapter.resolve_hitl_review_item(item["review_id"], action="dismiss")

    r_open = client.get(
        "/api/v1/admin/hitl?status=open&page=1&page_size=2",
        headers={"X-Admin-Api-Key": "super-secret-admin"},
    )
    assert r_open.status_code == 200
    data = r_open.json()
    assert data["count"] == 2
    assert data["pagination"] == {"page": 1, "page_size": 2, "total_items": 3, "total_pages": 2}
    assert data["analytics"]["total_reviews"] == 4
    assert data["analytics"]["by_status"]["open"] == 3
    assert data["analytics"]["by_status"]["dismissed"] == 1
    assert data["analytics"]["by_trigger"][0] == {"trigger": "zero_yield", "count": 3}
