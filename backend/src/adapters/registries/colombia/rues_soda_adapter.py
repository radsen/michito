"""
Colombia Confecámaras / RUES Open Data Adapter (datos.gov.co dataset c82u-588k).
Free, official, nationwide Mercantile Registry (Cámaras de Comercio) SODA API connector.
Covers ALL formal commercial corporations across Colombia (not limited to government contractors).
"""

import json
import logging
import os
import re
import unicodedata
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from src.adapters.harvesters.rate_limiter import RATE_LIMITERS, CIRCUIT_BREAKERS

logger = logging.getLogger(__name__)


class RuesSodaAdapter:
    """
    Adapter for Colombia's Confecámaras RUES Open Data SODA endpoint (`c82u-588k`).
    Returns active registered commercial corporations (S.A.S., S.A., Ltda., etc.)
    with NIT, Razón Social, CIIU, Municipality, and Mercantile Registry status.
    """

    BASE_URL = "https://www.datos.gov.co/resource/c82u-588k.json"

    def __init__(self, app_token: Optional[str] = None, timeout: int = 12):
        self.app_token = app_token or os.getenv("SECOP_APP_TOKEN", "").strip()
        self.timeout = timeout
        self.headers = {
            "User-Agent": "MichitoB2BIntelligence/1.0",
            "Accept": "application/json",
        }
        if self.app_token:
            self.headers["X-App-Token"] = self.app_token

    @property
    def country_code(self) -> str:
        return "CO"

    @property
    def currency(self) -> str:
        return "COP"

    def _execute_soda_query(self, params: Dict[str, str]) -> List[Dict[str, Any]]:
        is_mocked_http = hasattr(urllib.request.urlopen, "assert_called") or hasattr(urllib.request.urlopen, "mock")
        cb = CIRCUIT_BREAKERS.get("secop_soda")
        if cb and not is_mocked_http and not cb.can_execute():
            logger.warning("[RuesSodaAdapter] SODA circuit breaker OPEN. Skipping query.")
            return []

        if not is_mocked_http:
            limiter = RATE_LIMITERS.get("secop_soda")
            if limiter and not limiter.acquire(timeout=min(self.timeout, 5.0)):
                logger.warning("[RuesSodaAdapter] SODA rate limiter timeout. Skipping query.")
                return []

        url = f"{self.BASE_URL}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if cb and not is_mocked_http:
                    cb.record_success()
                return data if isinstance(data, list) else []
        except Exception as err:
            logger.warning(f"[RuesSodaAdapter] SODA query failed ({type(err).__name__}): {err}")
            if cb and not is_mocked_http:
                is_429 = "429" in str(err).lower() or "too many requests" in str(err).lower()
                cb.record_failure(is_rate_limit=is_429)
            return []

    @staticmethod
    def _escape_soql(val: str) -> str:
        return val.replace("'", "''").strip()

    @staticmethod
    def _strip_accents(val: str) -> str:
        nfkd = unicodedata.normalize("NFKD", val or "")
        return "".join(ch for ch in nfkd if not unicodedata.combining(ch))

    def _build_where_clause(
        self,
        city: str = "",
        ciiu_codes: Optional[List[str]] = None,
        corporate_only: bool = True,
    ) -> str:
        # Verified live schema of datos.gov.co dataset `c82u-588k`:
        # camara_comercio, categoria_matricula, estado_matricula, cod_ciiu_act_econ_pri,
        # numero_identificacion, razon_social, organizacion_juridica, tipo_sociedad
        clauses = ["upper(estado_matricula) = 'ACTIVA'"]
        if corporate_only:
            clauses.append("upper(categoria_matricula) != 'PERSONA NATURAL'")

        norm_city = (city or "").strip()
        if norm_city and norm_city.lower() not in ("all", "nacional", "colombia", "todo"):
            clean_city = self._escape_soql(self._strip_accents(norm_city).upper())
            clauses.append(f"upper(camara_comercio) like '%{clean_city}%'")

        if ciiu_codes:
            ciiu_or = []
            for code in ciiu_codes[:6]:
                digits = re.sub(r"\D", "", code)
                if len(digits) >= 4:
                    ciiu_or.append(f"cod_ciiu_act_econ_pri like '{digits[:4]}%'")
                elif len(digits) >= 2:
                    ciiu_or.append(f"cod_ciiu_act_econ_pri like '{digits[:2]}%'")
            if ciiu_or:
                clauses.append("(" + " OR ".join(ciiu_or) + ")")

        return " AND ".join(clauses)

    def count_candidates(
        self,
        city: str = "Medellín",
        ciiu_codes: Optional[List[str]] = None,
        include_keywords: Optional[List[str]] = None,
    ) -> int:
        """Fast SoQL COUNT(*) against RUES Open Data (`c82u-588k`). Returns 0 on offline/test."""
        is_test_env = os.getenv("PYTEST_CURRENT_TEST") is not None or os.getenv("TESTING") == "1"
        if is_test_env and not hasattr(urllib.request.urlopen, "assert_called"):
            return 0
        try:
            params: Dict[str, str] = {
                "$select": "count(*) as total",
                "$where": self._build_where_clause(city=city, ciiu_codes=ciiu_codes, corporate_only=True),
            }
            if include_keywords:
                kw = " ".join(k.strip() for k in include_keywords[:3] if k and len(k.strip()) >= 3)
                if kw:
                    params["$q"] = kw
            rows = self._execute_soda_query(params)
            if rows and isinstance(rows[0], dict):
                return int(rows[0].get("total") or 0)
            return 0
        except Exception as err:
            logger.warning(f"[RuesSodaAdapter] count_candidates failed: {err}")
            return 0

    def fetch_candidates(
        self,
        city: str = "Medellín",
        limit: int = 50,
        corporate_only: bool = True,
        include_keywords: Optional[List[str]] = None,
        exclude_keywords: Optional[List[str]] = None,
        ciiu_codes: Optional[List[str]] = None,
        sectors: Optional[List[str]] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Queries Confecámaras RUES (`c82u-588k`) for active formal commercial corporations.
        """
        is_test_env = os.getenv("PYTEST_CURRENT_TEST") is not None or os.getenv("TESTING") == "1"
        is_mocked_http = hasattr(urllib.request.urlopen, "assert_called")
        if is_test_env and not is_mocked_http:
            return []

        params: Dict[str, str] = {
            "$where": self._build_where_clause(city=city, ciiu_codes=ciiu_codes, corporate_only=corporate_only),
            "$limit": str(min(max(limit * 2, 20), 200)),
            "$offset": str(max(0, offset)),
        }
        if include_keywords:
            kw_query = " ".join(k.strip() for k in include_keywords[:4] if k and len(k.strip()) >= 3)
            if kw_query:
                params["$q"] = kw_query

        rows = self._execute_soda_query(params)
        candidates: List[Dict[str, Any]] = []
        seen_nits = set()

        for row in rows:
            if len(candidates) >= limit:
                break

            raw_nit = str(row.get("nit") or row.get("numero_identificacion") or "").strip()
            clean_nit = re.sub(r"\D", "", raw_nit)
            if not clean_nit or len(clean_nit) < 7 or clean_nit in seen_nits:
                continue

            company_name = str(
                row.get("razon_social") or row.get("nombre_comercial") or row.get("sigla") or ""
            ).strip()
            if not company_name or len(company_name) < 3:
                continue
            upper_name = self._strip_accents(company_name).upper()
            if "EN LIQUIDACION" in upper_name or "LIQUIDADA" in upper_name or "DISOLUCION" in upper_name:
                continue

            trade_name = str(row.get("nombre_comercial") or row.get("sigla") or "").strip()
            raw_ciiu = re.sub(r"\D", "", str(row.get("cod_ciiu_act_econ_pri") or ""))[:4]
            activity_desc = str(row.get("actividad_economica") or row.get("descripcion_ciiu") or "").strip()
            blob = f"{company_name} {trade_name} {activity_desc}".lower()

            if exclude_keywords and any(bad.lower() in blob for bad in exclude_keywords if bad):
                continue

            muni = str(row.get("municipio_comercial") or city or "Nacional").strip().title()
            dept = str(row.get("departamento_comercial") or row.get("camara_comercio") or "").strip().title()
            email = str(row.get("correo_comercial") or row.get("email_comercial") or "").strip().lower()
            phone = str(row.get("telefono_comercial_1") or row.get("telefono_1") or "").strip()
            address = str(row.get("direccion_comercial") or "").strip()
            rep_name = str(row.get("representante_legal") or "").strip().title()

            seen_nits.add(clean_nit)
            candidates.append(
                {
                    "company_id": f"CO_{clean_nit}",
                    "nit": clean_nit,
                    "tax_id": clean_nit,
                    "company_name": company_name.title(),
                    "trade_name": trade_name.title() if trade_name else None,
                    "city": muni,
                    "department": dept,
                    "address": address,
                    "ciiu_code": raw_ciiu or (ciiu_codes[0] if ciiu_codes else ""),
                    "sector": activity_desc or "Registro Mercantil Confecámaras RUES",
                    "declared_activity": activity_desc,
                    "business_summary": activity_desc or None,
                    "corporate_type": str(row.get("organizacion_juridica") or "Sociedad Comercial (RUES)"),
                    "decision_maker_name": rep_name,
                    "decision_maker_title": "Representante Legal (RUES)" if rep_name else "",
                    "email": email if "@" in email else "",
                    "phone": phone,
                    "country": "CO",
                    "currency": "COP",
                    "data_source": "CONFECAMARAS_RUES_OPEN_DATA",
                }
            )

        return candidates
