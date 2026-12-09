"""
Unit & Integration Tests for Michito Closed-Loop Relevance Review,
Non-Destructive Lakehouse Auto-Learning, Hot-Reloadable Runtime Settings,
and Exception-Only HITL Escalations.
"""

import json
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


# ---------------------------------------------------------------------------
# 6. Cross-Order Auto-Learning, Dynamic Stop-Words & Gemini Thinking Budget
# ---------------------------------------------------------------------------
def test_cross_order_exclusion_rules_and_dynamic_stop_words(isolated_db):
    from src.application.services.brief_parser_service import BriefParserService
    from src.domain.taxonomy.isic_index import get_isic_index

    idx = get_isic_index()
    orig_stops = set(idx.dynamic_stop_words)
    orig_sector_contra = {k: list(v) for k, v in idx.sector_contradictions.items()}

    try:
        # 1. Persist sector contradiction for a sector slug not pre-seeded in taxonomy_sectors
        saved_contra = isolated_db.add_taxonomy_exclusion_rule(
            term="petrolera",
            rule_type="sector_contradiction",
            target_sector_id="muebles_oficina_lockers",
            country_code="DO",
        )
        assert saved_contra is not None
        assert saved_contra["target_sector_id"] == "muebles_oficina_lockers"

        # 2. Persist dynamic query_stop_word via HITL promotion path
        saved_stop = isolated_db.add_taxonomy_exclusion_rule(
            term="urgentemente",
            rule_type="query_stop_word",
            target_sector_id=None,
            country_code="ALL",
        )
        assert saved_stop is not None

        # 3. Verify DB readback AND immediate in-memory hot sync
        db_contra = isolated_db.get_taxonomy_exclusion_rules(
            rule_type="sector_contradiction",
            target_sector_id="muebles_oficina_lockers",
            country_code="DO",
        )
        assert "petrolera" in db_contra
        assert "petrolera" in idx.get_sector_contradictions("muebles_oficina_lockers", "DO")
        assert "petrolera" not in idx.get_sector_contradictions("software_ti", "DO")
        assert "urgentemente" in idx.get_dynamic_stop_words()

        # 4. BriefParserService purges DB-learned stop-word AND injects learned sector exclusions
        parser = BriefParserService(gemini_api_key="", sql_adapter=isolated_db)
        parsed = parser.parse_brief(
            "Necesito urgentemente proveedores de lockers metalicos en Santo Domingo",
            force_fallback=True,
        )
        assert "urgentemente" not in parsed["keywords_include"]
        assert "petrolera" in parsed["reviewer_rubric"]["must_not_be"]
    finally:
        idx.dynamic_stop_words = orig_stops
        idx.sector_contradictions.clear()
        idx.sector_contradictions.update(orig_sector_contra)


def test_hitl_approve_exclusions_promotes_both_negatives_and_stop_words(isolated_db):
    from src.domain.taxonomy.isic_index import get_isic_index

    idx = get_isic_index()
    orig_stops = set(idx.dynamic_stop_words)
    orig_sector_contra = {k: list(v) for k, v in idx.sector_contradictions.items()}

    try:
        hitl = isolated_db.create_hitl_review_item(
            order_id="ord_stop_learn_001",
            triggers=["high_contamination"],
            country="CO",
            city="Bogotá",
            prompt="Necesito urgentisimo proveedores Logitech en Colombia",
            sector_id="tecnologia_av",
            requested_limit=20,
            delivered_count=4,
            evaluated_count=15,
            rejected_count=11,
            summary_payload={
                "proposed_negative_terms": ["hidrocarburos", "petroleo"],
                "proposed_stop_words": ["urgentisimo"],
            },
        )
        resolved = isolated_db.resolve_hitl_review_item(
            review_id=hitl["review_id"],
            action="approve_exclusions",
            resolved_by="radsen",
        )
        assert resolved is not None and resolved["status"] == "resolved"

        contra = isolated_db.get_taxonomy_exclusion_rules(
            rule_type="sector_contradiction",
            target_sector_id="tecnologia_av",
            country_code="CO",
        )
        stops = isolated_db.get_taxonomy_exclusion_rules(rule_type="query_stop_word")
        assert "hidrocarburos" in contra
        assert "petroleo" in contra
        assert "urgentisimo" in stops
    finally:
        idx.dynamic_stop_words = orig_stops
        idx.sector_contradictions.clear()
        idx.sector_contradictions.update(orig_sector_contra)


