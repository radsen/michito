"""
Unit & Integration Tests for Michito Closed-Loop Relevance Review,
Non-Destructive Lakehouse Auto-Learning, Hot-Reloadable Runtime Settings,
and Exception-Only HITL Escalations.
"""

import pytest
from unittest.mock import MagicMock
from fastapi.testclient import TestClient

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.verifiers.website_auditor import WebsiteAuditor
from src.application.services.brief_parser_service import BriefParserService
from src.application.services.relevance_reviewer_service import RelevanceReviewerService
from src.application.services.runtime_settings_service import RuntimeSettingsService
from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase
from src.adapters.registries.dominican_republic.dgcp_dr_adapter import DgcpDrAdapter
from src.entrypoints.workers.order_worker_daemon import OrderWorkerDaemon
from src.entrypoints.api.main import app


@pytest.fixture
def isolated_db(tmp_path):
    db_file = tmp_path / "test_closed_loop.db"
    adapter = SqlOrderAdapter(database_url=f"sqlite:///{db_file}")
    svc = RuntimeSettingsService.get_instance(sql_adapter=adapter)
    svc.bind_adapter(adapter)
    return adapter


def test_brief_parser_purges_geo_typos_and_emits_intent_contract():
    bp = BriefParserService()
    prompt = "100 proveedores en republicad dominicana, santo domingo Que vendan lockers para ma..."
    parsed = bp.parse_brief(prompt, force_fallback=True)

    assert parsed["country"] == "DO"
    assert parsed["city"] == "Santo Domingo"
    assert "republicad" not in parsed["keywords_include"]
    assert "vendan" not in parsed["keywords_include"]
    assert "3110" in parsed["ciiu_codes"]
    assert "4530" not in parsed["ciiu_codes"]  # No auto-parts noise
    rubric = parsed.get("reviewer_rubric") or {}
    assert "lockers" in rubric.get("must_be", [])
    assert "software" in rubric.get("must_not_be", [])


def test_dgcp_taxonomy_has_no_generic_procurement_verbs():
    all_terms = [t.lower() for terms in DgcpDrAdapter.DGCP_RUBROS_MAP.values() for t in terms]
    assert "suministro" not in all_terms
    assert "distribucion" not in all_terms
    assert "equipos" not in all_terms
    assert "lockers" in DgcpDrAdapter.DGCP_RUBROS_MAP["31"]
    assert "casilleros" in DgcpDrAdapter.DGCP_RUBROS_MAP["31"]


def test_website_auditor_extracts_business_evidence_from_html():
    html = """
    <html>
      <head>
        <title>Lockers Metálicos del Caribe SRL | Mobiliario Industrial</title>
        <meta name="description" content="Fabricación y venta de casilleros metálicos, lockers escolares y estanterías industriales en Santo Domingo." />
      </head>
      <body>
        <script>console.log("ignore me");</script>
        <h1>Casilleros y Lockers Metálicos a Medida</h1>
        <p>Más de 20 años fabricando mobiliario metálico para oficinas y colegios en República Dominicana.</p>
      </body>
    </html>
    """
    ev = WebsiteAuditor.extract_business_evidence_from_html(html)
    assert "Lockers Metálicos del Caribe" in ev["site_title"]
    assert "casilleros metálicos" in ev["meta_description"]
    assert "Casilleros y Lockers" in ev["h1_headings"]
    assert "ignore me" not in ev["business_snippet"]
    assert "mobiliario metálico" in ev["business_snippet"]
    assert ev["business_summary"]


