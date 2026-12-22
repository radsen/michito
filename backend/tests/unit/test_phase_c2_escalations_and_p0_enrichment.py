from unittest.mock import MagicMock, patch
import pytest

from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
from src.adapters.db.models import CompanyModel
from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.harvesters.google_places_discovery_adapter import (
    GooglePlacesDiscoveryAdapter,
)
from src.application.services.ai_model_router import AIModelRouter
from src.application.services.lakehouse_enricher_service import LakehouseEnricherService
from src.application.services.runtime_settings_service import RuntimeSettingsService


@pytest.fixture
def tmp_adapter(tmp_path):
    db_file = tmp_path / "phase_c2_test.db"
    adapter = SqlOrderAdapter(database_url=f"sqlite:///{db_file}")
    # Bind fresh RuntimeSettingsService singleton to isolated DB
    rt = RuntimeSettingsService.get_instance(sql_adapter=adapter)
    rt.bind_adapter(adapter)
    rt.invalidate_cache()
    return adapter


def test_ai_model_router_fires_single_deduplicated_outage_alert_when_all_models_cool():
    router = AIModelRouter(cooldown_seconds=300.0)
    ladder = ["gemini-a", "gemini-b", "gemini-c"]

    with patch.object(router, "get_configured_ladder", return_value=ladder), \
         patch("src.adapters.alerts.webhook_alert_adapter.WebhookAlertAdapter.send_ai_outage_hitl_alert") as mock_alert:
        # 1st and 2nd failures leave healthy models available -> NO alert yet
        router.record_failure("gemini-a", status_code=503, reason="overloaded")
        router.record_failure("gemini-b", status_code=429, reason="quota")
        mock_alert.assert_not_called()

        # 3rd failure exhausts entire ladder -> fires 1 P1 outage alert
        router.record_failure("gemini-c", status_code=503, reason="unavailable")
        assert mock_alert.call_count == 1
        kwargs = mock_alert.call_args.kwargs
        assert set(kwargs["cooling_models"]) == set(ladder)
        assert kwargs["last_status_code"] == 503

        # Immediate repeat failure within 15-min dedup window -> still 1 alert
        router.record_failure("gemini-c", status_code=503, reason="still down")
        assert mock_alert.call_count == 1