def test_gemini_25_flash_disables_thinking_budget_for_fast_json(monkeypatch):
    from src.application.services.brief_parser_service import BriefParserService
    from src.application.services.semantic_classification_service import SemanticClassificationService

    captured_payloads = []

    class _FakeResp:
        status_code = 200

        def __init__(self, body_dict):
            self._body = body_dict

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "candidates": [{"content": {"parts": [{"text": json.dumps(self._body)}]}}],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 50, "totalTokenCount": 150},
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured_payloads.append((url, headers, json))
            if "BriefParser" in str(json) or "keywords_include" in str(json):
                return _FakeResp({
                    "directionality": "client_to_vendors",
                    "business_understanding": "Proveedores Logitech",
                    "sectors": ["tecnologia_ti"],
                    "ciiu_codes": ["4651"],
                    "roles": ["Gerente Comercial"],
                    "locations": [{"country": "CO", "region": "Bogotá D.C.", "city": "Bogotá", "allocated_leads": 10}],
                    "keywords_include": ["logitech", "videoconferencia"],
                    "keywords_exclude": [],
                    "reviewer_rubric": {"must_be": ["logitech"], "must_not_be": ["petroleo"]},
                    "confidence_score": 0.95,
                })
            if "evaluations" in str(json):
                return _FakeResp({
                    "evaluations": [
                        {
                            "id": 0,
                            "keep": False,
                            "confidence": 15,
                            "actual_ciiu": "0610",
                            "actual_sector": "Hidrocarburos",
                            "business_summary": "Empresa petrolera.",
                            "reason": "Petrolera, no AV.",
                        }
                    ],
                    "systemic_negative_terms": ["hidrocarburos"],
                    "noisy_query_keywords": ["urgentisimo", "logitech"],
                })
            return _FakeResp({
                "classifications": [{"id": 0, "ciiu_code": "4651", "title": "Equipos TIC", "confidence": 0.91}]
            })

    monkeypatch.setenv("ALLOW_LLM_IN_TESTS", "1")
    monkeypatch.setattr("httpx.Client", _FakeClient)

    # 1. BriefParserService
    bp = BriefParserService(gemini_api_key="fake-key")
    bp.parse_brief("Proveedores Logitech en Colombia")

    # 2. SemanticClassificationService
    sc = SemanticClassificationService(api_key="fake-key")
    sc._call_gemini_batch_classification([{"id": 0, "name": "Tech SA", "declared_activity": "AV", "email": ""}], "CO")

    # 3. RelevanceReviewerService + noisy_query_keywords safety guard (must NOT accept 'logitech' from must_be!)
    rr = RelevanceReviewerService(api_key="fake-key")
    res = rr.review_batch(
        candidates=[{"nit": "9001", "company_name": "Petrolera SA", "website_url": "https://petrol.co"}],
        query="Proveedores Logitech en Colombia",
        target_ciiu_codes=["4651"],
        keywords_include=["urgentisimo", "logitech"],
        reviewer_rubric={"must_be": ["logitech", "videoconferencia"], "must_not_be": []},
    )
    assert res["systemic_negative_terms"] == ["hidrocarburos"]
    assert res["noisy_query_keywords"] == ["urgentisimo"]  # 'logitech' safely blocked because it is in must_be!

    assert len(captured_payloads) == 3
    for url, headers, payload in captured_payloads:
        assert "gemini-3-flash-preview" in url
        assert "key=" not in url  # API key MUST be in header, never logged in URL
        assert headers and headers.get("x-goog-api-key") == "fake-key"
        assert payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}


