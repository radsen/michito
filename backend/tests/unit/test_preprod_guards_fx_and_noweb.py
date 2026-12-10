"""
Unit & Integration Tests for Pre-Prod Guards, Multi-Currency Slack Profitability,
and Country-Agnostic `no_website_only` Prospecting Mode.
"""

from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
from src.application.services.brief_parser_service import BriefParserService, detect_website_filter
from src.application.services.runtime_settings_service import RuntimeSettingsService
from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase
from src.domain.entities.universal_prospecting_request import (
    UniversalProspectingRequest,
    LocationAllocation,
    SearchDirectionality,
)
from src.entrypoints.workers.order_worker_daemon import OrderWorkerDaemon


def test_brief_parser_clamps_minimum_25_leads_and_detects_no_website_filter():
    parser = BriefParserService(gemini_api_key="")

    # 1. Attempting to request only 2 leads must be clamped to >= 25
    res_small = parser.parse_brief(
        "Necesito 2 proveedores de lockers en Santo Domingo",
        force_fallback=True,
    )
    assert res_small["limit"] >= 25
    assert sum(loc["allocated_leads"] for loc in res_small["locations"]) >= 25

    # 2. Country-agnostic no-website detection & meta-word stripping
    assert detect_website_filter("Busco empresas activas sin pagina web en Medellin") == "no_website_only"
    assert detect_website_filter("Active clinics without a website in Quito") == "no_website_only"
    assert detect_website_filter("Empresas con página web en Bogotá") == "require_website"
    assert detect_website_filter("Proveedores de lockers en Santo Domingo") == "any"

    res_noweb = parser.parse_brief(
        "Busco empresas constructoras activas sin pagina web en Medellin para ofrecer desarrollo web",
        force_fallback=True,
    )
    assert res_noweb["website_filter"] == "no_website_only"
    kws = [k.lower() for k in res_noweb["keywords_include"]]
    for meta in ("pagina", "página", "web", "sitio"):
        assert meta not in kws


def test_api_enforces_minimum_25_leads_per_order(tmp_path):
    db_file = tmp_path / "min_limit_test.db"
    adapter = SqlOrderAdapter(database_url=f"sqlite:///{db_file}")
    RuntimeSettingsService._instance = None
    RuntimeSettingsService.get_instance(adapter)

    from src.entrypoints.api import main as api_main
    with patch.object(api_main, "sql_adapter", adapter):
        client = TestClient(api_main.app)

        # 2 leads -> must be blocked (HTTP 400)
        r_two = client.post(
            "/api/v1/orders",
            json={
                "client": {"name": "Abuser Test", "email": "abuser@example.com"},
                "request": {"campaign_id": "universal_prospecting", "city": "Medellín", "limit": 2, "tier": 2},
            },
        )
        assert r_two.status_code == 400
        assert "25" in r_two.json()["detail"]

        # 24 leads -> still blocked
        r_24 = client.post(
            "/api/v1/orders",
            json={
                "client": {"name": "Abuser Test", "email": "abuser@example.com"},
                "request": {"campaign_id": "universal_prospecting", "city": "Medellín", "limit": 24, "tier": 2},
            },
        )
        assert r_24.status_code == 400

        # 25 leads -> accepted (HTTP 201)
        r_25 = client.post(
            "/api/v1/orders",
            json={
                "client": {"name": "Valid Buyer", "email": "buyer@example.com"},
                "request": {
                    "campaign_id": "universal_prospecting",
                    "city": "Medellín",
                    "limit": 25,
                    "tier": 2,
                    "website_filter": "no_website_only",
                },
            },
        )
        assert r_25.status_code == 201
        created = adapter.get_order(r_25.json()["order_id"])
        assert ((created.get("metrics") or {}).get("telemetry") or {}).get("website_filter") == "no_website_only"

    RuntimeSettingsService._instance = None


