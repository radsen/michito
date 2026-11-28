"""
Unit tests for BriefParserService spatial geocoding, colloquial regional tokens,
and geographic ambiguity detection (Phase 1 / Pillar 0).
"""

import pytest
from src.application.services.brief_parser_service import (
    BriefParserService,
    extract_geo_coordinates,
)


@pytest.fixture
def parser():
    return BriefParserService()


def test_extract_geo_coordinates_colombia():
    # Medellín coordinates
    res = extract_geo_coordinates("Proveedores cerca a 6.2442, -75.5812 para insumos")
    assert res is not None
    assert res["country"] == "CO"
    assert res["city"] == "Medellín"

    # Bogotá coordinates
    res = extract_geo_coordinates("Ubicación: 4.7110, -74.0721")
    assert res is not None
    assert res["country"] == "CO"
    assert res["city"] == "Bogotá"


def test_extract_geo_coordinates_dominican_republic():
    # Santo Domingo coordinates
    res = extract_geo_coordinates("Auditar empresas en 18.4861, -69.9312 urgentemente")
    assert res is not None
    assert res["country"] == "DO"
    assert res["city"] == "Santo Domingo"


def test_extract_geo_coordinates_ecuador():
    # Quito coordinates
    res = extract_geo_coordinates("Quiero proveedores en -0.1807, -78.4678")
    assert res is not None
    assert res["country"] == "EC"
    assert res["city"] == "Quito"


def test_parse_brief_colloquial_dominican_republic(parser):
    # 'todo republica' without 'dominicana' should resolve DO as primary candidate,
    # but flag ambiguity so the UI or engine requests confirmation
    query = "Proveedores en todo republica que venda locker para celulares y maletas"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "DO"
    assert res["city"] == "Santo Domingo"
    assert res["geographic_ambiguity"] is True
    assert "DO" in res["suggested_jurisdictions"]

    # Explicit 'republica dominicana' must NOT be flagged as ambiguous
    explicit_query = "Proveedores en toda republica dominicana que vendan lockers"
    res_explicit = parser.parse_brief(explicit_query, force_fallback=True)
    assert res_explicit["country"] == "DO"
    assert res_explicit["geographic_ambiguity"] is False


def test_parse_brief_colombian_neighborhood(parser):
    query = "Empresas de seguridad y vigilancia en El Poblado"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "CO"
    assert res["city"] == "Medellín"


def test_parse_brief_dominican_neighborhood(parser):
    query = "Bufetes de abogados corporativos en Piantini"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "DO"
    assert res["city"] == "Santo Domingo"


def test_parse_brief_ecuadorian_neighborhood(parser):
    query = "Distribuidoras de alimentos y bebidas en Cumbayá"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "EC"
    assert res["city"] == "Quito"


def test_parse_brief_gps_coordinates_integration(parser):
    query = "Fábricas de empaques plásticos 6.2442, -75.5812"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "CO"
    assert res["city"] == "Medellín"


def test_parse_brief_missing_geography_ambiguity_flag(parser):
    query = "Empresas especializadas en desarrollo de software y aplicaciones web"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["geographic_ambiguity"] is True
    assert "DO" in res["suggested_jurisdictions"]
    assert "CO" in res["suggested_jurisdictions"]
    assert "EC" in res["suggested_jurisdictions"]


def test_parse_brief_solitary_santiago_homonym(parser):
    # Solitary 'Santiago' must be flagged as ambiguous homonym between DO and CO
    query = "Empresas de software y telecomunicaciones en Santiago"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["is_homonym"] is True
    assert res["homonym_token"] == "santiago"
    assert res["geographic_ambiguity"] is True
    assert "DO" in res["suggested_jurisdictions"]
    assert "CO" in res["suggested_jurisdictions"]


def test_parse_brief_explicit_santiago_de_cali(parser):
    query = "Empresas de confección en Santiago de Cali"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "CO"
    assert res["city"] == "Cali"
    assert res["is_homonym"] is False


def test_parse_brief_explicit_santiago_de_los_caballeros(parser):
    query = "Distribuidores de ferretería en Santiago de los Caballeros"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["country"] == "DO"
    assert "Santiago" in res["city"]
    assert res["is_homonym"] is False


def test_parse_brief_unsupported_jurisdiction_santiago_de_chile(parser):
    query = "Proveedores de empaques en Santiago de Chile"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["unsupported_jurisdiction"] is not None
    assert "Chile" in res["unsupported_jurisdiction"]["name"]
    assert res["geographic_ambiguity"] is True


def test_parse_brief_unsupported_jurisdiction_mexico(parser):
    query = "Fabricantes de calzado en CDMX Mexico"
    res = parser.parse_brief(query, force_fallback=True)
    assert res["unsupported_jurisdiction"] is not None
    assert "México" in res["unsupported_jurisdiction"]["name"]
    assert res["geographic_ambiguity"] is True
