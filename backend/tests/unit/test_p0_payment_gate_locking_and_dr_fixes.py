"""
Regression tests for Phase A P0 Country-Agnostic Platform Fixes:
1. Pre-payment gate: zero Wompi integrity signature on intake_submitted / 0-yield / missing deliverables.
2. Self-healing sweeper never flips 0-yield unpaid orders to awaiting_payment.
3. Atomic mark_processing CAS lock, queue exclusion of pending_hitl_review even when paid,
   and 1-open-ticket HITL deduplication per order.
4. Download endpoint returns 409 Conflict on pending_hitl_review / processing without inline harvesting.
5. Country-agnostic national scope parser (CO, DO, EC, etc.) & honest depth probe (no hardcoded 35/200).
"""

import hashlib
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.adapters.db.models import OrderModel
from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.application.services.location_taxonomy_service import is_national_scope_request


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    db_path = tmp_path / "p0_regression.db"
    db_url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("WOMPI_INTEGRITY_SECRET", "test_p0_secret_key")
    monkeypatch.setenv("WOMPI_PUBLIC_KEY", "pub_test_p0_key")

    adapter = SqlOrderAdapter(database_url=db_url)

    import src.entrypoints.api.main as api_main
    monkeypatch.setattr(api_main, "sql_adapter", adapter)

    client = TestClient(api_main.app)
    return client, adapter, api_main


def test_no_wompi_signature_when_zero_yield_or_intake_submitted(isolated_env):
    client, adapter, _ = isolated_env

    # 1. intake_submitted order (0 yield, no files) MUST NOT receive a signature
    ord_intake = adapter.create_order(
        client_name="Andres Londoño",
        client_email="auxiliar.operaciones@tinkko.com",
        client_phone="+573001234567",
        campaign_id="lockers_dr",
        city="Nacional",
        country="DO",
        currency="DOP",
        limit=100,
        status="intake_submitted",
        payment_amount_in_cents=27659200,
    )
    r1 = client.get(f"/api/v1/orders/{ord_intake['order_id']}")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["payable"] is False
    assert d1["integrity_signature"] == ""
    assert d1["payment"]["integrity_signature"] == ""

    # 2. awaiting_payment order with 0 yield or missing deliverables MUST NOT receive a signature
    ord_zero = adapter.create_order(
        client_name="Buyer Zero",
        client_email="zero@example.com",
        client_phone="+573001234567",
        campaign_id="test_zero",
        city="Quito",
        country="EC",
        currency="USD",
        limit=50,
        status="awaiting_payment",
        payment_amount_in_cents=5000,
        verified_yield=0,
        delivery_total_qualified=0,
    )
    r2 = client.get(f"/api/v1/orders/{ord_zero['order_id']}")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["payable"] is False
    assert d2["integrity_signature"] == ""

    # 3. awaiting_payment order WITH verified_yield > 0 AND csv_path MUST receive valid COP signature
    ord_valid = adapter.create_order(
        client_name="Buyer Valid",
        client_email="valid@example.com",
        client_phone="+573001234567",
        campaign_id="test_valid",
        city="Medellín",
        country="CO",
        currency="COP",
        limit=10,
        status="awaiting_payment",
        payment_amount_in_cents=6200000,
        verified_yield=10,
        delivery_total_qualified=10,
    )
    with adapter._get_session() as session:
        row = session.get(OrderModel, ord_valid["order_id"])
        assert row is not None
        row.delivery_csv_path = "/tmp/valid_prospects.csv"
        session.commit()
    r3 = client.get(f"/api/v1/orders/{ord_valid['order_id']}")
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["payable"] is True
    expected = hashlib.sha256(
        f"{ord_valid['order_id']}6200000COPtest_p0_secret_key".encode("utf-8")
    ).hexdigest()
    assert d3["integrity_signature"] == expected
    assert d3["payment"]["integrity_signature"] == expected