def test_anti_courtesy_farming_cap_blocks_second_free_gift_in_30d(tmp_path):
    db_file = tmp_path / "courtesy_cap_test.db"
    adapter = SqlOrderAdapter(database_url=f"sqlite:///{db_file}")
    RuntimeSettingsService._instance = None
    RuntimeSettingsService.get_instance(adapter)

    # First micro-batch (2 leads) -> allowed courtesy gift ($0)
    ord1 = adapter.create_order(
        client_name="Repeat Client",
        client_email="repeat@company.com",
        campaign_id="universal_prospecting",
        city="Bogotá",
        limit=25,
        country="CO",
        currency="COP",
        tier=2,
        status="intake_submitted",
    )
    assert adapter.count_recent_courtesy_orders("repeat@company.com", days=30) == 0
    adapter.complete_order(
        order_id=ord1["order_id"],
        job_result={"total_qualified": 2, "leads": []},
        amount_in_cents=0,
        allow_courtesy=True,
    )
    o1_done = adapter.get_order(ord1["order_id"])
    assert o1_done["status"] == "courtesy_delivered"
    assert adapter.count_recent_courtesy_orders("repeat@company.com", days=30) == 1

    # Second micro-batch (2 leads) within 30 days -> daemon disables courtesy & bills standard quote
    ord2 = adapter.create_order(
        client_name="Repeat Client",
        client_email="repeat@company.com",
        campaign_id="universal_prospecting",
        city="Bogotá",
        limit=25,
        country="CO",
        currency="COP",
        tier=2,
        status="intake_submitted",
    )

    mock_use_case = MagicMock()
    mock_use_case.execute.return_value = {
        "total_qualified": 2,
        "leads": [],
        "currency": "COP",
        "relevance_audit": {"total_reviewed": 5, "total_rejected": 3, "llm_calls": 1, "llm_cost_cop": 1.5},
    }
    mock_alerts = MagicMock()
    daemon = OrderWorkerDaemon(
        order_repository=adapter,
        use_case=mock_use_case,
        alert_dispatcher=mock_alerts,
    )
    with patch("src.adapters.delivery.omnichannel_delivery_adapter.OmnichannelDeliveryAdapter") as MockDeliv:
        ok = daemon.process_order(adapter.get_order(ord2["order_id"]))
        assert ok is True
        # Must NOT send courtesy gift email on 2nd micro-batch!
        MockDeliv.return_value.send_courtesy_gift_notification.assert_not_called()
        MockDeliv.return_value.send_ready_for_review_notification.assert_called_once()

    o2_done = adapter.get_order(ord2["order_id"])
    assert o2_done["status"] == "awaiting_payment"
    assert (o2_done.get("payment") or {}).get("amount_in_cents", 0) > 0

    RuntimeSettingsService._instance = None