def test_closed_loop_backfill_replaces_tech_companies_and_teaches_lakehouse(isolated_db, tmp_path):
    """
    Simulates Round 1 returning Dominican IT/tech companies for a lockers query,
    and Round 2 backfilling genuine furniture/locker manufacturers.
    Verifies:
    1. Only genuine locker suppliers are delivered in final leads/CSV/teaser.
    2. Rejected tech companies are NOT deleted; they are persisted in Lakehouse with true CIIU 4651/6201.
    3. A subsequent lockers query skips those tech companies via $0-token Lakehouse pre-filter.
    """
    round_1_tech = [
        {
            "nit": "130111111",
            "rnc": "130111111",
            "company_name": "Soluciones Tecnológicas del Caribe SRL",
            "city": "Santo Domingo",
            "country": "DO",
            "decision_maker_name": "Carlos Méndez",
            "decision_maker_title": "Gerente General",
            "email": "ventas@solutecaribe.do",
            "phone": "+18095551111",
            "website": "https://www.solutecaribe.do",
            "sector": "Suministro de servidores y computadores empresariales",
            "contract_object": "Adquisición de servidores, software y computadores de escritorio",
            "ciiu_code": "3110",  # Misclassified in registry; website reveals true IT hardware activity
            "site_title": "Soluciones Tecnológicas | Servidores y Software",
            "meta_description": "Distribución de computadores, servidores y licencias de software.",
        },
        {
            "nit": "130222222",
            "rnc": "130222222",
            "company_name": "Redes y Cómputo Quisqueya SRL",
            "city": "Santo Domingo",
            "country": "DO",
            "decision_maker_name": "Ana Pérez",
            "decision_maker_title": "Directora Comercial",
            "email": "comercial@redesquisqueya.do",
            "phone": "+18095552222",
            "website": "https://www.redesquisqueya.do",
            "sector": "Telecomunicaciones y ciberseguridad",
            "contract_object": "Mantenimiento de redes informáticas y software",
            "ciiu_code": "2599",  # Misclassified in registry; website reveals true IT/software activity
            "site_title": "Redes y Ciberseguridad RD",
            "meta_description": "Especialistas en redes informáticas, telecomunicaciones y nube.",
        },
    ]

    round_2_lockers = [
        {
            "nit": "130333333",
            "rnc": "130333333",
            "company_name": "Industrias Metálicas y Lockers Dominicana SRL",
            "city": "Santo Domingo",
            "country": "DO",
            "decision_maker_name": "Roberto Gómez",
            "decision_maker_title": "Director Comercial",
            "email": "ventas@lockersdominicana.do",
            "phone": "+18095553333",
            "website": "https://www.lockersdominicana.do",
            "sector": "Fabricación de lockers metálicos y mobiliario de oficina",
            "contract_object": "Suministro de lockers metálicos y casilleros escolares",
            "ciiu_code": "3110",
            "site_title": "Lockers Dominicana | Casilleros Metálicos",
            "meta_description": "Fabricantes de lockers metálicos, casilleros y estanterías industriales.",
        },
        {
            "nit": "130444444",
            "rnc": "130444444",
            "company_name": "Mobiliario y Casilleros Antillanos SRL",
            "city": "Santo Domingo",
            "country": "DO",
            "decision_maker_name": "Laura Ortiz",
            "decision_maker_title": "Gerente de Ventas",
            "email": "ventas@casillerosantillanos.do",
            "phone": "+18095554444",
            "website": "https://www.casillerosantillanos.do",
            "sector": "Muebles metálicos y casilleros",
            "contract_object": "Fabricación de mobiliario metálico y lockers para gimnasios",
            "ciiu_code": "3110",
            "site_title": "Casilleros Antillanos | Mobiliario Metálico",
            "meta_description": "Venta de lockers, casilleros y muebles metálicos en Santo Domingo.",
        },
    ]

    mock_dr = MagicMock()
    mock_dr.fetch_candidates.side_effect = [round_1_tech, round_2_lockers, []]

    mock_auditor = MagicMock()
    mock_auditor.audit_and_extract.side_effect = lambda url, name: (
        True,
        url,
        f"Portal Activo ({name})",
        {"emails": [], "phones": [], "business_evidence": {}},
    )
    mock_auditor.audit.side_effect = lambda url, name: (True, url, f"Portal Activo ({name})")
    mock_auditor.last_extracted_contacts = {}
    mock_auditor.last_extracted_evidence = {}

    mock_ledger = MagicMock()
    mock_ledger.is_seen.return_value = False

    uc = GenerateProspectsUseCase(
        harvester_dr=mock_dr,
        web_auditor=mock_auditor,
        ledger=mock_ledger,
        verify_mx_fn=lambda email: (True, "mx.example.do"),
        order_repository=isolated_db,
        relevance_reviewer=RelevanceReviewerService(api_key=""),
    )

    res = uc.execute(
        campaign="lockers_rfq",
        city="Santo Domingo",
        country="DO",
        limit=2,
        tier=2,
        dry_run=True,
        offer_description="Proveedores en Santo Domingo que vendan lockers y casilleros metálicos",
        keywords_include=["lockers", "casilleros", "muebles metalicos"],
        target_ciiu_codes=["3110", "2599"],
        directionality="client_to_vendors",
        reviewer_rubric={
            "must_be": ["lockers", "casilleros", "muebles metalicos", "mobiliario"],
            "must_not_be": ["software", "computadores", "servidores", "telecomunicaciones"],
        },
    )

    assert res["status"] == "success"
    assert res["total_qualified"] == 2
    delivered_names = {l["company_name"] for l in res["leads"]}
    assert delivered_names == {
        "Industrias Metálicas y Lockers Dominicana SRL",
        "Mobiliario y Casilleros Antillanos SRL",
    }
    assert res["relevance_audit"]["rounds_executed"] == 2
    assert res["relevance_audit"]["total_rejected"] == 2
    assert res["relevance_audit"]["total_accepted"] == 2

    # Non-destructive auto-learning check: rejected tech companies were SAVED with true CIIUs in Lakehouse!
    profiles = isolated_db.get_companies_semantic_profiles("DO", ["130111111", "130222222"])
    assert "130111111" in profiles
    assert profiles["130111111"]["primary_ciiu"] == "4651"
    assert "130222222" in profiles
    assert profiles["130222222"]["primary_ciiu"] == "6201"

    # Second run with the same tech companies -> skipped at $0 cost by Lakehouse semantic pre-filter!
    mock_dr_2 = MagicMock()
    mock_dr_2.fetch_candidates.side_effect = [round_1_tech, []]
    uc2 = GenerateProspectsUseCase(
        harvester_dr=mock_dr_2,
        web_auditor=mock_auditor,
        ledger=mock_ledger,
        verify_mx_fn=lambda email: (True, "mx.example.do"),
        order_repository=isolated_db,
        relevance_reviewer=RelevanceReviewerService(api_key=""),
    )
    res2 = uc2.execute(
        campaign="lockers_rfq_2",
        city="Santo Domingo",
        country="DO",
        limit=2,
        tier=2,
        dry_run=True,
        offer_description="Proveedores en Santo Domingo que vendan lockers y casilleros metálicos",
        keywords_include=["lockers", "casilleros"],
        target_ciiu_codes=["3110", "2599"],
        directionality="client_to_vendors",
        reviewer_rubric={
            "must_be": ["lockers", "casilleros", "muebles metalicos"],
            "must_not_be": ["software", "computadores", "servidores", "telecomunicaciones"],
        },
    )
    assert res2["relevance_audit"]["lakehouse_prefiltered_count"] == 2
    assert res2["relevance_audit"]["total_reviewed"] == 0
    assert res2["relevance_audit"]["termination_reason"] in ("UNIVERSE_EXHAUSTED", "CONSECUTIVE_EMPTY_ROUNDS")