def test_stuck_unpaid_order_sweeper_never_flips_zero_yield_to_awaiting_payment(isolated_env):
    client, adapter, _ = isolated_env

    ord_stuck = adapter.create_order(
        client_name="Stuck Buyer",
        client_email="stuck@example.com",
        client_phone="+573001234567",
        campaign_id="stuck_dr",
        city="Nacional",
        country="DO",
        currency="DOP",
        limit=50,
        status="processing",
        payment_amount_in_cents=140000,
        verified_yield=0,
        delivery_total_qualified=0,
        delivery_sample_teaser=[{"company_name": "Preview Only"}],
    )
    oid = ord_stuck["order_id"]

    # Backdate started_processing_at by 15 minutes
    old_ts = datetime.now(timezone.utc) - timedelta(minutes=15)
    with adapter._get_session() as session:
        obj = session.get(OrderModel, oid)
        assert obj is not None
        obj.started_processing_at = old_ts
        obj.created_at = old_ts
        session.commit()

    # 1. SQL sweeper MUST move unpaid 0-yield order to pending_hitl_review (NEVER awaiting_payment)
    adapter.recover_stuck_processing_orders(max_processing_minutes=5)
    refreshed = adapter.get_order(oid)
    assert refreshed is not None
    assert refreshed["status"] == "pending_hitl_review"

    # 2. API GET sweeper (>180s stuck) MUST also move unpaid 0-yield order to pending_hitl_review
    ord_api_stuck = adapter.create_order(
        client_name="Stuck API Buyer",
        client_email="stuck2@example.com",
        client_phone="+573001234567",
        campaign_id="stuck_api",
        city="Santo Domingo",
        country="DO",
        currency="DOP",
        limit=50,
        status="processing",
        payment_amount_in_cents=140000,
        verified_yield=0,
        delivery_sample_teaser=[{"company_name": "Preview Only"}],
    )
    oid2 = ord_api_stuck["order_id"]
    with adapter._get_session() as session:
        obj2 = session.get(OrderModel, oid2)
        assert obj2 is not None
        obj2.started_processing_at = old_ts
        obj2.created_at = old_ts
        session.commit()

    res = client.get(f"/api/v1/orders/{oid2}")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "pending_hitl_review"
    assert body["payable"] is False
    assert body["integrity_signature"] == ""


def test_mark_processing_atomic_lock_and_hitl_deduplication(isolated_env):
    _, adapter, _ = isolated_env

    ord_obj = adapter.create_order(
        client_name="Lock Buyer",
        client_email="lock@example.com",
        client_phone="+573001234567",
        campaign_id="lock_test",
        city="Santo Domingo",
        country="DO",
        currency="DOP",
        limit=50,
        status="queued",
        payment_amount_in_cents=140000,
    )
    oid = ord_obj["order_id"]

    # First lock acquisition succeeds; immediate concurrent re-acquisition MUST fail
    assert adapter.mark_processing(oid) is True
    assert adapter.mark_processing(oid) is False

    # Transition to pending_hitl_review while payment_status is approved (incident scenario)
    adapter.mark_pending_hitl_review(oid, reason="0 verified leads — analyst audit")
    with adapter._get_session() as session:
        row = session.get(OrderModel, oid)
        assert row is not None
        row.payment_status = "approved"
        session.commit()

    # mark_processing MUST reject pending_hitl_review
    assert adapter.mark_processing(oid) is False

    # fetch_queued_orders MUST skip pending_hitl_review even when payment_status == "approved"
    queued_ids = [o["order_id"] for o in adapter.fetch_queued_orders(limit=20)]
    assert oid not in queued_ids

    # HITL deduplication: 3 calls for the same order -> strictly 1 open review item
    h1 = adapter.create_hitl_review_item(
        order_id=oid, triggers=["zero_yield"], country="DO", city="Nacional", requested_limit=50, delivered_count=0
    )
    h2 = adapter.create_hitl_review_item(
        order_id=oid, triggers=["zero_yield", "low_yield"], country="DO", city="Nacional", requested_limit=50, delivered_count=0
    )
    h3 = adapter.create_hitl_review_item(
        order_id=oid, triggers=["zero_yield"], country="DO", city="Nacional", requested_limit=50, delivered_count=0
    )

    assert h1["already_open"] is False
    assert h2["already_open"] is True
    assert h3["already_open"] is True
    assert h1["review_id"] == h2["review_id"] == h3["review_id"]
    assert h3["summary_payload"]["duplicate_attempts"] == 2

    open_items = [i for i in adapter.list_hitl_review_items(status="open") if i["order_id"] == oid]
    assert len(open_items) == 1


