"""
Unit and Integration Tests for Dynamic Concentric Geolocation & Zero-Drop Volume Fulfillment.
Verifies:
1. Multi-country concentric hierarchy resolution (🇨🇴, 🇩🇴, 🇪🇨).
2. Autonomous ring cascading when physical TAM in primary municipality is exhausted.
3. Strict preservation of strict_city bounds when explicitly requested.
4. Transparent deliverables tagging ('Exact City Match', 'Metropolitan Area Match', 'Regional Expansion Match').
"""

import os
import pytest
from unittest.mock import MagicMock

from src.application.services.location_taxonomy_service import LocationTaxonomyService, LocationHierarchy
from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase
from src.adapters.export.excel_dossier_adapter import ExcelDossierAdapter


def test_location_hierarchy_concentric_classification():
    service = LocationTaxonomyService()

    # 1. Colombia 🇨🇴: Bucaramanga
    bga_hier = service.resolve_location("CO", "Bucaramanga")
    assert bga_hier.city_name == "Bucaramanga"
    r0, badge0 = bga_hier.get_ring_for_city("Bucaramanga")
    assert r0 == 0
    assert badge0 == "Exact City Match"

    r1, badge1 = bga_hier.get_ring_for_city("Floridablanca")
    assert r1 == 1
    assert badge1 == "Metropolitan Area Match"

    r2, badge2 = bga_hier.get_ring_for_city("Barrancabermeja")
    assert r2 == 2
    assert badge2 == "Regional Expansion Match"

    r4, badge4 = bga_hier.get_ring_for_city("Bogotá")
    assert r4 == 4
    assert badge4 == "National Scope Match"

    # 2. Dominican Republic 🇩🇴: Santiago de los Caballeros
    stg_hier = service.resolve_location("DO", "Santiago")
    assert "Santiago" in stg_hier.city_name
    r0_do, badge0_do = stg_hier.get_ring_for_city("Santiago de los Caballeros")
    assert r0_do == 0
    assert badge0_do == "Exact City Match"

    r1_do, badge1_do = stg_hier.get_ring_for_city("Tamboril")
    assert r1_do == 1
    assert badge1_do == "Metropolitan Area Match"

    r2_do, badge2_do = stg_hier.get_ring_for_city("Moca")
    assert r2_do == 2
    assert badge2_do == "Regional Expansion Match"

    # 3. Ecuador 🇪🇨: Cuenca
    cue_hier = service.resolve_location("EC", "Cuenca")
    assert cue_hier.city_name == "Cuenca"
    r0_ec, badge0_ec = cue_hier.get_ring_for_city("Cuenca")
    assert r0_ec == 0
    assert badge0_ec == "Exact City Match"

    r1_ec, badge1_ec = cue_hier.get_ring_for_city("Gualaceo")
    assert r1_ec == 1
    assert badge1_ec == "Metropolitan Area Match"


def test_location_hierarchy_expansion_rings():
    service = LocationTaxonomyService()
    bga_hier = service.resolve_location("CO", "Bucaramanga")

    # Base scope: metro_area (rings 0 and 1)
    exp_rings = bga_hier.get_expansion_rings(current_max_ring=1)
    ring_indices = [r[0] for r in exp_rings]

    # Must contain Ring 2 (Lebrija, Barrancabermeja) and National Hubs Ring
    assert 2 in ring_indices
    assert any(r_idx >= 3 for r_idx in ring_indices)

    # National scope contains major hubs
    national_ring = [r for r in exp_rings if r[0] >= 3][0]
    assert "Bogotá" in national_ring[1]
    assert "Medellín" in national_ring[1]


