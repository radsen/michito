import io
import zipfile
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.adapters.db.models import (
    CompanyChannelLinkModel,
    CompanyModel,
    ContactChannelModel,
)
from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from scripts.ingest_open_registries import (
    ingest_dgii_rnc_zip,
    ingest_rues_colombia,
    ingest_sri_ruc_csv,
)
from src.entrypoints.workers.open_registry_refresher_job_runner import (
    run_open_registry_refresh,
)


@pytest.fixture
def tmp_adapter(tmp_path):
    db_file = tmp_path / "refresher_test.db"
    return SqlOrderAdapter(database_url=f"sqlite:///{db_file}")


def test_upsert_registry_companies_preserves_enrichment_habeas_data_and_rejected_domains(tmp_adapter):
    now = datetime.now(timezone.utc)
    with tmp_adapter._get_session() as session:
        c_enriched = CompanyModel(
            company_id="DO_131000111",
            tax_id="131000111",
            country="DO",
            legal_name="LOCKERS CARIBE SRL",
            clean_name="lockers caribe srl",
            municipality="Nacional",
            website_url="https://lockerscaribe.com.do",
            website_status="ONLINE_ACTIVE_HTTP200",
            business_summary="Fabricación y venta de lockers metálicos en RD",
            semantic_confidence=95.0,
            enrichment_priority=100,
            enrichment_status="enriched",
            enrichment_source="dns_probe",
            enriched_at=now,
        )
        c_rejected = CompanyModel(
            company_id="CO_900222333",
            tax_id="900222333",
            country="CO",
            legal_name="TALLER MEDELLIN SAS",
            clean_name="taller medellin sas",
            municipality="Medellín",
            website_url=None,
            website_status="NO_WEBSITE_CONFIRMED",
            enrichment_priority=100,
            enrichment_status="no_website_confirmed",
            enrichment_source="admin_rejected:ops@chiketto.co",
            enriched_at=now,
        )
        ch_optout = ContactChannelModel(
            channel_id="ch_optout_1",
            channel_type="email",
            normalized_value="no-contact@lockerscaribe.com.do",
            raw_value="no-contact@lockerscaribe.com.do",
            verification_state="smtp_deliverable",
            suppressed_opt_out=True,
        )
        link = CompanyChannelLinkModel(
            link_id="ccl_DO_131000111_ch_optout_1",
            company_id="DO_131000111",
            channel_id="ch_optout_1",
            channel_usage="sales_inbox",
        )
        session.add_all([c_enriched, c_rejected, ch_optout, link])
        session.commit()

    # Re-ingest both companies from monthly Layer 1 refresh with stale/partial fields
    tmp_adapter.upsert_registry_companies(
        [
            {
                "tax_id": "131000111",
                "legal_name": "LOCKERS CARIBE SRL",
                "trade_name": "Lockers Caribe",
                "municipality": "Santo Domingo",
                "primary_ciiu": "2599",
                "business_summary": "Generic DGII text should NOT overwrite AI summary",
                "website_url": "https://wrong-stale-url.com",
            }
        ],
        country="DO",
    )
    tmp_adapter.upsert_registry_companies(
        [
            {
                "tax_id": "900222333",
                "legal_name": "TALLER MEDELLIN SAS",
                "municipality": "Medellín",
                "website_url": "https://resurrected-bad-domain.com",
            }
        ],
        country="CO",
    )

    with tmp_adapter._get_session() as session:
        do_row = session.get(CompanyModel, "DO_131000111")
        assert do_row is not None
        assert do_row.website_url == "https://lockerscaribe.com.do"
        assert do_row.business_summary == "Fabricación y venta de lockers metálicos en RD"
        assert do_row.enrichment_priority == 100
        assert do_row.enrichment_status == "enriched"
        assert do_row.enrichment_source == "dns_probe"
        # Missing fields backfilled cleanly
        assert do_row.trade_name == "Lockers Caribe"
        assert do_row.primary_ciiu == "2599"
        assert do_row.municipality == "Santo Domingo"

        # Habeas Data opt-out flag completely intact
        ch = session.get(ContactChannelModel, "ch_optout_1")
        assert ch is not None
        assert ch.suppressed_opt_out is True

        # Admin-rejected no_website_confirmed company must NOT get stale website restored
        co_row = session.get(CompanyModel, "CO_900222333")
        assert co_row is not None
        assert co_row.website_url is None
        assert co_row.enrichment_status == "no_website_confirmed"


