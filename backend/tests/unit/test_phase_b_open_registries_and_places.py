"""
Unit & Integration Tests for Phase B: Country-Agnostic 3-Layer Commercial Sourcing
  - Layer 1 Free Open Data: 🇩🇴 DGII_RNC.zip, 🇨🇴 Confecámaras RUES (c82u-588k), 🇪🇨 SRI RUC CSV
  - Lakehouse `companies` upsert, search, count, and Layer 3 cross-matching
  - Layer 3 Google Places API (New) disabled by default ($0) + monthly free-tier budget cap
"""

import io
import json
import zipfile
from unittest.mock import MagicMock, patch

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.harvesters.google_places_discovery_adapter import GooglePlacesDiscoveryAdapter
from src.adapters.registries.colombia.rues_soda_adapter import RuesSodaAdapter
from src.application.services.runtime_settings_service import RuntimeSettingsService
from scripts.ingest_open_registries import (
    ingest_dgii_rnc_zip,
    ingest_sri_ruc_csv,
    parse_dgii_rnc_lines,
    parse_sri_ruc_csv,
)


def _mock_http_response(payload):
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def test_dgii_rnc_zip_ingestion_and_lakehouse_lookup(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'dgii_phase_b.db'}"
    adapter = SqlOrderAdapter(database_url=db_url)

    # Create sample official pipe-delimited DGII_RNC.zip
    txt_content = "\n".join([
        "131045678|MOBILIARIO Y LOCKERS DEL CARIBE SRL|LOCKERS CARIBE|FABRICACION Y VENTA DE LOCKERS Y MUEBLES DE OFICINA|||||15/03/2018|ACTIVO|NORMAL",
        "131999111|EMPRESA SUSPENDIDA SRL|SUSPENDIDA|VENTA DE LOCKERS|||||10/01/2015|SUSPENDIDO|NORMAL",
        "00112345678|JUAN PEREZ|JUAN PEREZ|SERVICIOS PERSONALES|||||01/01/2020|ACTIVO|NORMAL",
    ])
    zip_path = tmp_path / "DGII_RNC.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("DGII_RNC.TXT", txt_content.encode("latin-1"))

    res = ingest_dgii_rnc_zip(adapter, source_path_or_url=str(zip_path), limit=100)
    assert res["parsed"] == 1
    assert res["upserted"] == 1

    # Sub-millisecond Lakehouse count & search ($0 cost)
    assert adapter.count_lakehouse_companies(country="DO", city="Nacional", keywords=["lockers"]) == 1
    found = adapter.search_lakehouse_companies(country="DO", city="Santo Domingo", keywords=["lockers"], limit=10)
    assert len(found) == 1
    assert found[0]["rnc"] == "131045678"
    assert found[0]["data_source"] == "LAKEHOUSE_LAYER1_DO_REGISTRY"


def test_sri_ruc_csv_ingestion_and_ecuador_lakehouse_lookup(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'sri_phase_b.db'}"
    adapter = SqlOrderAdapter(database_url=db_url)

    csv_path = tmp_path / "SRI_RUC_Pichincha.csv"
    csv_path.write_text(
        "NUMERO_RUC;RAZON_SOCIAL;NOMBRE_COMERCIAL;ESTADO_CONTRIBUYENTE;TIPO_CONTRIBUYENTE;CODIGO_CIIU;ACTIVIDAD_ECONOMICA;DESCRIPCION_PROVINCIA;DESCRIPCION_CANTON\n"
        "1792001122001;LOCKERS ANDINOS S.A.;LOCKERS ANDINOS;ACTIVO;SOCIEDAD;3100;FABRICACION DE MUEBLES Y LOCKERS METALICOS;PICHINCHA;QUITO\n"
        "1792001199001;INACTIVA S.A.;INACTIVA;SUSPENDIDO;SOCIEDAD;3100;MUEBLES;PICHINCHA;QUITO\n"
        "1711223344001;CARLOS GOMEZ;CARLOS;ACTIVO;PERSONA NATURAL;3100;MUEBLES;PICHINCHA;QUITO\n",
        encoding="latin-1",
    )

    res = ingest_sri_ruc_csv(adapter, csv_path=str(csv_path), limit=100)
    assert res["parsed"] == 1
    assert res["upserted"] == 1

    found = adapter.search_lakehouse_companies(country="EC", city="Quito", keywords=["lockers"], limit=10)
    assert len(found) == 1
    assert found[0]["ruc"] == "1792001122001"
    assert found[0]["city"] == "Quito"