def test_download_returns_409_when_pending_hitl_or_processing(isolated_env):
    client, adapter, _ = isolated_env

    ord_obj = adapter.create_order(
        client_name="Paid Held Buyer",
        client_email="held@example.com",
        client_phone="+573001234567",
        campaign_id="held_test",
        city="Santo Domingo",
        country="DO",
        currency="DOP",
        limit=50,
        status="pending_hitl_review",
        payment_amount_in_cents=27659200,
    )
    oid = ord_obj["order_id"]
    with adapter._get_session() as session:
        row = session.get(OrderModel, oid)
        assert row is not None
        row.payment_status = "approved"
        session.commit()

    with patch("src.entrypoints.workers.order_worker_daemon.OrderWorkerDaemon.process_order") as mock_proc:
        res = client.get(f"/api/v1/orders/{oid}/download/csv")
        assert res.status_code == 409
        mock_proc.assert_not_called()


def test_country_agnostic_national_scope_and_honest_depth_probe(isolated_env):
    client, _, _ = isolated_env

    # Country-agnostic national phrases across DO, EC, CO, MX, EN
    dr_prompt = (
        "Deseo 100 proveedores en el pais de la republica dominicana que vendan "
        "lockers o casilleros para empresa, estos proveedores pueden estar en cualquier parte de la republica dominicana"
    )
    assert is_national_scope_request(city="Santo Domingo", text=dr_prompt) is True
    assert is_national_scope_request(city="Quito", text="Necesito distribuidores en todo Ecuador") is True
    assert is_national_scope_request(city="Bogotá", text="Proveedores a nivel nacional en Colombia") is True
    assert is_national_scope_request(city="CDMX", text="Suppliers anywhere in Mexico nationwide") is True
    assert is_national_scope_request(city="Medellín", text="Proveedores de lockers en Medellín") is False

    # Honest depth probe for DR (no hardcoded 35 / 200 fake counts)
    res = client.post(
        "/api/v1/prospecting/probe-depth",
        json={"prompt": dr_prompt, "city": "Santo Domingo", "country": "DO"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["country"] == "DO"
    assert data["target_city"] == "Nacional"
    assert data["sample_size"] == 0
    assert data["national_sample_size"] == 0
    assert data["recommended_max"] == 100


def test_job_runner_preserves_pending_hitl_and_does_not_steal_atomic_lock(isolated_env):
    """
    Verifies the exact ord_20261204_f595c7 job_runner regression:
    1. job_runner must NOT pre-set status='processing' before daemon.process_order() acquires mark_processing().
    2. When daemon holds a 0-yield order in 'pending_hitl_review', job_runner MUST keep it in
       'pending_hitl_review' and NEVER overwrite status='awaiting_payment' or send a payment email.
    """
    _, adapter, _ = isolated_env
    import src.entrypoints.workers.job_runner as jr

    ord_obj = adapter.create_order(
        client_name="Tinkko DR Test",
        client_email="dr@tinkko.com",
        client_phone="+573001234567",
        campaign_id="lockers_dr_jr",
        city="Nacional",
        country="DO",
        currency="DOP",
        limit=50,
        status="intake_submitted",
        payment_amount_in_cents=140000,
    )
    oid = ord_obj["order_id"]

    def fake_process_order(self, order):
        # Must succeed acquiring the atomic CAS lock!
        assert self.order_repository.mark_processing(order["order_id"]) is True
        # Simulate 0 verified leads -> hold in pending_hitl_review
        self.order_repository.mark_pending_hitl_review(order["order_id"], reason="0 verified leads")
        return True

    with patch.object(jr, "SqlOrderAdapter", return_value=adapter), \
         patch("src.entrypoints.workers.order_worker_daemon.OrderWorkerDaemon.process_order", fake_process_order), \
         patch("src.entrypoints.workers.job_runner.OmnichannelDeliveryAdapter") as mock_delivery:
        ok = jr.run_batch_job(oid)
        assert ok is True
        mock_delivery.return_value.send_ready_for_review_notification.assert_not_called()

    final_ord = adapter.get_order(oid)
    assert final_ord is not None
    assert final_ord["status"] == "pending_hitl_review"
    assert final_ord["deliverables_ready"] is False


def test_probe_depth_does_not_block_on_slow_adapter_and_purges_stopwords(isolated_env):
    """
    Verifies that a slow/hung statutory count probe (e.g. RUES SODA taking >10s)
    never blocks POST /api/v1/prospecting/probe-depth past its 5.5s budget,
    and conversational words ('deseo', 'pueden', 'estar') are purged from keywords.
    """
    import time as _time
    client, adapter, _ = isolated_env

    # Seed 4 national DR companies to test clean national advice copy
    adapter.upsert_registry_companies(
        [
            {"tax_id": f"13100000{i}", "legal_name": f"Lockers Caribe {i} SRL", "municipality": "Nacional", "business_summary": "Venta de lockers"}
            for i in range(1, 5)
        ],
        country="DO",
    )

    r_do = client.post(
        "/api/v1/prospecting/probe-depth",
        json={
            "prompt": "Deseo 100 proveedores que puedan estar en cualquier parte de la republica dominicana vendiendo lockers",
            "city": "Santo Domingo",
            "country": "DO",
        },
    )
    assert r_do.status_code == 200
    d_do = r_do.json()
    assert d_do["target_city"] == "Nacional"
    assert d_do["sample_size"] == 4
    assert "seleccionar Cobertura Nacional" not in d_do["advice_message"]
    kws_lower = [k.lower() for k in d_do["keywords"]]
    for noise in ("deseo", "pueden", "puedan", "estar"):
        assert noise not in kws_lower

    # Simulate RUES hanging for 12s while SECOP returns 18 immediately -> total latency < 7s
    def slow_rues(*args, **kwargs):
        _time.sleep(12)
        return 999

    t0 = _time.time()
    with patch("src.adapters.registries.colombia.rues_soda_adapter.RuesSodaAdapter.count_candidates", side_effect=slow_rues), \
         patch("src.adapters.registries.colombia.secop_harvester_adapter.SecopHarvesterAdapter.count_candidates", return_value=18), \
         patch("src.adapters.registries.colombia.supersociedades_soda_adapter.SupersociedadesSodaAdapter.count_candidates", return_value=12):
        r_co = client.post(
            "/api/v1/prospecting/probe-depth",
            json={
                "prompt": "Necesito proveedores autorizados de productos Logitech camaras videoconferencia en Medellin",
                "city": "Medellín",
                "country": "CO",
            },
        )
    elapsed = _time.time() - t0
    assert r_co.status_code == 200
    assert elapsed < 7.5
    assert r_co.json()["sample_size"] == 18


def test_sector_agnostic_no_website_prompt_strips_hallucinated_keywords():
    from src.application.services.brief_parser_service import (
        BriefParserService,
        is_sector_agnostic_prompt,
    )

    prompt = (
        "Necesito 100 empresas comerciales, industriales o de servicios activas en Medellín "
        "sin sitio web corporativo pero con teléfono y correo electrónico activo, para ofrecerles "
        "creación y hosting administrado de página web por mensualidad"
    )
    assert is_sector_agnostic_prompt(prompt) is True
    assert is_sector_agnostic_prompt("Necesito 50 constructoras sin sitio web en Medellín") is False

    svc = BriefParserService()
    svc.api_key = "fake-key"
    fake_llm_output = {
        "directionality": "vendor_to_clients",
        "website_filter": "no_website_only",
        "sectors": ["Alimentos & Bebidas"],
        "ciiu_codes": ["4690", "2511"],
        "keywords_include": ["ferreteria", "sitio web"],
        "locations": [{"country": "CO", "city": "Medellín", "allocated_leads": 100}],
        "limit": 100,
    }
    with patch.object(svc, "_parse_with_gemini_flash", return_value=fake_llm_output):
        parsed = svc.parse_brief(prompt)

    assert parsed["website_filter"] == "no_website_only"
    assert "ferreteria" not in parsed["keywords_include"]
    assert parsed["keywords_include"] == []
    assert parsed["sectors"] == ["Servicios Empresariales & Comerciales"]