def test_universe_exhaustion_terminates_cleanly_without_infinite_loop(isolated_db):
    """
    When user requests 500 leads but universe only has 1 genuine match,
    the loop must terminate cleanly (no infinite loop) and return that 1 verified lead.
    """
    single_valid = [
        {
            "nit": "130999999",
            "rnc": "130999999",
            "company_name": "Casilleros del Sol SRL",
            "city": "Santo Domingo",
            "country": "DO",
            "decision_maker_name": "Pedro Díaz",
            "decision_maker_title": "Gerente General",
            "email": "ventas@casillerosdelsol.do",
            "phone": "+18095559999",
            "website": "https://www.casillerosdelsol.do",
            "sector": "Fabricación de lockers metálicos",
            "contract_object": "Lockers metálicos industriales",
            "ciiu_code": "3110",
            "site_title": "Casilleros del Sol | Lockers Metálicos",
        }
    ]
    mock_dr = MagicMock()
    # Returns same lead on every call -> Round 2 sees 0 unseen candidates -> exits cleanly
    mock_dr.fetch_candidates.return_value = single_valid

    mock_auditor = MagicMock()
    mock_auditor.audit_and_extract.return_value = (True, "https://www.casillerosdelsol.do", "OK", {"emails": [], "phones": [], "business_evidence": {}})
    mock_auditor.audit.return_value = (True, "https://www.casillerosdelsol.do", "OK")
    mock_auditor.last_extracted_contacts = {}
    mock_auditor.last_extracted_evidence = {}

    mock_ledger = MagicMock()
    mock_ledger.is_seen.return_value = False

    uc = GenerateProspectsUseCase(
        harvester_dr=mock_dr,
        web_auditor=mock_auditor,
        ledger=mock_ledger,
        verify_mx_fn=lambda email: (True, "mx.example.do"),
        order_repository=isolated_db,
        relevance_reviewer=RelevanceReviewerService(api_key=""),
    )

    res = uc.execute(
        campaign="lockers_large",
        city="Santo Domingo",
        country="DO",
        limit=500,
        tier=2,
        dry_run=True,
        offer_description="500 proveedores de lockers metálicos en Santo Domingo",
        keywords_include=["lockers", "casilleros"],
        target_ciiu_codes=["3110"],
    )

    assert res["status"] == "success"
    assert res["total_qualified"] == 1
    assert res["relevance_audit"]["rounds_executed"] == 1
    assert res["relevance_audit"]["termination_reason"] == "UNIVERSE_EXHAUSTED"