def test_rues_soda_adapter_parses_active_colombian_corporations():
    mock_rows = [
        {
            "nit": "900555123",
            "razon_social": "LOCKERS INDUSTRIALES DE COLOMBIA S.A.S.",
            "nombre_comercial": "LOCKERS COLOMBIA",
            "cod_ciiu_act_econ_pri": "3110",
            "actividad_economica": "FABRICACION DE MUEBLES Y LOCKERS DE OFICINA",
            "municipio_comercial": "MEDELLIN",
            "departamento_comercial": "ANTIOQUIA",
            "correo_comercial": "ventas@lockerscolombia.co",
            "telefono_comercial_1": "3001112233",
            "organizacion_juridica": "SOCIEDAD POR ACCIONES SIMPLIFICADA",
        }
    ]
    adapter = RuesSodaAdapter(app_token="test_token")
    with patch("urllib.request.urlopen", return_value=_mock_http_response(mock_rows)) as mock_open:
        results = adapter.fetch_candidates(city="Medellín", ciiu_codes=["3110"], include_keywords=["lockers"], limit=10)
        assert mock_open.called
        assert len(results) == 1
        assert results[0]["nit"] == "900555123"
        assert results[0]["data_source"] == "CONFECAMARAS_RUES_OPEN_DATA"
        assert results[0]["email"] == "ventas@lockerscolombia.co"

    with patch("urllib.request.urlopen", return_value=_mock_http_response([{"total": "42"}])):
        assert adapter.count_candidates(city="Medellín", ciiu_codes=["3110"]) == 42


def test_google_places_disabled_by_default_and_enforces_budget_cap_and_l1_crossmatch(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'places_phase_b.db'}"
    sql_adapter = SqlOrderAdapter(database_url=db_url)

    # Seed Layer 1 DR company in Lakehouse for name cross-matching
    sql_adapter.upsert_registry_companies(
        [
            {
                "tax_id": "131045678",
                "legal_name": "Mobiliario Y Lockers Del Caribe SRL",
                "trade_name": "Lockers Caribe",
                "municipality": "Santo Domingo",
                "primary_ciiu": "3100",
                "business_summary": "Venta de lockers metalicos",
            }
        ],
        country="DO",
    )

    # Reset RuntimeSettingsService singleton for isolated test
    RuntimeSettingsService._instance = None
    rt = RuntimeSettingsService.get_instance(sql_adapter=sql_adapter)

    places = GooglePlacesDiscoveryAdapter(api_key="test_places_key", sql_adapter=sql_adapter)

    # 1. Default setting: enable_places_fallback=False -> ZERO HTTP calls ($0.00 cost)
    with patch("urllib.request.urlopen") as mock_open:
        res_off = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert res_off == []
        mock_open.assert_not_called()

    # 2. Enable via RuntimeSettingsService with monthly budget = 10 and 9 calls already consumed
    rt.update("enable_places_fallback", True, updated_by="test")
    rt.update("places_monthly_call_budget", 10, updated_by="test")
    places._increment_monthly_calls(9)

    mock_places_payload = {
        "places": [
            {
                "id": "ChIJTestPlace123",
                "displayName": {"text": "Lockers Caribe"},
                "formattedAddress": "Av. 27 de Febrero, Santo Domingo, República Dominicana",
                "internationalPhoneNumber": "+1 809-555-0199",
                "websiteUri": "https://www.lockerscaribe.com.do",
                "businessStatus": "OPERATIONAL",
                "primaryTypeDisplayName": {"text": "Tienda de mobiliario de oficina"},
            }
        ]
    }
    with patch("urllib.request.urlopen", return_value=_mock_http_response(mock_places_payload)) as mock_open:
        res_on = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert mock_open.call_count == 1
        assert len(res_on) == 1
        # Cross-matched against Layer 1 DGII RNC automatically!
        assert res_on[0]["rnc"] == "131045678"
        assert res_on[0]["data_source"] == "GOOGLE_PLACES_VERIFIED_L1_DO"
        assert res_on[0]["website_url"] == "https://www.lockerscaribe.com.do"

    # 3. Second call MUST be blocked immediately by monthly budget cap (1/1 used)
    with patch("urllib.request.urlopen") as mock_open_2:
        res_capped = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert res_capped == []
        mock_open_2.assert_not_called()

    RuntimeSettingsService._instance = None