def test_slack_financial_alert_converts_dop_and_usd_to_cop_accurately(tmp_path):
    """
    Verifies that 🇩🇴 (DOP) and 🇪🇨 (USD) orders convert gross revenue via TRM into COP
    before calculating Wompi fees and net contribution margin, instead of treating
    RD$400 DOP or $6.25 USD as 400 COP / 6 COP deficits.
    """
    db_file = tmp_path / "fx_margin_test.db"
    adapter = SqlOrderAdapter(database_url=f"sqlite:///{db_file}")
    RuntimeSettingsService._instance = None
    RuntimeSettingsService.get_instance(adapter)

    ord_do = adapter.create_order(
        client_name="Tinkko RD",
        client_email="rd@tinkko.com",
        campaign_id="universal_prospecting",
        city="Santo Domingo",
        limit=25,
        country="DO",
        currency="DOP",
        tier=2,
        offer_description="Proveedores de lockers en Republica Dominicana",
        status="intake_submitted",
    )

    mock_use_case = MagicMock()
    mock_use_case.execute.return_value = {
        "total_qualified": 4,
        "leads": [],
        "currency": "DOP",
        "country": "DO",
        "relevance_audit": {"total_reviewed": 10, "total_rejected": 6, "llm_calls": 2, "llm_cost_cop": 3.5},
    }
    mock_alerts = MagicMock()
    daemon = OrderWorkerDaemon(
        order_repository=adapter,
        use_case=mock_use_case,
        alert_dispatcher=mock_alerts,
    )

    fake_trm = MagicMock()
    fake_trm.convert.return_value = {
        "amount_in_cop": 24000,
        "rate_used": 60.0,
    }
    with patch("src.domain.services.trm_service.TrmExchangeRateService.get_instance", return_value=fake_trm), \
         patch("src.adapters.delivery.omnichannel_delivery_adapter.OmnichannelDeliveryAdapter"):
        ok = daemon.process_order(adapter.get_order(ord_do["order_id"]))
        assert ok is True

    mock_alerts.send_financial_alert.assert_called_once()
    call_kwargs = mock_alerts.send_financial_alert.call_args.kwargs
    assert call_kwargs["currency"] == "DOP"
    assert call_kwargs["gross_revenue_local"] == 400.0
    assert call_kwargs["gross_revenue_cop"] == 24000.0
    assert "PROFITABLE" in call_kwargs["audit_rating"]
    assert "DEFICIT" not in call_kwargs["audit_rating"]
    assert call_kwargs["variable_costs"]["gemini_relevance_reviewer_cop"] == 3.5

    # Verify Slack payload formatting includes both RD$ DOP and COP + 🇩🇴 flag
    wh = WebhookAlertAdapter(webhook_url="https://hooks.slack.com/services/T00/B00/XXX")
    with patch.dict("os.environ", {"ENVIRONMENT": "staging", "TESTING": "0"}), \
         patch("src.adapters.alerts.webhook_alert_adapter.requests.post") as mock_post:
        mock_post.return_value.status_code = 200
        sent = wh.send_financial_alert(
            order_id=ord_do["order_id"],
            client_email="rd@tinkko.com",
            query="Proveedores de lockers",
            location_display="Nacional (DO)",
            status="AWAITING_PAYMENT",
            gross_revenue_cop=24000.0,
            variable_costs=call_kwargs["variable_costs"],
            yield_count=4,
            audit_rating=call_kwargs["audit_rating"],
            currency="DOP",
            gross_revenue_local=400.0,
        )
        assert sent is True
        slack_text = mock_post.call_args.kwargs["json"]["text"]
        assert "🇩🇴" in slack_text
        assert "RD$ 400.00 DOP ($24,000 COP)" in slack_text
        assert "PROFITABLE" in slack_text

    RuntimeSettingsService._instance = None