def test_ai_model_router_cooldown_and_fallback_outage_shield(isolated_db, monkeypatch):
    from src.application.services.ai_model_router import AIModelRouter

    router = AIModelRouter(cooldown_seconds=300.0)
    assert router.get_ordered_models()[0] == "gemini-3-flash-preview"

    # Simulate 429 rate-limit on primary model -> immediately switches to healthy second model
    router.record_failure("gemini-3-flash-preview", status_code=429, reason="Too Many Requests")
    ordered = router.get_ordered_models()
    assert ordered[0] == "gemini-3.1-flash-lite"
    assert ordered[-1] == "gemini-3-flash-preview"

    # Recovery clears cooldown
    router.record_success("gemini-3-flash-preview")
    assert router.get_ordered_models()[0] == "gemini-3-flash-preview"

    # Verify AI Outage Accuracy Shield holds order in pending_hitl_review ($0) when ALL models fail
    monkeypatch.setenv("ENFORCE_FALLBACK_HOLD_IN_TESTS", "1")
    order = isolated_db.create_order(
        client_name="Outage Shield Buyer",
        client_email="shield@example.com",
        client_phone="+573001234567",
        campaign_id="shield_test",
        city="Bogotá",
        country="CO",
        limit=10,
        tier=2,
        status="intake_submitted",
    )
    oid = order["order_id"]
    mock_uc = MagicMock()
    mock_uc.execute.return_value = {
        "status": "success",
        "total_qualified": 5,
        "leads": [{"company_name": f"Co {i}"} for i in range(5)],
        "relevance_audit": {
            "rounds_executed": 1,
            "total_reviewed": 10,
            "total_accepted": 5,
            "total_rejected": 5,
            "used_fallback": True,
            "termination_reason": "QUOTA_FILLED",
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
    refreshed = isolated_db.get_order(oid)
    assert refreshed is not None
    assert refreshed["status"] == "pending_hitl_review"
    mock_alerts.send_hitl_review_card.assert_called_once()


def test_courtesy_delivered_order_unlocks_csv_download(isolated_db, tmp_path, monkeypatch):
    import src.entrypoints.api.main as api_main
    monkeypatch.setattr(api_main, "sql_adapter", isolated_db)

    csv_file = tmp_path / "courtesy.csv"
    csv_file.write_text("Company Name,Email\nAddsys SAS,info@addsys-ti.com\n", encoding="utf-8")

    ord_obj = isolated_db.create_order(
        client_name="Courtesy Buyer",
        client_email="courtesy@example.com",
        client_phone="+573001234567",
        campaign_id="courtesy_dl",
        city="Bogotá",
        country="CO",
        limit=10,
        tier=2,
        status="intake_submitted",
        payment_amount_in_cents=0,
    )
    oid = ord_obj["order_id"]
    isolated_db.complete_order(
        order_id=oid,
        worker_result={
            "total_qualified": 2,
            "csv_path": str(csv_file),
            "sample_teaser": [{"company_name": "Addsys SAS"}],
        },
        amount_in_cents=0,
    )

    client = TestClient(app)
    r_dl = client.get(f"/api/v1/orders/{oid}/download/csv")
    assert r_dl.status_code == 200
    assert "Addsys SAS" in r_dl.text


def test_website_auditor_and_reviewer_block_webmail_gambling_and_ministries():
    auditor = WebsiteAuditor(timeout=1.0)
    # 1. Must block free webmail & hijacked 1-letter subdomain gambling redirects
    assert auditor.check_domain_alignment("gmail.com", "Ministerio de Ciencia") is False
    assert auditor.check_domain_alignment("hotmail.com", "Emsitel SAS") is False
    assert auditor.check_domain_alignment("m.padisahbet124.com", "Emsitel S.A.S.") is False
    # 2. Must keep legitimate aligned corporate domains (including .com.co)
    assert auditor.check_domain_alignment("cecoltec.com", "Centro Colombiano de Tecnologia SAS Cecoltec SAS") is True
    assert auditor.check_domain_alignment("microcore.com.co", "Micros Compatibilidad Redes SAS") is True

    # 3. RelevanceReviewerService deterministically rejects ministries, museums, and betting sites in client_to_vendors mode
    rr = RelevanceReviewerService(api_key="")
    res = rr.review_batch(
        candidates=[
            {"nit": "80414036", "company_name": "Ministerio de Ciencia, Tecnología e Innovación", "website_url": "https://minciencias.gov.co", "ciiu_code": "4651"},
            {"nit": "830040745", "company_name": "CORPORACIÓN MALOKA DE CIENCIA, TECNOLOGÍA E INNOVACIÓN", "website_url": "https://maloka.org", "ciiu_code": "4651"},
            {"nit": "807008068", "company_name": "Emsitel S.A.S.", "website_url": "https://m.padisahbet124.com/", "ciiu_code": "4651"},
            {"nit": "830035316", "company_name": "Cecoltec SAS", "website_url": "https://cecoltec.com/", "site_title": "Cecoltec - Equipos Logitech y Videoconferencia", "ciiu_code": "4651"},
        ],
        query="Proveedores autorizados de productos Logitech y camaras de videoconferencia en Colombia",
        directionality="client_to_vendors",
        target_ciiu_codes=["4651"],
        keywords_include=["logitech", "videoconferencia"],
        reviewer_rubric={"must_be": ["logitech", "videoconferencia"], "must_not_be": ["petroleo"]},
    )
    accepted_names = [c["company_name"] for c in res["accepted"]]
    rejected_names = [c["company_name"] for c in res["rejected"]]
    assert accepted_names == ["Cecoltec SAS"]
    assert "Ministerio de Ciencia, Tecnología e Innovación" in rejected_names
    assert "CORPORACIÓN MALOKA DE CIENCIA, TECNOLOGÍA E INNOVACIÓN" in rejected_names
    assert "Emsitel S.A.S." in rejected_names


def test_generate_prospects_preloads_and_auto_persists_cross_order_exclusions(isolated_db, tmp_path):
    from src.domain.taxonomy.isic_index import get_isic_index

    idx = get_isic_index()
    orig_stops = set(idx.dynamic_stop_words)
    orig_sector_contra = {k: list(v) for k, v in idx.sector_contradictions.items()}

    try:
        # Seed a previously learned exclusion for sector 'tecnologia_av' in CO
        isolated_db.add_taxonomy_exclusion_rule(
            term="oleoducto",
            rule_type="sector_contradiction",
            target_sector_id="tecnologia_av",
            country_code="CO",
        )

        # Fake harvester returning 4 companies (3 Oil + 1 AV)
        mock_co = MagicMock()
        mock_co.fetch_candidates.side_effect = [
            [
                {"nit": "9001001", "company_name": "Oil Alpha SAS", "city": "Bogotá", "website_url": "https://oil1.co", "email": "a@oil1.co", "ciiu_code": "4651"},
                {"nit": "9001002", "company_name": "Oil Beta SAS", "city": "Bogotá", "website_url": "https://oil2.co", "email": "a@oil2.co", "ciiu_code": "4651"},
                {"nit": "9001003", "company_name": "Oil Gamma SAS", "city": "Bogotá", "website_url": "https://oil3.co", "email": "a@oil3.co", "ciiu_code": "4651"},
                {"nit": "9001004", "company_name": "Logi AV Pro SAS", "city": "Bogotá", "website_url": "https://logiav.co", "email": "ventas@logiav.co", "ciiu_code": "4651"},
            ],
            [],
        ]

        captured_review_kwargs = {}

        class _FakeReviewer:
            def review_batch(self, **kwargs):
                captured_review_kwargs.update(kwargs)
                cands = kwargs["candidates"]
                acc, rej, verdicts = [], [], []
                for c in cands:
                    is_av = "Logi" in c["company_name"]
                    v = {
                        "tax_id": c["nit"],
                        "company_name": c["company_name"],
                        "website_url": c.get("website_url", ""),
                        "keep": is_av,
                        "confidence": 95 if is_av else 10,
                        "actual_ciiu": "4651" if is_av else "0610",
                        "actual_sector": "Audiovisual" if is_av else "Hidrocarburos",
                        "business_summary": "Equipos Logitech" if is_av else "Servicios petroleros",
                        "reason": "Match" if is_av else "Petrolera",
                    }
                    c["_relevance_verdict"] = v
                    verdicts.append(v)
                    if is_av:
                        acc.append(c)
                    else:
                        rej.append(c)
                return {
                    "accepted": acc,
                    "rejected": rej,
                    "borderline": [],
                    "verdicts": verdicts,
                    "systemic_negative_terms": ["hidrocarburos", "logitech"],  # 'logitech' collides with must_be and must NOT persist
                    "noisy_query_keywords": ["cualquier"],
                    "used_fallback": False,
                    "stats": {"calls": 1, "prompt_tokens": 100, "candidates_tokens": 50, "cost_cop": 0.1},
                }

        mock_web = MagicMock()
        mock_web.audit_and_extract.side_effect = lambda url, name: (
            True,
            url,
            f"Portal Activo ({name})",
            {"emails": [], "phones": [], "business_evidence": {}},
        )
        mock_web.audit.side_effect = lambda url, name: (True, url, f"Portal Activo ({name})")
        mock_web.last_extracted_contacts = {}
        mock_web.last_extracted_evidence = {}

        mock_contracts = MagicMock()
        mock_contracts.fetch_contracts_summary.return_value = {
            "has_contracts": False,
            "contracts_count": 0,
            "total_value_cop": 0,
            "total_value_display": "$0",
            "top_contract_entity": "",
            "intent_level": "MEDIUM",
            "latest_contract_object": "",
        }

        uc = GenerateProspectsUseCase(
            harvester_co=mock_co,
            contracts_adapter=mock_contracts,
            web_auditor=mock_web,
            ledger=MagicMock(get_seen_nits=MagicMock(return_value=set()), is_seen=MagicMock(return_value=False)),
            verify_mx_fn=lambda email: (True, "mx.example.co"),
            order_repository=isolated_db,
            relevance_reviewer=_FakeReviewer(),
        )

        res = uc.execute(
            campaign="test_cross_order_av",
            country="CO",
            city="Bogotá",
            limit=1,
            tier=1,
            target_sectors=["tecnologia_av"],
            target_ciiu_codes=["4651"],
            keywords_include=["logitech", "videoconferencia"],
            reviewer_rubric={"must_be": ["logitech", "videoconferencia"], "must_not_be": []},
            dry_run=True,
        )

        audit = res["relevance_audit"]
        # Preloaded cross-order rule was passed into Round 1 review
        assert audit["preloaded_exclusion_rules_count"] >= 1
        assert "oleoducto" in captured_review_kwargs["keywords_exclude"]
        assert "oleoducto" in captured_review_kwargs["reviewer_rubric"]["must_not_be"]

        # High-contamination systemic term 'hidrocarburos' was auto-persisted; positive term 'logitech' was blocked
        assert "hidrocarburos" in audit["auto_persisted_negative_terms"]
        assert "logitech" not in audit["auto_persisted_negative_terms"]
        assert "cualquier" in audit["proposed_stop_words"]

        persisted = isolated_db.get_taxonomy_exclusion_rules(
            rule_type="sector_contradiction",
            target_sector_id="tecnologia_av",
            country_code="CO",
        )
        assert "hidrocarburos" in persisted
        assert "logitech" not in persisted
    finally:
        idx.dynamic_stop_words = orig_stops
        idx.sector_contradictions.clear()
        idx.sector_contradictions.update(orig_sector_contra)