def test_concentric_geolocation_zero_drop_fulfillment(tmp_path):
    """
    Test scenario:
    A buyer orders 4 corporate leads in Bucaramanga.
    Ring 0 (Bucaramanga) only has 2 companies.
    Ring 1 (Floridablanca) has 1 company.
    Ring 2 (Barrancabermeja) has 1 company.
    Engine must autonomously cascade across concentric rings to fulfill 4/4 leads (100% quota)
    and tag each lead with its exact transparent fulfillment match badge.
    """
    candidate_catalog = {
        "Bucaramanga": [
            {
                "company_name": "Locker Metal BGA SAS",
                "nit": "901111111-1",
                "city": "Bucaramanga",
                "department": "Santander",
                "email": "ventas@lockerbga.com",
                "phone": "+57 315 111 2233",
                "website": "https://lockerbga.com",
                "ciiu_code": "2599",
                "decision_maker_name": "Carlos Gomez",
                "decision_maker_title": "Gerente General",
            },
            {
                "company_name": "Mobiliario Santander SAS",
                "nit": "901222222-2",
                "city": "Bucaramanga",
                "department": "Santander",
                "email": "contacto@mobiliariosantander.co",
                "phone": "+57 316 222 3344",
                "website": "https://mobiliariosantander.co",
                "ciiu_code": "2599",
                "decision_maker_name": "Ana Maria Silva",
                "decision_maker_title": "Representante Legal",
            },
        ],
        "Floridablanca": [
            {
                "company_name": "Estructuras Metálicas Florida SAS",
                "nit": "901333333-3",
                "city": "Floridablanca",
                "department": "Santander",
                "email": "comercial@metalicasflorida.com",
                "phone": "+57 317 333 4455",
                "website": "https://metalicasflorida.com",
                "ciiu_code": "2599",
                "decision_maker_name": "Luis Morales",
                "decision_maker_title": "Director Comercial",
            },
        ],
        "Girón": [],
        "Piedecuesta": [],
        "Lebrija": [],
        "Barrancabermeja": [
            {
                "company_name": "Industrias del Puerto Barranca SAS",
                "nit": "901444444-4",
                "city": "Barrancabermeja",
                "department": "Santander",
                "email": "ventas@industriasbarranca.co",
                "phone": "+57 318 444 5566",
                "website": "https://industriasbarranca.co",
                "ciiu_code": "2599",
                "decision_maker_name": "Jorge Delgado",
                "decision_maker_title": "Gerente de Operaciones",
            },
        ],
    }

    mock_secop = MagicMock()
    mock_secop.fetch_candidates.side_effect = lambda city="", **kw: candidate_catalog.get(city, [])

    mock_contracts = MagicMock()
    mock_contracts.fetch_contracts_summary.return_value = {
        "has_contracts": False,
        "total_value_cop": 0,
        "total_value_display": "$0 COP",
        "top_contract_entity": "",
        "top_contract_value_display": "$0 COP",
        "top_contract_object": "",
        "intent_level": "Estándar",
    }

    # Setup Use Case
    use_case = GenerateProspectsUseCase(
        harvester_co=mock_secop,
        contracts_adapter=mock_contracts,
        underwriter=None,
    )

    campaign_spec = {
        "country": "CO",
        "city": "Bucaramanga",
        "quota": 4,
        "tier": 2,
        "geographic_scope": "metro_area",
        "output_format": "both",
    }

    res = use_case.execute(campaign_spec, dry_run=True)

    assert res["status"] == "success"
    # Zero-Drop Guarantee: all 4 leads delivered!
    t_fulfillment = list(res["territory_fulfillment"].values())[0]
    assert t_fulfillment["delivered_count"] == 4
    assert t_fulfillment["fulfillment_status"] == "FULLY_FULFILLED"
    assert t_fulfillment["scope_applied"] == "dynamic_concentric_expansion"
    assert "ring_0" in t_fulfillment["rings_scanned"]
    assert "ring_1" in t_fulfillment["rings_scanned"]
    assert "ring_2" in t_fulfillment["rings_scanned"]

    # Verify Teaser List transparent match tags
    teasers = res.get("sample_teaser", [])
    assert len(teasers) >= 3
    match_badges = {t["fulfillment_match_type"] for t in teasers}
    assert "Exact City Match" in match_badges

    # Verify leads deliverables tagging
    leads = res.get("leads", [])
    assert len(leads) == 4
    all_badges = {l["fulfillment_match_type"] for l in leads}
    assert "Exact City Match" in all_badges
    assert "Metropolitan Area Match" in all_badges
    assert "Regional Expansion Match" in all_badges

    rings = {l["concentric_ring"] for l in leads}
    assert "ring_0" in rings
    assert "ring_1" in rings
    assert "ring_2" in rings


def test_concentric_geolocation_strict_city_preservation():
    """
    Test scenario:
    Buyer explicitly specifies `geographic_scope: 'strict_city'`.
    Even if Bucaramanga only has 2 companies and quota is 10,
    the engine MUST strictly stay within Ring 0 and NOT expand to Floridablanca or Barrancabermeja.
    """
    candidate_catalog = {
        "Bucaramanga": [
            {
                "company_name": "Locker Metal BGA SAS",
                "nit": "901111111-1",
                "city": "Bucaramanga",
                "email": "ventas@lockerbga.com",
                "phone": "+57 315 111 2233",
                "website": "https://lockerbga.com",
                "ciiu_code": "2599",
                "decision_maker_name": "Carlos Gomez",
                "decision_maker_title": "Gerente General",
            },
        ],
        "Floridablanca": [
            {
                "company_name": "Estructuras Metálicas Florida SAS",
                "nit": "901333333-3",
                "city": "Floridablanca",
                "email": "comercial@metalicasflorida.com",
                "phone": "+57 317 333 4455",
                "website": "https://metalicasflorida.com",
                "ciiu_code": "2599",
                "decision_maker_name": "Luis Morales",
                "decision_maker_title": "Director Comercial",
            },
        ],
    }

    mock_secop = MagicMock()
    mock_secop.fetch_candidates.side_effect = lambda city="", **kw: candidate_catalog.get(city, [])

    mock_contracts = MagicMock()
    mock_contracts.fetch_contracts_summary.return_value = {
        "has_contracts": False,
        "total_value_cop": 0,
        "total_value_display": "$0 COP",
        "top_contract_entity": "",
        "top_contract_value_display": "$0 COP",
        "top_contract_object": "",
        "intent_level": "Estándar",
    }

    use_case = GenerateProspectsUseCase(
        harvester_co=mock_secop,
        contracts_adapter=mock_contracts,
        underwriter=None,
    )

    campaign_spec = {
        "country": "CO",
        "city": "Bucaramanga",
        "quota": 10,
        "tier": 2,
        "geographic_scope": "strict_city",  # Strict boundary requested
        "output_format": "both",
    }

    res = use_case.execute(campaign_spec, dry_run=True)

    assert res["status"] == "success"
    t_fulfillment = list(res["territory_fulfillment"].values())[0]
    # Only 1 lead delivered because Ring 0 has only 1, and expansion was forbidden
    assert t_fulfillment["delivered_count"] == 1
    assert t_fulfillment["fulfillment_status"] == "TERRITORY_TAM_EXHAUSTED"
    assert t_fulfillment["scope_applied"] == "strict_city"
    assert t_fulfillment["rings_scanned"] == ["ring_0"]