def test_no_website_only_mode_rejects_live_websites_and_keeps_active_noweb_companies():
    """
    In website_filter='no_website_only' mode:
    - Companies WITH an active HTTP 200 website MUST be rejected.
    - Active companies WITHOUT a website (e.g. @gmail.com + phone + active registry)
      MUST pass and be tagged NO_WEBSITE_VERIFIED, with require_evidence=False passed
      to RelevanceReviewerService.
    """
    class _FakeLedger:
        def get_seen_nits(self, campaign=None):
            return set()
        def is_seen(self, *args, **kwargs):
            return False
        def record_nits(self, *args, **kwargs):
            pass

    class _FakeAuditor:
        last_extracted_contacts = {}
        last_extracted_evidence = {}
        def audit_and_extract(self, url, name, trust_verified_url=False):
            if "conweb.com.co" in (url or ""):
                return True, url, "Portal Activo Verificado", {"emails": [], "phones": [], "business_evidence": {"site_title": "Constructora Con Web"}}
            return False, "Sin Sitio Web Corporativo", "Sin portal web registrado", {"emails": [], "phones": []}
        def audit(self, url, name, trust_verified_url=False):
            ok, u, note, _ = self.audit_and_extract(url, name, trust_verified_url=trust_verified_url)
            return ok, u, note
        def batch_audit_and_extract(self, items, max_workers=16):
            return {}

    candidates = [
        {
            "nit": "900111222",
            "company_name": "Constructora Con Web SAS",
            "city": "Medellín",
            "department": "Antioquia",
            "phone": "+57 310 111 2222",
            "email": "gerencia@conweb.com.co",
            "website": "https://conweb.com.co/",
            "ciiu_code": "4111",
            "sector": "Construcción de edificios",
        },
        {
            "nit": "900333444",
            "company_name": "Constructora Sin Web SAS",
            "city": "Medellín",
            "department": "Antioquia",
            "phone": "+57 315 333 4444",
            "email": "constructora.sinweb@gmail.com",
            "website": "",
            "ciiu_code": "4111",
            "sector": "Construcción de edificios residenciales",
        },
    ]

    fake_reviewer = MagicMock()
    def _review_side_effect(candidates, **kwargs):
        return {
            "accepted": list(candidates),
            "rejected": [],
            "borderline": [],
            "verdicts": [
                {
                    "tax_id": c["nit"],
                    "company_name": c["company_name"],
                    "keep": True,
                    "confidence": 92,
                    "actual_ciiu": "4111",
                    "actual_sector": "Construcción de edificios",
                    "business_summary": "Constructora activa sin presencia web.",
                }
                for c in candidates
            ],
            "stats": {"calls": 1, "cost_cop": 0.5},
            "used_fallback": False,
            "systemic_negative_terms": [],
        }
    fake_reviewer.review_batch.side_effect = _review_side_effect

    uc = GenerateProspectsUseCase(
        ledger=_FakeLedger(),
        web_auditor=_FakeAuditor(),
        verify_mx_fn=lambda email: (True, "gmail-smtp-in.l.google.com"),
        mailbox_verifier=None,
        relevance_reviewer=fake_reviewer,
    )

    req = UniversalProspectingRequest(
        offer_description="Busco empresas constructoras activas sin pagina web en Medellin",
        directionality=SearchDirectionality.VENDOR_TO_CLIENTS,
        sectors=["construction_infrastructure"],
        ciiu_codes=["4111"],
        keywords_include=["constructora"],
        tier=2,
        total_leads=25,
        website_filter="no_website_only",
        locations=[LocationAllocation(country="CO", region="Antioquia", city="Medellín", allocated_leads=25)],
    )

    with patch("src.adapters.registries.colombia.secop_harvester_adapter.SecopHarvesterAdapter.fetch_candidates", return_value=candidates), \
         patch("src.adapters.harvesters.google_places_discovery_adapter.GooglePlacesDiscoveryAdapter.fetch_candidates", return_value=[]):
        res = uc.execute(universal_request=req, dry_run=True)

    returned_nits = {l["nit"] for l in res["leads"]}
    assert "900111222" not in returned_nits  # Active HTTP 200 website company MUST be excluded
    assert "900333444" in returned_nits      # Active no-website company MUST pass
    target_lead = next(l for l in res["leads"] if l["nit"] == "900333444")
    assert target_lead["website_url"] == "Sin Sitio Web Corporativo"
    assert target_lead["website_audit_status"] == "NO_WEBSITE_VERIFIED"
    assert all(l["website_audit_status"] == "NO_WEBSITE_VERIFIED" for l in res["leads"])
    # Verify RelevanceReviewerService received website_filter='no_website_only' and require_evidence=False
    rev_kwargs = fake_reviewer.review_batch.call_args.kwargs
    assert rev_kwargs["website_filter"] == "no_website_only"
    assert rev_kwargs["require_evidence"] is False


def test_api_root_redirects_to_frontend_url_when_hosted_separately():
    from src.entrypoints.api import main as api_main
    client = TestClient(api_main.app)
    with patch.dict("os.environ", {"FRONTEND_URL": "https://michito-web-prod.run.app"}), \
         patch("src.entrypoints.api.main.os.path.exists", return_value=False):
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"] == "https://michito-web-prod.run.app"

