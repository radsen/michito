"""
Layer 3 Country-Agnostic Commercial Discovery Adapter (Google Places API New — Text Search).

Cost & Financial Model Guardrails:
1. Disabled by default via RuntimeSettingsService (`enable_places_fallback=False`, $0.00 cost).
2. Strictly last-resort in the free-first waterfall (only runs when Lakehouse + Layer 1 Open Data
   + Layer 2 Gov Procurement cannot fill the order's verified quota).
3. Enforces BOTH `places_max_calls_per_order` (default 3) AND `places_monthly_call_budget`
   (default 900/month — strictly inside Google's 1,000 free requests/month Enterprise tier).
4. Uses minimal Field Mask (displayName, formattedAddress, nationalPhoneNumber, websiteUri,
   businessStatus, primaryTypeDisplayName) and cross-matches discoveries against Layer 1
   PostgreSQL `companies` to attach verified NIT/RNC/RUC legal standing whenever available.
"""

import hashlib
import json
import logging
import os
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

COUNTRY_NAMES = {
    "CO": "Colombia",
    "DO": "República Dominicana",
    "EC": "Ecuador",
    "MX": "México",
    "CL": "Chile",
    "PE": "Perú",
    "PA": "Panamá",
    "CR": "Costa Rica",
}

COUNTRY_CURRENCIES = {
    "CO": "COP",
    "DO": "DOP",
    "EC": "USD",
    "MX": "MXN",
    "CL": "CLP",
    "PE": "PEN",
}


