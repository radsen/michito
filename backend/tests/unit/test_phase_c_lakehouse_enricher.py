"""
Unit & Integration Tests for Phase C — Milestone C1 (Free Demand-Driven Lakehouse Enricher).

Covers:
  1. Country-aware candidate domain slug generation (CO, DO, EC, suffixes, accents, generic guards).
  2. P0 demand-driven priority enqueueing + 90-day cooldown queue filtering.
  3. Stage 1 internal cross-registry tax-ID join (`leads` -> `companies` + `contact_channels`).
  4. Stage 2 DNS pre-check + `WebsiteAuditor` discovery (`ONLINE_ACTIVE_HTTP200`, `NO_WEBSITE_CONFIRMED`, `exhausted_90d`).
  5. `search_lakehouse_companies()` hydration of enriched 3NF channels + strict Habeas Data opt-out protection.
  6. Runtime toggle (`enricher_enabled=false`) and `dry_run=True` safety.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from src.adapters.db.models import CompanyChannelLinkModel, CompanyModel, ContactChannelModel, LeadModel
from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.application.services.lakehouse_enricher_service import (
    LakehouseEnricherService,
    generate_candidate_domains,
)
from src.application.services.runtime_settings_service import RuntimeSettingsService


@pytest.fixture
def isolated_sql_adapter(tmp_path):
    db_path = tmp_path / "test_phase_c_enricher.db"
    return SqlOrderAdapter(database_url=f"sqlite:///{db_path}")


def test_generate_candidate_domains_country_aware_and_clean():
    # Dominican Republic: trade_name prioritized, legal suffixes & accents stripped
    do_domains = generate_candidate_domains(
        legal_name="SUPLIDORA RENMA S.R.L.",
        trade_name="Suplidora Renma",
        country="DO",
    )
    assert do_domains[:3] == ["suplidorarenma.com.do", "suplidorarenma.do", "suplidorarenma.com"]

    # Colombia: .com.co -> .co -> .com
    co_domains = generate_candidate_domains(
        legal_name="TECNOLOGÍA AVANZADA DEL CARIBE S.A.S.",
        trade_name="",
        country="CO",
    )
    assert co_domains[0] == "tecnologiaavanzada.com.co"
    assert "tecnologiaavanzada.co" in co_domains
    assert "tecnologiaavanzada.com" in co_domains

    # Ecuador: .com.ec -> .ec -> .com
    ec_domains = generate_candidate_domains(
        legal_name="FERRETERIA MODERNA CIA. LTDA.",
        trade_name="FerreModerna",
        country="EC",
    )
    assert ec_domains[:3] == ["ferremoderna.com.ec", "ferremoderna.ec", "ferremoderna.com"]

    # Single generic word alone should NOT generate unsafe generic domains like grupo.com.co
    generic_domains = generate_candidate_domains(
        legal_name="GRUPO S.A.S.",
        trade_name="Servicios",
        country="CO",
    )
    assert generic_domains == []


def test_p0_demand_enqueue_and_90_day_cooldown_filtering(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {"tax_id": "101000001", "legal_name": "Catalog Alpha SRL", "municipality": "Santo Domingo"},
            {"tax_id": "101000002", "legal_name": "Buyer Demand Beta SRL", "municipality": "Santo Domingo"},
            {"tax_id": "101000003", "legal_name": "Recently Probed Gamma SRL", "municipality": "Santo Domingo"},
        ],
        country="DO",
    )

    # Bump Beta to P0 (priority=100)
    bumped = adapter.enqueue_companies_for_enrichment(["DO_101000002"], priority=100)
    assert bumped == 1

    # Mark Gamma as recently exhausted (2 days ago -> inside 90-day cooldown)
    adapter.record_company_enrichment_result(
        company_id="DO_101000003",
        website_url=None,
        website_status="NO_INDEXED_PRESENCE",
        enrichment_status="exhausted_90d",
        enrichment_source="dns_probe",
    )

    queue = adapter.get_companies_for_enrichment(country="DO", limit=10, cooldown_days=90)
    queued_ids = [c["company_id"] for c in queue]
    assert queued_ids[0] == "DO_101000002"  # P0 demand company MUST be first
    assert "DO_101000001" in queued_ids
    assert "DO_101000003" not in queued_ids  # Cooldown respected

    # Simulate Gamma being older than 91 days -> becomes eligible again
    with adapter._get_session() as session:
        gamma = session.get(CompanyModel, "DO_101000003")
        assert gamma is not None
        gamma.enriched_at = datetime.now(timezone.utc) - timedelta(days=95)
        session.commit()

    queue_after = adapter.get_companies_for_enrichment(country="DO", limit=10, cooldown_days=90)
    assert "DO_101000003" in [c["company_id"] for c in queue_after]


def test_stage1_cross_registry_join_enriches_without_dns_and_hydrates_search(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {
                "tax_id": "101789891",
                "legal_name": "SUPLIDORA RENMA S.R.L.",
                "trade_name": "Suplidora Renma",
                "municipality": "Santo Domingo",
                "business_summary": "Venta de lockers metalicos",
            }
        ],
        country="DO",
    )

    # Seed matching verified lead in `leads` inventory (e.g. from prior DGCP/Places harvest)
    with adapter._get_session() as session:
        session.add(
            LeadModel(
                lead_id="DO_101789891",
                country="DO",
                tax_id="101789891",
                company_name="SUPLIDORA RENMA S.R.L.",
                clean_name="suplidora renma",
                city="Santo Domingo",
                decision_maker_name="Direccion Comercial",
                decision_maker_title="Gerente Comercial",
                website_url="https://suplidorarenma.com.do",
                website_audit_status="ONLINE_ACTIVE_HTTP200",
                verified_email="ventas@suplidorarenma.com.do",
                mx_host="aspmx.l.google.com",
                direct_mobile_phone="+1 809 555 1234",
                ciiu_code="4649",
                activity_description="Comercializacion de lockers y mobiliario escolar",
            )
        )
        session.commit()

    dns_mock = MagicMock(return_value=(False, ""))
    auditor_mock = MagicMock()
    service = LakehouseEnricherService(
        sql_adapter=adapter,
        dns_checker=dns_mock,
        mx_resolver=lambda d: "aspmx.l.google.com",
        auditor_factory=lambda: auditor_mock,
    )

    res = service.run_batch(country="DO", limit=10, max_workers=1)
    assert res["status"] == "ok"
    assert res["processed"] == 1
    assert res["enriched_cross_registry"] == 1
    assert res["enriched_dns_probe"] == 0
    dns_mock.assert_not_called()
    auditor_mock.audit_and_extract.assert_not_called()

    # Verify search_lakehouse_companies() now hydrates email, mx_host, phone, and website!
    hits = adapter.search_lakehouse_companies(country="DO", keywords=["lockers"], limit=10)
    assert len(hits) == 1
    hit = hits[0]
    assert hit["website_url"] == "https://suplidorarenma.com.do"
    assert hit["email"] == "ventas@suplidorarenma.com.do"
    assert hit["mx_host"] == "aspmx.l.google.com"
    assert hit["phone"] == "+18095551234"
    assert hit["website_audit_status"] == "ONLINE_ACTIVE_HTTP200"


def test_stage2_dns_probe_and_outcomes_with_habeas_data_guard(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {"tax_id": "900111222", "legal_name": "INNOVATEC ANDINA S.A.S.", "municipality": "Medellín"},
            {
                "tax_id": "900333444",
                "legal_name": "CONSTRUCTORA SINWEB S.A.S.",
                "municipality": "Medellín",
                "website_url": "Sin Sitio Web Corporativo",
            },
            {"tax_id": "900555666", "legal_name": "FANTASMA TOTAL S.A.S.", "municipality": "Medellín"},
        ],
        country="CO",
    )

    # Give CONSTRUCTORA SINWEB an existing phone channel (so no website -> NO_WEBSITE_CONFIRMED)
    # Also pre-suppress one email (`optout@innovatecandina.com.co`) to verify Habeas Data protection
    now = datetime.now(timezone.utc)
    with adapter._get_session() as session:
        ch_phone = ContactChannelModel(
            channel_id="ch_sinweb_phone",
            channel_type="mobile_phone",
            normalized_value="+573001234567",
            raw_value="+57 300 123 4567",
            verification_state="unverified",
            created_at=now,
            updated_at=now,
        )
        ch_suppressed = ContactChannelModel(
            channel_id="ch_suppressed_em",
            channel_type="corporate_email",
            normalized_value="optout@innovatecandina.com.co",
            raw_value="optout@innovatecandina.com.co",
            verification_state="unverified",
            suppressed_opt_out=True,
            created_at=now,
            updated_at=now,
        )
        session.add_all([ch_phone, ch_suppressed])
        session.flush()
        session.add(
            CompanyChannelLinkModel(
                link_id="ccl_CO_900333444_ch_sinweb_phone",
                company_id="CO_900333444",
                channel_id="ch_sinweb_phone",
                channel_usage="headquarters_pbx",
                created_at=now,
            )
        )
        session.commit()

    def fake_dns(host: str):
        if host == "innovatecandina.com.co":
            return True, "mail.innovatecandina.com.co"
        return False, ""

    fake_auditor = MagicMock()
    fake_auditor.audit_and_extract.return_value = (
        True,
        "https://innovatecandina.com.co",
        "Portal Activo Verificado (Innovatec Andina)",
        {
            "primary_email": "optout@innovatecandina.com.co",
            "additional_emails": ["ventas@innovatecandina.com.co"],
            "whatsapp": "+573109876543",
            "primary_phone": "+573109876543",
            "additional_phones": ["+576045551234"],
            "business_evidence": {
                "site_title": "Innovatec Andina S.A.S. | Automatización Medellín",
                "footer_snippet": "Innovatec Andina S.A.S. NIT 900.111.222-1 - Medellín, Colombia",
                "verification_text": "Innovatec Andina S.A.S. NIT 900.111.222 Soluciones de automatizacion industrial y sensores en Medellin, Colombia",
                "business_summary": "Innovatec Andina — Soluciones de automatizacion industrial y sensores en Medellin",
            },
        },
    )

    service = LakehouseEnricherService(
        sql_adapter=adapter,
        dns_checker=fake_dns,
        mx_resolver=lambda d: "mail.innovatecandina.com.co",
        auditor_factory=lambda: fake_auditor,
    )

    res = service.run_batch(country="CO", limit=10, max_workers=1)
    assert res["status"] == "ok"
    assert res["processed"] == 3
    assert res["enriched_dns_probe"] == 1
    assert res["no_website_confirmed"] == 1
    assert res["exhausted_90d"] == 1
    assert res["errors"] == 0

    with adapter._get_session() as session:
        c1 = session.get(CompanyModel, "CO_900111222")
        c2 = session.get(CompanyModel, "CO_900333444")
        c3 = session.get(CompanyModel, "CO_900555666")
        assert c1.website_status == "ONLINE_ACTIVE_HTTP200"
        assert c1.enrichment_status == "enriched"
        assert "automatizacion industrial" in (c1.business_summary or "")
        assert c2.website_status == "NO_WEBSITE_CONFIRMED"
        assert c2.enrichment_status == "no_website_confirmed"
        assert c3.website_status == "NO_INDEXED_PRESENCE"
        assert c3.enrichment_status == "exhausted_90d"

        # Habeas Data check: suppressed opt-out channel remained suppressed and unlinked
        sup = session.get(ContactChannelModel, "ch_suppressed_em")
        assert sup.suppressed_opt_out is True

    # Verify search_lakehouse_companies returns non-suppressed email (`ventas@...`) and NOT `optout@...`
    hits = adapter.search_lakehouse_companies(country="CO", keywords=["automatizacion"], limit=5)
    assert len(hits) == 1
    assert hits[0]["email"] == "ventas@innovatecandina.com.co"
    assert hits[0]["whatsapp"] == "+573109876543"


def test_runtime_toggle_and_dry_run_safety(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [{"tax_id": "800111222", "legal_name": "EMPRESA DRYRUN S.A.S.", "municipality": "Bogotá"}],
        country="CO",
    )

    # 1. Runtime toggle disabled -> skips cleanly
    settings_svc = RuntimeSettingsService(adapter)
    settings_svc.update("enricher_enabled", False, updated_by="test")
    service = LakehouseEnricherService(
        sql_adapter=adapter,
        dns_checker=lambda h: (False, ""),
    )
    res_disabled = service.run_batch(country="CO", limit=10, max_workers=1)
    assert res_disabled["status"] == "disabled"
    assert res_disabled["processed"] == 0

    # 2. Re-enable and run dry_run=True -> does NOT stamp enriched_at
    settings_svc.update("enricher_enabled", True, updated_by="test")
    res_dry = service.run_batch(country="CO", limit=10, max_workers=1, dry_run=True)
    assert res_dry["status"] == "ok"
    assert res_dry["processed"] == 1
    assert res_dry["exhausted_90d"] == 1

    with adapter._get_session() as session:
        comp = session.get(CompanyModel, "CO_800111222")
        assert comp.enriched_at is None
        assert comp.enrichment_status == "pending"


def test_enricher_job_runner_executes_multi_country_cleanly(monkeypatch):
    from src.entrypoints.workers import enricher_job_runner

    called_countries = []

    class _FakeService:
        def run_batch(self, country=None, limit=None, cooldown_days=None, max_workers=None, dry_run=False):
            called_countries.append((country, limit, max_workers, dry_run))
            return {
                "status": "ok",
                "country": country,
                "processed": 2,
                "p0_demand_count": 1,
                "enriched_cross_registry": 1,
                "enriched_dns_probe": 1,
                "no_website_confirmed": 0,
                "exhausted_90d": 0,
                "errors": 0,
                "sample_enriched": [],
                "elapsed_seconds": 0.12,
            }

    monkeypatch.setattr(enricher_job_runner, "LakehouseEnricherService", _FakeService)
    ok = enricher_job_runner.run_nightly_enrichment(
        countries=["DO", "CO", "EC"],
        limit_per_country=50,
        max_workers=8,
        dry_run=True,
    )
    assert ok is True
    assert called_countries == [
        ("DO", 50, 8, True),
        ("CO", 50, 8, True),
        ("EC", 50, 8, True),
    ]


def test_website_auditor_rejects_semver_emails_and_non_co_js_phones():
    from src.adapters.verifiers.website_auditor import WebsiteAuditor

    html = """
    <html>
      <head>
        <script>
          const pkg = "@formatjs/intl-segmenter@11.7.10";
          const fakeTs = 3097865384;
        </script>
      </head>
      <body>
        <p>Contacto: ventas@seandominican.com | Tel: (809) 262-0442</p>
      </body>
    </html>
    """
    contacts = WebsiteAuditor.extract_contacts_from_html(html, target_domain="seandominican.com", country_hint="DO")
    assert "intl-segmenter@11.7.10" not in contacts["emails"]
    assert contacts["primary_email"] == "ventas@seandominican.com"
    assert "+57 3097865384" not in contacts["phones"]
    assert "+1 809 262 0442" in contacts["phones"]


def test_duplicate_formatted_phone_and_placeholder_website_handling(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {
                "tax_id": "900888999",
                "legal_name": "CONSTRUCTORA PLACEHOLDER S.A.S.",
                "municipality": "Medellín",
                "website_url": "Sin Sitio Web Corporativo",
            }
        ],
        country="CO",
    )

    # 1. Duplicate formatted vs unformatted WhatsApp/phone in single persist call must NOT raise IntegrityError
    ok = adapter.record_company_enrichment_result(
        company_id="CO_900888999",
        website_url=None,
        website_status="NO_WEBSITE_CONFIRMED",
        enrichment_status="no_website_confirmed",
        enrichment_source="dns_probe",
        whatsapp="+573001112233",
        phone="+57 300 111 2233",
        additional_phones=["+57-300-111-2233"],
    )
    assert ok is True

    # 2. Reset enrichment_status to pending and seed a LeadModel with placeholder website -> Stage 1 MUST treat as no-website
    with adapter._get_session() as session:
        comp = session.get(CompanyModel, "CO_900888999")
        comp.enriched_at = None
        comp.enrichment_status = "pending"
        session.add(
            LeadModel(
                lead_id="CO_900888999",
                country="CO",
                tax_id="900888999",
                company_name="CONSTRUCTORA PLACEHOLDER S.A.S.",
                clean_name="constructora placeholder",
                city="Medellín",
                decision_maker_name="Gerencia",
                decision_maker_title="Gerente",
                website_url="Sin Sitio Web Corporativo",
                verified_email="gerencia@gmail.com",
                direct_mobile_phone="+57 300 111 2233",
            )
        )
        session.commit()

    service = LakehouseEnricherService(
        sql_adapter=adapter,
        dns_checker=lambda h: (False, ""),
        mx_resolver=lambda d: "gmail-smtp-in.l.google.com",
    )
    res = service.run_batch(country="CO", limit=5, max_workers=1)
    assert res["no_website_confirmed"] == 1
    assert res["enriched_cross_registry"] == 0
    with adapter._get_session() as session:
        comp = session.get(CompanyModel, "CO_900888999")
        assert comp.website_status == "NO_WEBSITE_CONFIRMED"
        assert comp.enrichment_status == "no_website_confirmed"


def test_gate1_natural_person_skip_and_deterministic_proof_rules():
    from src.application.services.lakehouse_enricher_service import (
        evaluate_guessed_domain_proof,
        is_corporate_entity_for_dns_guess,
    )

    # 1. Natural person in DO DGII (e.g. Jean Carlos Basulto Lopez) MUST NOT guess jeancarlos.com
    assert is_corporate_entity_for_dns_guess("Jean Carlos Basulto Lopez", trade_name="") is False
    assert generate_candidate_domains("Jean Carlos Basulto Lopez", trade_name="", country="DO") == []

    # Corporate suffix or distinct commercial brand passes
    assert is_corporate_entity_for_dns_guess("Industrias Banilejas, SAS", trade_name="") is True
    assert is_corporate_entity_for_dns_guess("Jean Carlos Basulto Lopez", trade_name="Ferreteria El Sol") is True

    # 2. Exact Tax ID on page -> instant deterministic pass even on .com
    verdict, tag = evaluate_guessed_domain_proof(
        final_url="https://acmecolombia.com",
        country="CO",
        legal_name="ACME INDUSTRIAL S.A.S.",
        tax_id="900123456",
        municipality="Bogotá",
        contacts={"business_evidence": {"footer_snippet": "ACME Industrial S.A.S. NIT 900.123.456-1"}},
    )
    assert verdict == "verified"
    assert tag == "tax_id"

    # 3. Wrong-country .com collision (no CO city/country/phone/NIT) -> REJECTED
    verdict_bad, tag_bad = evaluate_guessed_domain_proof(
        final_url="https://todoconstrucciones.com",
        country="CO",
        legal_name="TODO EN CONSTRUCCIONES CIVILES S.A.S.",
        tax_id="901999888",
        municipality="Medellín",
        contacts={
            "primary_email": "info@todoconstrucciones.com",
            "business_evidence": {
                "site_title": "Todo Construcciones | Reformas en Madrid",
                "footer_snippet": "Madrid, España - Construcciones integrales",
            },
        },
    )
    assert verdict_bad == "rejected"
    assert tag_bad == "com_missing_country_proof"

    # 4. Strict `.com` AND non-Tax-ID ccTLD WITH country + entity proof -> both route to Gate 2 AI Judge
    verdict_ai, tag_ai = evaluate_guessed_domain_proof(
        final_url="https://seandominican.com",
        country="DO",
        legal_name="SEAN DOMINICAN, SRL",
        tax_id="131999777",
        municipality="Santo Domingo",
        contacts={
            "primary_email": "ventas@seandominican.com",
            "primary_phone": "+1 809 555 9876",
            "business_evidence": {
                "site_title": "Sean Dominican | Santo Domingo, República Dominicana",
                "footer_snippet": "Sean Dominican SRL - Santo Domingo",
            },
        },
    )
    assert verdict_ai == "needs_ai_judge"
    assert tag_ai == "com_strict_pass"

    # Generic ccTLD without Tax ID on page (e.g. obrasciviles.com.co) MUST also route to Gate 2 AI Judge
    verdict_cc, tag_cc = evaluate_guessed_domain_proof(
        final_url="https://obrasciviles.com.co",
        country="CO",
        legal_name="OBRAS CIVILES DE ANTIOQUIA S.A.S",
        tax_id="900777888",
        municipality="Medellín",
        contacts={
            "primary_email": "info@obrasciviles.com.co",
            "primary_phone": "+57 311 552 8811",
            "business_evidence": {
                "site_title": "Obras Civiles Colombia",
                "footer_snippet": "Obras Civiles - Bogotá, Colombia",
            },
        },
    )
    assert verdict_cc == "needs_ai_judge"
    assert tag_cc == "cctld_strict_pass"


def test_gate2_fail_closed_ai_judge_and_uncorroborated_dns_miss(isolated_sql_adapter):
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {"tax_id": "131222333", "legal_name": "SEAN DOMINICAN, SRL", "municipality": "Santo Domingo"},
            {"tax_id": "131444555", "legal_name": "SOLIDO CONSTRUCTORA SRL", "municipality": "Santo Domingo"},
        ],
        country="DO",
    )

    # Give SOLIDO an existing phone (WITHOUT corroborated no-website marker) -> DNS miss MUST be NO_INDEXED_PRESENCE
    now = datetime.now(timezone.utc)
    with adapter._get_session() as session:
        ch = ContactChannelModel(
            channel_id="ch_solido_ph",
            channel_type="mobile_phone",
            normalized_value="+18095559999",
            raw_value="+1 809 555 9999",
            verification_state="unverified",
            created_at=now,
            updated_at=now,
        )
        session.add(ch)
        session.flush()
        session.add(
            CompanyChannelLinkModel(
                link_id="ccl_DO_131444555_ch_solido_ph",
                company_id="DO_131444555",
                channel_id="ch_solido_ph",
                channel_usage="headquarters_pbx",
                created_at=now,
            )
        )
        session.commit()

    def fake_dns(host: str):
        if host in ("seandominican.com", "solidoconstructora.com"):
            return True, f"mail.{host}"
        return False, ""

    fake_auditor = MagicMock()

    def fake_audit(url, name, trust_verified_url=False, country_hint="DO"):
        if "seandominican.com" in url:
            return (
                True,
                "https://seandominican.com",
                "OK",
                {
                    "primary_email": "ventas@seandominican.com",
                    "primary_phone": "+1 809 262 0442",
                    "phones": ["+1 809 262 0442"],
                    "business_evidence": {
                        "site_title": "Sean Dominican SRL | Santo Domingo",
                        "footer_snippet": "Sean Dominican SRL - Santo Domingo, República Dominicana",
                        "business_summary": "Sean Dominican — Servicios en Santo Domingo",
                    },
                },
            )
        return (
            True,
            "https://solidoconstructora.com",
            "OK",
            {
                "primary_email": "info@solidoconstructora.com",
                "primary_phone": "+1 809 777 8888",
                "phones": ["+1 809 777 8888"],
                "business_evidence": {
                    "site_title": "Solido Constructora | Santo Domingo",
                    "footer_snippet": "Solido Constructora - República Dominicana",
                    "business_summary": "Solido Constructora",
                },
            },
        )

    fake_auditor.audit_and_extract.side_effect = fake_audit

    # AI Judge approves Sean Dominican and REJECTS Solido Constructora (fail-closed)
    def fake_ai_judge(company, candidate_url, contacts):
        if "seandominican.com" in candidate_url:
            return True, "Sean Dominican SRL - Santo Domingo, República Dominicana"
        return False, "Different entity"

    service = LakehouseEnricherService(
        sql_adapter=adapter,
        dns_checker=fake_dns,
        mx_resolver=lambda d: f"mail.{d}",
        auditor_factory=lambda: fake_auditor,
        identity_verifier=fake_ai_judge,
    )

    res = service.run_batch(country="DO", limit=10, max_workers=1)
    assert res["enriched_dns_probe"] == 1
    assert res["rejected_unverified_domains"] == 1
    assert res["ai_judge_calls"] == 2
    assert res["no_website_confirmed"] == 0  # Uncorroborated DNS miss MUST NOT claim NO_WEBSITE_CONFIRMED
    assert res["exhausted_90d"] == 1

    with adapter._get_session() as session:
        c_ok = session.get(CompanyModel, "DO_131222333")
        c_rej = session.get(CompanyModel, "DO_131444555")
        assert c_ok.website_url == "https://seandominican.com"
        assert c_ok.enrichment_source == "dns_probe:ai_verified"
        assert c_rej.website_url is None
        assert c_rej.website_status == "NO_INDEXED_PRESENCE"


def test_gate3_placeholder_phones_and_reset_unverified_dns(isolated_sql_adapter):
    from src.adapters.verifiers.website_auditor import WebsiteAuditor

    # 1. Dummy WordPress phones & foreign tel: links MUST be rejected
    html = """
    <html><body>
      <a href="tel:+15552346789">Call Demo</a>
      <a href="tel:+34912345678">Spain Office</a>
      <a href="tel:0000000000">Zeros</a>
      <a href="tel:1234567890">Seq</a>
      <a href="tel:+573104529000">Real CO</a>
    </body></html>
    """
    contacts = WebsiteAuditor.extract_contacts_from_html(html, target_domain="empresa.com.co", country_hint="CO")
    assert "+15552346789" not in contacts["phones"]
    assert "+34912345678" not in contacts["phones"]
    assert "0000000000" not in contacts["phones"]
    assert "1234567890" not in contacts["phones"]
    assert "+573104529000" in contacts["phones"] or "+57 3104529000" in contacts["phones"]

    # 2. reset_unverified_dns_enrichment clears legacy `dns_probe` rows & bad channels, keeps `cross_registry`
    adapter = isolated_sql_adapter
    adapter.upsert_registry_companies(
        [
            {"tax_id": "101000011", "legal_name": "LEGACY GUESS SRL", "municipality": "Santo Domingo"},
            {"tax_id": "101000022", "legal_name": "VERIFIED CROSS SRL", "municipality": "Santo Domingo"},
        ],
        country="DO",
    )
    adapter.record_company_enrichment_result(
        company_id="DO_101000011",
        website_url="https://legacyguess.com",
        website_status="ONLINE_ACTIVE_HTTP200",
        enrichment_status="enriched",
        enrichment_source="dns_probe",
        email="intl-segmenter@11.7.10",
        phone="+15552346789",
    )
    adapter.record_company_enrichment_result(
        company_id="DO_101000022",
        website_url="https://verifiedcross.com.do",
        website_status="ONLINE_ACTIVE_HTTP200",
        enrichment_status="enriched",
        enrichment_source="cross_registry",
        email="ventas@verifiedcross.com.do",
        phone="+1 809 555 2222",
    )

    reset_stats = adapter.reset_unverified_dns_enrichment(country="ALL")
    assert reset_stats["reset_companies"] == 1
    assert reset_stats["purged_channels"] == 2

    with adapter._get_session() as session:
        c_legacy = session.get(CompanyModel, "DO_101000011")
        c_cross = session.get(CompanyModel, "DO_101000022")
        assert c_legacy.website_url is None
        assert c_legacy.enrichment_status == "pending"
        assert c_legacy.enriched_at is None
        assert c_cross.website_url == "https://verifiedcross.com.do"
        assert c_cross.enrichment_status == "enriched"