def test_webhook_escalation_cards_link_directly_to_admin_live_controls(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TESTING", "0")
    monkeypatch.setenv("FRONTEND_URL", "https://michito.app")
    adapter = WebhookAlertAdapter(hitl_webhook_url="https://hooks.slack.com/services/T/B/X")

    captured_payloads = []

    class FakeResp:
        status_code = 200

    def fake_post(url, json=None, headers=None, timeout=None):
        captured_payloads.append(json)
        return FakeResp()

    with patch("src.adapters.alerts.webhook_alert_adapter.requests.post", side_effect=fake_post):
        ok1 = adapter.send_budget_cap_hitl_alert(
            service_name="Google Places API (New)",
            cap_scope="DAILY",
            daily_used=30,
            daily_cap=30,
            monthly_used=120,
            monthly_cap=900,
            country="CO",
            query_preview="lockers Medellin",
        )
        ok2 = adapter.send_ai_outage_hitl_alert(
            cooling_models=["gemini-3-flash-preview", "gemini-3.1-flash-lite"],
            last_status_code=503,
            last_reason="Service Unavailable",
        )

    assert ok1 is True and ok2 is True
    assert "https://michito.app/admin" in captured_payloads[0]["text"]
    assert "places_allow_paid_overage" in captured_payloads[0]["text"]
    assert "https://michito.app/admin" in captured_payloads[1]["text"]
    assert "ai_model_ladder" in captured_payloads[1]["text"]


def test_places_lookup_single_company_respects_toggle_cap_and_name_match(tmp_adapter):
    rt = RuntimeSettingsService.get_instance(sql_adapter=tmp_adapter)
    places = GooglePlacesDiscoveryAdapter(api_key="fake-key", sql_adapter=tmp_adapter)

    # Default enricher_enable_p0_places=False -> $0.00 (no API call)
    with patch.object(places, "_execute_text_search") as mock_search:
        res_off = places.lookup_single_company(legal_name="ACME LOGISTICA SAS", city="Medellín", country="CO")
        assert res_off is None
        mock_search.assert_not_called()

    # Enable P0 Places with daily cap = 1
    rt.update("enricher_enable_p0_places", True, updated_by="test")
    rt.update("enricher_p0_places_daily_cap", 1, updated_by="test")

    mock_payload = {
        "places": [
            {
                "id": "p_wrong",
                "displayName": {"text": "Panaderia La Esquina"},
                "businessStatus": "OPERATIONAL",
                "websiteUri": "https://panaderia.com",
            },
            {
                "id": "p_right",
                "displayName": {"text": "Acme Logistica Medellin"},
                "businessStatus": "OPERATIONAL",
                "websiteUri": "https://acmelogistica.com.co",
                "internationalPhoneNumber": "+57 300 555 1212",
            },
        ]
    }
    with patch.object(places, "_execute_text_search", return_value=mock_payload) as mock_search:
        match = places.lookup_single_company(legal_name="ACME LOGISTICA SAS", city="Medellín", country="CO")
        assert match is not None
        assert match["website_url"] == "https://acmelogistica.com.co"
        assert match["phone"] == "+57 300 555 1212"
        assert mock_search.call_count == 1

        # 2nd call hits enricher_p0_places_daily_cap=1 -> blocked at $0.00
        blocked = places.lookup_single_company(legal_name="OTRA EMPRESA SAS", city="Bogotá", country="CO")
        assert blocked is None
        assert mock_search.call_count == 1


def test_lakehouse_enricher_stage3_p0_places_website_and_no_website_confirmation(tmp_adapter):
    with tmp_adapter._get_session() as session:
        session.add_all(
            [
                CompanyModel(
                    company_id="CO_900555111",
                    tax_id="900555111",
                    country="CO",
                    legal_name="ACME LOGISTICA SAS",
                    clean_name="acme logistica sas",
                    municipality="Medellín",
                    enrichment_priority=100,
                    enrichment_status="pending",
                ),
                CompanyModel(
                    company_id="DO_131888999",
                    tax_id="131888999",
                    country="DO",
                    legal_name="TALLER CARIBE SRL",
                    clean_name="taller caribe srl",
                    municipality="Santo Domingo",
                    enrichment_priority=100,
                    enrichment_status="pending",
                ),
                CompanyModel(
                    company_id="CO_900111000",
                    tax_id="900111000",
                    country="CO",
                    legal_name="BAJA PRIORIDAD SAS",
                    clean_name="baja prioridad sas",
                    municipality="Cali",
                    enrichment_priority=10,
                    enrichment_status="pending",
                ),
            ]
        )
        session.commit()

    fake_places = MagicMock()

    def fake_lookup(legal_name="", trade_name="", city="", country="CO"):
        if "ACME" in legal_name:
            return {
                "matched_name": "Acme Logistica",
                "website_url": "https://acmelogistica.com.co",
                "phone": "+57 300 111 2222",
            }
        if "TALLER" in legal_name:
            return {
                "matched_name": "Taller Caribe",
                "website_url": "",
                "phone": "+1 809-555-3344",
            }
        return None

    fake_places.lookup_single_company.side_effect = fake_lookup

    fake_auditor = MagicMock()
    fake_auditor.audit_and_extract.return_value = (
        True,
        "https://acmelogistica.com.co",
        "OK",
        {
            "primary_email": "contacto@acmelogistica.com.co",
            "primary_phone": "+57 300 111 2222",
            "business_evidence": {"business_summary": "Soluciones logísticas en Medellín"},
        },
    )

    enricher = LakehouseEnricherService(
        sql_adapter=tmp_adapter,
        dns_checker=lambda host: (False, ""),  # Force Stage 2 DNS miss
        mx_resolver=lambda dom: "aspmx.l.google.com",
        auditor_factory=lambda: fake_auditor,
        places_adapter=fake_places,
    )

    # 1. P0 company with Places website -> enriched via Stage 3 + WebsiteAuditor
    res_web = enricher.enrich_single_company(
        {
            "company_id": "CO_900555111",
            "tax_id": "900555111",
            "country": "CO",
            "legal_name": "ACME LOGISTICA SAS",
            "municipality": "Medellín",
            "enrichment_priority": 100,
        }
    )
    assert res_web["outcome"] == "enriched_google_places"
    assert res_web["website_url"] == "https://acmelogistica.com.co"
    assert res_web["email"] == "contacto@acmelogistica.com.co"

    # 2. P0 company confirmed on Places with phone and NO website -> no_website_confirmed
    res_noweb = enricher.enrich_single_company(
        {
            "company_id": "DO_131888999",
            "tax_id": "131888999",
            "country": "DO",
            "legal_name": "TALLER CARIBE SRL",
            "municipality": "Santo Domingo",
            "enrichment_priority": 100,
        }
    )
    assert res_noweb["outcome"] == "no_website_confirmed"
    assert res_noweb["proof_method"] == "google_places_no_website"
    assert res_noweb["phone"] == "+1 809-555-3344"

    # 3. Non-P0 company (priority=10) MUST NOT invoke Stage 3 Google Places
    calls_before = fake_places.lookup_single_company.call_count
    res_low = enricher.enrich_single_company(
        {
            "company_id": "CO_900111000",
            "tax_id": "900111000",
            "country": "CO",
            "legal_name": "BAJA PRIORIDAD SAS",
            "municipality": "Cali",
            "enrichment_priority": 10,
        }
    )
    assert res_low["outcome"] == "exhausted_90d"
    assert fake_places.lookup_single_company.call_count == calls_before