class GooglePlacesDiscoveryAdapter:
    """
    Country-agnostic B2B commercial business discovery via Google Places API (New) Text Search.
    """

    ENDPOINT = "https://places.googleapis.com/v1/places:searchText"
    FIELD_MASK = (
        "places.id,"
        "places.displayName,"
        "places.formattedAddress,"
        "places.nationalPhoneNumber,"
        "places.internationalPhoneNumber,"
        "places.websiteUri,"
        "places.businessStatus,"
        "places.primaryTypeDisplayName,"
        "nextPageToken"
    )

    def __init__(
        self,
        api_key: Optional[str] = None,
        sql_adapter: Optional[Any] = None,
        timeout: int = 12,
    ):
        self.api_key = (api_key or os.getenv("GOOGLE_PLACES_API_KEY") or "").strip()
        self.sql_adapter = sql_adapter
        self.timeout = timeout
        self._monthly_calls_cache: Dict[str, int] = {}
        self._daily_calls_cache: Dict[str, int] = {}
        self._alerted_days_cache: Set[str] = set()

    @staticmethod
    def _month_counter_key() -> str:
        return f"places_calls_{datetime.now(timezone.utc).strftime('%Y_%m')}"

    @staticmethod
    def _day_counter_key() -> str:
        return f"places_calls_{datetime.now(timezone.utc).strftime('%Y_%m_%d')}"

    @staticmethod
    def _day_alert_key() -> str:
        return f"places_cap_alerted_{datetime.now(timezone.utc).strftime('%Y_%m_%d')}"

    def _get_daily_calls_used(self) -> int:
        key = self._day_counter_key()
        if self.sql_adapter and hasattr(self.sql_adapter, "get_system_setting"):
            try:
                raw = self.sql_adapter.get_system_setting(key)
                if raw is not None:
                    return int(raw)
            except Exception:
                pass
        return self._daily_calls_cache.get(key, 0)

    def _increment_daily_calls(self, delta: int = 1) -> int:
        key = self._day_counter_key()
        new_val = self._get_daily_calls_used() + delta
        self._daily_calls_cache[key] = new_val
        if self.sql_adapter and hasattr(self.sql_adapter, "set_system_setting"):
            try:
                self.sql_adapter.set_system_setting(key, str(new_val), updated_by="places_budget_guard")
            except Exception:
                pass
        return new_val

    def _handle_cap_reached(
        self,
        cap_scope: str,
        daily_used: int,
        daily_cap: int,
        monthly_used: int,
        monthly_cap: int,
        country: str,
        query_preview: str,
    ) -> None:
        """
        Environment-aware budget ceiling handler:
        - Staging/Dev: logs an explicit free-tier cap notice and halts at $0.00.
        - Production: halts at $0.00 AND sends 1 deduplicated P1 HITL Slack cost-approval
          card per UTC day so operators can authorize paid overage if desired.
        """
        env = (os.getenv("ENVIRONMENT") or "development").strip().lower()
        if env in ("prod", "production"):
            alert_key = self._day_alert_key()
            already_alerted = alert_key in self._alerted_days_cache
            if not already_alerted and self.sql_adapter and hasattr(self.sql_adapter, "get_system_setting"):
                try:
                    already_alerted = bool(self.sql_adapter.get_system_setting(alert_key))
                except Exception:
                    pass
            logger.warning(
                f"[GooglePlacesDiscovery] [PROD CAP REACHED] {cap_scope} free-tier cap reached "
                f"(Daily: {daily_used}/{daily_cap}, Monthly: {monthly_used}/{monthly_cap}). "
                f"Halting Layer 3 calls at $0.00 pending human cost approval."
            )
            if not already_alerted:
                self._alerted_days_cache.add(alert_key)
                if self.sql_adapter and hasattr(self.sql_adapter, "set_system_setting"):
                    try:
                        self.sql_adapter.set_system_setting(alert_key, "1", updated_by="places_budget_guard")
                    except Exception:
                        pass
                try:
                    from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
                    WebhookAlertAdapter().send_budget_cap_hitl_alert(
                        service_name="Google Places API (Layer 3)",
                        cap_scope=cap_scope,
                        daily_used=daily_used,
                        daily_cap=daily_cap,
                        monthly_used=monthly_used,
                        monthly_cap=monthly_cap,
                        country=country,
                        query_preview=query_preview,
                    )
                except Exception as alert_err:
                    logger.warning(f"[GooglePlacesDiscovery] Could not dispatch Prod HITL budget alert: {alert_err}")
        else:
            logger.warning(
                f"[GooglePlacesDiscovery] [{env.upper()} CAP REACHED] {cap_scope} free-tier limit reached "
                f"(Daily: {daily_used}/{daily_cap}, Monthly: {monthly_used}/{monthly_cap}). "
                f"Cannot fetch more leads from Google Places without paid tier — halting cleanly at $0.00."
            )

    def _get_monthly_calls_used(self) -> int:
        key = self._month_counter_key()
        if self.sql_adapter and hasattr(self.sql_adapter, "get_system_setting"):
            try:
                raw = self.sql_adapter.get_system_setting(key)
                if raw is not None:
                    return int(raw)
            except Exception:
                pass
        return int(self._monthly_calls_cache.get(key, 0))

    def _increment_monthly_calls(self, delta: int = 1) -> int:
        key = self._month_counter_key()
        new_val = self._get_monthly_calls_used() + delta
        self._monthly_calls_cache[key] = new_val
        if self.sql_adapter and hasattr(self.sql_adapter, "set_system_setting"):
            try:
                self.sql_adapter.set_system_setting(key, str(new_val), updated_by="places_budget_guard")
            except Exception:
                pass
        return new_val

    def _execute_text_search(
        self,
        text_query: str,
        country_code: str,
        page_size: int = 20,
        page_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "textQuery": text_query,
            "pageSize": min(max(page_size, 1), 20),
            "languageCode": "es",
            "regionCode": (country_code or "CO").upper(),
        }
        if page_token:
            payload["pageToken"] = page_token

        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": self.FIELD_MASK,
        }
        req = urllib.request.Request(self.ENDPOINT, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as err:
            safe_err = str(err).replace(self.api_key, "[REDACTED]") if self.api_key else str(err)
            logger.warning(f"[GooglePlacesDiscovery] Text Search failed ({type(err).__name__}): {safe_err}")
            return {}

    def fetch_candidates(
        self,
        country: str = "CO",
        city: str = "Nacional",
        include_keywords: Optional[List[str]] = None,
        offer_description: Optional[str] = None,
        limit: int = 20,
        max_calls: Optional[int] = None,
        daily_budget: Optional[int] = None,
        monthly_budget: Optional[int] = None,
        exclude_tax_ids: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Discovers active commercial businesses in ANY country via Google Places Text Search,
        strictly bounded by per-order, daily, and monthly free-tier caps unless a human
        explicitly authorizes paid overage (`places_allow_paid_overage=True`).
        """
        if not self.api_key:
            logger.debug("[GooglePlacesDiscovery] GOOGLE_PLACES_API_KEY not configured; skipping Layer 3.")
            return []

        from src.application.services.runtime_settings_service import RuntimeSettingsService
        rt = RuntimeSettingsService.get_instance(sql_adapter=self.sql_adapter)
        if not bool(rt.get("enable_places_fallback", False)):
            logger.debug("[GooglePlacesDiscovery] enable_places_fallback=False; skipping Layer 3 ($0.00 cost).")
            return []

        order_call_cap = int(max_calls if max_calls is not None else rt.get("places_max_calls_per_order", 3))
        day_cap = int(daily_budget if daily_budget is not None else rt.get("places_daily_call_budget", 30))
        month_cap = int(monthly_budget if monthly_budget is not None else rt.get("places_monthly_call_budget", 900))
        allow_paid_overage = bool(rt.get("places_allow_paid_overage", False))
        used_today = self._get_daily_calls_used()
        used_this_month = self._get_monthly_calls_used()

        c_code = (country or "CO").strip().upper()
        country_name = COUNTRY_NAMES.get(c_code, c_code)
        loc_phrase = country_name if (city or "").strip().lower() in ("", "nacional", "all") else f"{city}, {country_name}"

        kw_terms = [k.strip() for k in (include_keywords or []) if k and len(k.strip()) >= 3]
        if kw_terms:
            core_query = " ".join(kw_terms[:4])
        elif offer_description:
            core_query = offer_description.strip()[:80]
        else:
            return []

        text_query = f"proveedores {core_query} en {loc_phrase}"

        if not allow_paid_overage:
            if used_today >= day_cap:
                self._handle_cap_reached("DAILY", used_today, day_cap, used_this_month, month_cap, c_code, text_query)
                return []
            if used_this_month >= month_cap:
                self._handle_cap_reached("MONTHLY", used_today, day_cap, used_this_month, month_cap, c_code, text_query)
                return []

        excluded = set(exclude_tax_ids or set())

        candidates: List[Dict[str, Any]] = []
        seen_keys: Set[str] = set()
        next_token: Optional[str] = None
        calls_made = 0

        while (
            len(candidates) < limit
            and calls_made < order_call_cap
            and (allow_paid_overage or ((used_today + calls_made) < day_cap and (used_this_month + calls_made) < month_cap))
        ):
            data = self._execute_text_search(
                text_query=text_query,
                country_code=c_code,
                page_size=min(20, max(limit - len(candidates), 10)),
                page_token=next_token,
            )
            calls_made += 1
            self._increment_daily_calls(1)
            self._increment_monthly_calls(1)

            places = data.get("places") or []
            if not places:
                break

            for p in places:
                if len(candidates) >= limit:
                    break
                if str(p.get("businessStatus") or "OPERATIONAL").upper() != "OPERATIONAL":
                    continue

                display_name_obj = p.get("displayName") or {}
                company_name = str(
                    display_name_obj.get("text") if isinstance(display_name_obj, dict) else display_name_obj
                ).strip()
                if not company_name or len(company_name) < 2:
                    continue

                website = str(p.get("websiteUri") or "").strip()
                phone = str(p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber") or "").strip()
                address = str(p.get("formattedAddress") or loc_phrase).strip()
                primary_type_obj = p.get("primaryTypeDisplayName") or {}
                primary_type = str(
                    primary_type_obj.get("text") if isinstance(primary_type_obj, dict) else primary_type_obj
                ).strip()

                # Cross-match against Layer 1 Lakehouse (`companies`) for verified statutory NIT/RNC/RUC
                matched_tax_id = ""
                matched_ciiu = ""
                matched_city = city if (city or "").strip().lower() not in ("", "nacional", "all") else country_name
                if self.sql_adapter and hasattr(self.sql_adapter, "match_lakehouse_company_by_name"):
                    try:
                        l1_match = self.sql_adapter.match_lakehouse_company_by_name(c_code, company_name)
                        if l1_match:
                            matched_tax_id = str(l1_match.get("tax_id") or "")
                            matched_ciiu = str(l1_match.get("primary_ciiu") or "")
                            if l1_match.get("municipality") and l1_match["municipality"].lower() != "nacional":
                                matched_city = l1_match["municipality"]
                    except Exception:
                        pass

                place_id = str(p.get("id") or "")
                fallback_id = f"GP-{hashlib.md5(f'{c_code}:{place_id or company_name}'.encode('utf-8'), usedforsecurity=False).hexdigest()[:10].upper()}"
                tax_id = matched_tax_id or fallback_id
                if tax_id in excluded or tax_id in seen_keys:
                    continue
                seen_keys.add(tax_id)

                candidates.append(
                    {
                        "company_id": f"{c_code}_{tax_id}",
                        "nit": tax_id,
                        "rnc": tax_id if c_code == "DO" else None,
                        "ruc": tax_id if c_code == "EC" else None,
                        "tax_id": tax_id,
                        "company_name": company_name,
                        "city": matched_city,
                        "address": address,
                        "website": website,
                        "website_url": website,
                        "phone": phone,
                        "ciiu_code": matched_ciiu,
                        "sector": primary_type or core_query.title(),
                        "declared_activity": primary_type or core_query,
                        "business_summary": f"{company_name} — {primary_type}" if primary_type else "",
                        "country": c_code,
                        "currency": COUNTRY_CURRENCIES.get(c_code, "USD"),
                        "data_source": (
                            f"GOOGLE_PLACES_VERIFIED_L1_{c_code}"
                            if matched_tax_id
                            else f"GOOGLE_PLACES_COMMERCIAL_{c_code}"
                        ),
                    }
                )

            next_token = data.get("nextPageToken")
            if not next_token:
                break

        logger.info(
            f"[GooglePlacesDiscovery] Query='{text_query}' made {calls_made} API call(s) "
            f"(month usage: {used_this_month + calls_made}/{month_cap}) -> {len(candidates)} commercial candidates."
        )
        return candidates

    def lookup_single_company(
        self,
        legal_name: str,
        trade_name: str = "",
        city: str = "",
        country: str = "CO",
        respect_p0_cap: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """
        Phase C2 Selective P0 Company Lookup:
        Performs 1 strictly budgeted Google Places Text Search for a single high-demand P0
        corporate shell that missed free Stages 1 & 2. Enforces:
          1. Runtime toggle `enricher_enable_p0_places=True` (default False = $0.00).
          2. Dedicated P0 daily budget (`enricher_p0_places_daily_cap`, default 15/day).
          3. Global daily & monthly free-tier caps (`places_daily_call_budget`, `places_monthly_call_budget`),
             firing a deduplicated Production Slack HITL cost-approval card if exhausted.
          4. Strict normalized name-token overlap + OPERATIONAL status to prevent wrong-company matches.
        """
        if not self.api_key:
            return None

        import re as _re
        import unicodedata as _ud
        from src.application.services.runtime_settings_service import RuntimeSettingsService

        rt = RuntimeSettingsService.get_instance(sql_adapter=self.sql_adapter)
        if respect_p0_cap and not bool(rt.get("enricher_enable_p0_places", False)):
            return None

        p0_day_cap = int(rt.get("enricher_p0_places_daily_cap", 15))
        if respect_p0_cap and p0_day_cap <= 0:
            return None

        p0_counter_key = f"places_p0_calls_{datetime.now(timezone.utc).strftime('%Y_%m_%d')}"
        p0_used = 0
        if self.sql_adapter and hasattr(self.sql_adapter, "get_system_setting"):
            try:
                raw_p0 = self.sql_adapter.get_system_setting(p0_counter_key)
                if raw_p0 is not None:
                    p0_used = int(raw_p0)
            except Exception:
                pass
        else:
            p0_used = self._daily_calls_cache.get(p0_counter_key, 0)

        if respect_p0_cap and p0_used >= p0_day_cap:
            return None

        day_cap = int(rt.get("places_daily_call_budget", 30))
        month_cap = int(rt.get("places_monthly_call_budget", 900))
        allow_paid_overage = bool(rt.get("places_allow_paid_overage", False))
        used_today = self._get_daily_calls_used()
        used_this_month = self._get_monthly_calls_used()

        c_code = (country or "CO").strip().upper()
        country_name = COUNTRY_NAMES.get(c_code, c_code)
        loc_phrase = (
            country_name
            if (city or "").strip().lower() in ("", "nacional", "all")
            else f"{city}, {country_name}"
        )
        query_name = (trade_name or legal_name or "").strip()
        if len(query_name) < 3:
            return None
        text_query = f"{query_name} {loc_phrase}"

        if not allow_paid_overage:
            if used_today >= day_cap:
                self._handle_cap_reached("DAILY", used_today, day_cap, used_this_month, month_cap, c_code, text_query)
                return None
            if used_this_month >= month_cap:
                self._handle_cap_reached("MONTHLY", used_today, day_cap, used_this_month, month_cap, c_code, text_query)
                return None

        data = self._execute_text_search(text_query=text_query, country_code=c_code, page_size=5)
        self._increment_daily_calls(1)
        self._increment_monthly_calls(1)
        self._daily_calls_cache[p0_counter_key] = p0_used + 1
        if self.sql_adapter and hasattr(self.sql_adapter, "set_system_setting"):
            try:
                self.sql_adapter.set_system_setting(
                    p0_counter_key, str(p0_used + 1), updated_by="enricher_p0_places"
                )
            except Exception:
                pass

        def _norm_tokens(txt: str) -> Set[str]:
            clean = "".join(ch for ch in _ud.normalize("NFKD", txt or "") if not _ud.combining(ch)).lower()
            clean = _re.sub(r"[^a-z0-9\s]", " ", clean)
            stop = {
                "sas", "srl", "sa", "ltda", "eirl", "cia", "de", "del", "la", "las", "los",
                "el", "y", "en", "para", "por", "con", "grupo", "inversiones", "servicios",
                "comercial", "comercializadora", "empresa", "soluciones",
            }
            return {t for t in clean.split() if len(t) >= 3 and t not in stop}

        target_tokens = _norm_tokens(f"{legal_name} {trade_name}")
        if not target_tokens:
            return None

        for p in data.get("places") or []:
            if str(p.get("businessStatus") or "OPERATIONAL").upper() != "OPERATIONAL":
                continue
            disp_obj = p.get("displayName") or {}
            disp_name = str(disp_obj.get("text") if isinstance(disp_obj, dict) else disp_obj).strip()
            cand_tokens = _norm_tokens(disp_name)
            overlap = target_tokens & cand_tokens
            min_required = 1 if len(target_tokens) == 1 else 2
            if len(overlap) < min_required:
                continue

            website = str(p.get("websiteUri") or "").strip()
            phone = str(p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber") or "").strip()
            address = str(p.get("formattedAddress") or "").strip()
            primary_type_obj = p.get("primaryTypeDisplayName") or {}
            primary_type = str(
                primary_type_obj.get("text") if isinstance(primary_type_obj, dict) else primary_type_obj
            ).strip()
            return {
                "matched_name": disp_name,
                "website_url": website,
                "phone": phone,
                "address": address,
                "primary_type": primary_type,
                "matched_tokens": sorted(overlap),
            }

        return None