def test_google_places_daily_cap_staging_log_prod_hitl_alert_and_human_override(tmp_path, monkeypatch):
    isolated_sql = SqlOrderAdapter(database_url=f"sqlite:///{tmp_path / 'places_daily.db'}")
    RuntimeSettingsService._instance = None
    rt = RuntimeSettingsService.get_instance(sql_adapter=isolated_sql)
    rt.update("enable_places_fallback", True, updated_by="test")
    rt.update("places_daily_call_budget", 2, updated_by="test")
    rt.update("places_monthly_call_budget", 900, updated_by="test")
    rt.update("places_allow_paid_overage", False, updated_by="test")

    places = GooglePlacesDiscoveryAdapter(api_key="fake-places-key", sql_adapter=isolated_sql)
    places._increment_daily_calls(2)  # Daily free cap (2/2) exhausted

    # 1. In Staging: halts at $0.00 and does NOT fire Prod cost-approval alert
    monkeypatch.setenv("ENVIRONMENT", "staging")
    with patch("src.adapters.alerts.webhook_alert_adapter.WebhookAlertAdapter.send_budget_cap_hitl_alert") as mock_alert, \
         patch("urllib.request.urlopen") as mock_open:
        res_stg = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert res_stg == []
        mock_open.assert_not_called()
        mock_alert.assert_not_called()

    # 2. In Production: halts at $0.00 AND fires strictly ONE deduplicated HITL cost-approval alert per day
    monkeypatch.setenv("ENVIRONMENT", "production")
    with patch("src.adapters.alerts.webhook_alert_adapter.WebhookAlertAdapter.send_budget_cap_hitl_alert") as mock_alert, \
         patch("urllib.request.urlopen") as mock_open:
        res_prod_1 = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        res_prod_2 = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert res_prod_1 == [] and res_prod_2 == []
        mock_open.assert_not_called()
        assert mock_alert.call_count == 1  # Strictly deduplicated per day!

    # 3. Human explicitly approves paid overage -> calls immediately resume
    rt.update("places_allow_paid_overage", True, updated_by="radsen")
    mock_payload = {
        "places": [
            {
                "id": "ChIJOveragePlace1",
                "displayName": {"text": "Muebles Metalicos RD"},
                "formattedAddress": "Santo Domingo, RD",
                "internationalPhoneNumber": "+1 809-555-7777",
                "websiteUri": "https://mueblesmetalicos.do",
                "businessStatus": "OPERATIONAL",
            }
        ]
    }
    with patch("urllib.request.urlopen", return_value=_mock_http_response(mock_payload)) as mock_open:
        res_approved = places.fetch_candidates(country="DO", city="Nacional", include_keywords=["lockers"], limit=5)
        assert mock_open.call_count == 1
        assert len(res_approved) == 1
        assert res_approved[0]["company_name"] == "Muebles Metalicos RD"

    RuntimeSettingsService._instance = None