def test_ingest_sri_ruc_supports_zip_and_csv(tmp_adapter, tmp_path):
    csv_content = (
        "NUMERO_RUC;RAZON_SOCIAL;NOMBRE_COMERCIAL;ESTADO_CONTRIBUYENTE;TIPO_CONTRIBUYENTE;CODIGO_CIIU;ACTIVIDAD_ECONOMICA;DESCRIPCION_CANTON;DESCRIPCION_PROVINCIA\n"
        "1790012345001;SOLUCIONES ANDINAS S.A.;SOLANDINAS;ACTIVO;SOCIEDAD;6201;Desarrollo de software;QUITO;PICHINCHA\n"
        "1712345678001;JUAN PEREZ;TIENDA JUAN;ACTIVO;PERSONA NATURAL;4711;Comercio menor;QUITO;PICHINCHA\n"
        "0990098765001;INACTIVA CIA LTDA;INACTIVA;SUSPENDIDO;SOCIEDAD;4690;Comercio;GUAYAQUIL;GUAYAS\n"
    )
    zip_path = tmp_path / "SRI_RUC.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("SRI_RUC_Pichincha.csv", csv_content.encode("latin-1"))

    res = ingest_sri_ruc_csv(tmp_adapter, csv_path=str(zip_path), limit=100)
    assert res["country"] == "EC"
    assert res["parsed"] == 1
    assert res["upserted"] == 1

    with tmp_adapter._get_session() as session:
        row = session.get(CompanyModel, "EC_1790012345001")
        assert row is not None
        assert row.primary_ciiu == "6201"
        assert row.municipality == "Quito"


def test_ingest_rues_colombia_paginates_offsets(tmp_adapter):
    page1 = [
        {"tax_id": f"90000000{i}", "company_name": f"EMPRESA {i} SAS", "city": "Medellín", "ciiu_code": "6201"}
        for i in range(1, 4)
    ]
    page2 = [
        {"tax_id": "900000004", "company_name": "EMPRESA 4 SAS", "city": "Medellín", "ciiu_code": "6201"}
    ]

    def fake_fetch(self, city="", limit=500, offset=0):
        if offset == 0:
            return page1
        if offset == 3:
            return page2
        return []

    with patch("scripts.ingest_open_registries.RuesSodaAdapter.fetch_candidates", side_effect=fake_fetch, autospec=True):
        res = ingest_rues_colombia(tmp_adapter, cities=["Medellín"], limit_per_city=5, page_size=3)
    assert res["parsed"] == 4
    assert res["upserted"] == 4


def test_open_registry_refresher_job_runner_isolates_country_failures(tmp_adapter, tmp_path):
    # Prepare local DGII ZIP
    dgii_zip = tmp_path / "DGII_RNC.zip"
    dgii_txt = "131999888|DISTRIBUIDORA CARIBE SRL|DISTCARIBE|VENTA DE EQUIPOS|0|0|0|0|2020-01-01|ACTIVO|NORMAL\n"
    with zipfile.ZipFile(dgii_zip, "w") as zf:
        zf.writestr("DGII_RNC.TXT", dgii_txt.encode("latin-1"))

    # Dry run succeeds without mutating DB
    dry = run_open_registry_refresh(countries=["DO", "CO", "EC"], dry_run=True, db_adapter=tmp_adapter)
    assert dry["ok"] is True
    assert dry["dry_run"] is True

    # Real run: DO succeeds, CO raises simulated portal error, EC succeeds -> fault isolated
    with patch(
        "src.entrypoints.workers.open_registry_refresher_job_runner.ingest_rues_colombia",
        side_effect=RuntimeError("datos.gov.co 503"),
    ), patch(
        "src.entrypoints.workers.open_registry_refresher_job_runner.ingest_ecuador_open_registries",
        return_value={"country": "EC", "source": "sercop_supercias", "parsed": 5, "upserted": 5, "elapsed_seconds": 0.2},
    ):
        summary = run_open_registry_refresh(
            countries=["DO", "CO", "EC"],
            do_source=str(dgii_zip),
            do_limit=100,
            db_adapter=tmp_adapter,
        )

    assert summary["ok"] is False
    assert "DO" in summary["results"] and summary["results"]["DO"]["upserted"] == 1
    assert "EC" in summary["results"] and summary["results"]["EC"]["upserted"] == 5
    assert "CO" in summary["failures"]