def test_zero_yield_order_enters_pending_hitl_review_and_resolves(isolated_db):
    """
    Verifies that when hitl_hold_zero_yield_orders=True and closed-loop review yields 0 leads:
    1. Order transitions to 'pending_hitl_review' (not abrupt 'failed').
    2. One HITL review item is persisted and one Slack HITL card is dispatched.
    3. Resolving the HITL item with 'approve_exclusions' persists taxonomy exclusion rules.
    """
    order = isolated_db.create_order(
        client_name="Andres Londoño",
        client_email="andres@tinkko.com",
        client_phone="+573001112233",
        campaign_id="lockers_rfq",
        city="Santo Domingo",
        country="DO",
        currency="DOP",
        limit=50,
        offer_description="Proveedores de lockers metálicos",
        sector="muebles_oficina_lockers",
    )
    oid = order["order_id"]

    mock_uc = MagicMock()
    mock_uc.execute.return_value = {
        "status": "no_leads_found",
        "total_qualified": 0,
        "leads": [],
        "country": "DO",
        "relevance_audit": {
            "rounds_executed": 3,
            "total_reviewed": 12,
            "total_accepted": 0,
            "total_rejected": 12,
            "llm_calls": 1,
            "llm_cost_cop": 2.4,
            "used_fallback": False,
            "termination_reason": "MAX_ROUNDS_REACHED",
            "rejection_reasons_by_sector": {"Tecnología & Hardware TI": 12},
            "rejected_samples": [{"company_name": "Solutec SRL", "confidence": 15, "reason": "IT hardware"}],
            "borderline_candidates": [],
            "proposed_negative_terms": ["servidores", "computadores"],
        },
    }
    mock_alerts = MagicMock()

    daemon = OrderWorkerDaemon(
        order_repository=isolated_db,
        use_case=mock_uc,
        storage_adapter=MagicMock(),
        alert_dispatcher=mock_alerts,
    )
    ok = daemon.process_order(order)
    assert ok is True

    updated = isolated_db.get_order(oid)
    assert updated["status"] == "pending_hitl_review"
    mock_alerts.send_hitl_review_card.assert_called_once()

    open_items = isolated_db.list_hitl_review_items(status="open")
    assert len(open_items) == 1
    review_id = open_items[0]["review_id"]
    assert "zero_yield" in open_items[0]["triggers"]
    assert "high_contamination" in open_items[0]["triggers"]

    resolved = isolated_db.resolve_hitl_review_item(
        review_id=review_id,
        action="approve_exclusions",
        notes="Confirmed IT contamination",
        resolved_by="radsen",
    )
    assert resolved is not None
    assert resolved["status"] == "resolved"
    assert resolved["resolution_action"] == "approve_exclusions"


def test_admin_settings_and_hitl_api_hot_reload(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", "super_secret_admin_key")
    client = TestClient(app)

    # Unauthorized request rejected
    unauth = client.get("/api/v1/admin/settings")
    assert unauth.status_code == 401

    # Authorized GET works
    resp = client.get("/api/v1/admin/settings", headers={"X-Admin-Api-Key": "super_secret_admin_key"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["settings"]["relevance_max_rounds"]["value"] >= 1
    assert data["settings"]["relevance_min_confidence"]["value"] >= 50

    # Hot-reload PATCH updates live without redeploy
    patch_resp = client.patch(
        "/api/v1/admin/settings",
        headers={"X-Admin-Api-Key": "super_secret_admin_key"},
        json={"relevance_min_confidence": 85, "updated_by": "qa_test"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["settings"]["relevance_min_confidence"]["value"] == 85

    # Out-of-bounds validation rejected cleanly
    bad_resp = client.patch(
        "/api/v1/admin/settings",
        headers={"X-Admin-Api-Key": "super_secret_admin_key"},
        json={"relevance_max_rounds": 99},
    )
    assert bad_resp.status_code == 400

    # Reset back to default 80
    client.patch(
        "/api/v1/admin/settings",
        headers={"X-Admin-Api-Key": "super_secret_admin_key"},
        json={"relevance_min_confidence": 80, "updated_by": "qa_test"},
    )

    # HITL list endpoint works
    hitl_resp = client.get("/api/v1/admin/hitl", headers={"X-Admin-Api-Key": "super_secret_admin_key"})
    assert hitl_resp.status_code == 200
    assert hitl_resp.json()["status"] == "success"
