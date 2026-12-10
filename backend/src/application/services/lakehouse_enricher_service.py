"""
Phase C — Demand-Driven Lakehouse Enricher Service ($0.00 External API Cost Core).

Continuously converts active Layer 1 statutory "shell" companies in PostgreSQL `companies`
(e.g. 242k DO DGII, CO RUES/SECOP, EC SRI) into verified, contactable B2B leads
(`ONLINE_ACTIVE_HTTP200`) and confirmed no-website prospects (`NO_WEBSITE_CONFIRMED`)
without paying any third-party search or Places fees.

Pipeline per company:
  Stage 1 — Internal Cross-Registry Tax-ID Join (`leads` -> `companies` + `contact_channels`)
  Stage 2 — Country-Aware DNS Probe + Strict `WebsiteAuditor` HTML Contact Extraction
  Stage 4 — Non-Destructive 3NF Persistence with 90-Day Cooldown & Habeas Data Guard
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

import dns.resolver

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.verifiers.website_auditor import WebsiteAuditor
from src.application.services.runtime_settings_service import RuntimeSettingsService

logger = logging.getLogger(__name__)

# Country-specific TLD preference order (most probable corporate TLD first)
COUNTRY_TLD_MAP: Dict[str, Tuple[str, ...]] = {
    "CO": (".com.co", ".co", ".com"),
    "DO": (".com.do", ".do", ".com"),
    "EC": (".com.ec", ".ec", ".com"),
    "MX": (".com.mx", ".mx", ".com"),
    "PE": (".com.pe", ".pe", ".com"),
    "CL": (".cl", ".com"),
}

# Corporate legal form suffixes stripped before generating domain slugs
LEGAL_SUFFIX_RE = re.compile(
    r"\b("
    r"s\.?\s*a\.?\s*s\.?|s\.?\s*r\.?\s*l\.?|s\.?\s*a\.?|ltda\.?|limitada|"
    r"e\.?\s*i\.?\s*r\.?\s*l\.?|c\.?\s*por\s*a\.?|c\.?\s*x\.?\s*a\.?|cxa|"
    r"cia\.?\s*ltda\.?|cia\.?|s\.?\s*en\s*c\.?|s\.?\s*c\.?\s*a\.?|"
    r"inc\.?|corp\.?|corporation|llc|sociedad\s+anonima|compania"
    r")\b",
    flags=re.IGNORECASE,
)

CONNECTOR_WORDS = {
    "de", "del", "la", "las", "los", "el", "y", "e", "en", "para", "por", "con", "sin", "al", "a",
}

# Single-word slugs too generic to safely probe as standalone domains
GENERIC_STANDALONE_SLUGS = {
    "grupo", "inversiones", "servicios", "comercial", "comercializadora",
    "constructora", "construcciones", "distribuidora", "distribuciones",
    "corporacion", "importadora", "exportadora", "empresa", "empresas",
    "soluciones", "tecnologia", "consultores", "consultoria", "asociados",
    "industrias", "industrial", "inmobiliaria", "ingenieria", "transporte",
    "transportes", "logistica", "proyectos", "sistemas", "alimentos",
    "farmacia", "clinica", "centro", "tienda", "bodega", "taller",
    "restaurante", "hotel", "colegio", "instituto", "fundacion",
    "cooperativa", "asociacion", "agencia", "oficina", "suplidora",
    "ferreteria", "repuestos", "multiservicios", "representaciones",
    "dominicana", "colombia", "ecuador", "caribe", "nacional", "internacional",
}

PUBLIC_EMAIL_DOMAINS = {
    "gmail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "yahoo.es",
    "icloud.com", "msn.com", "protonmail.com", "proton.me", "aol.com", "zoho.com",
}


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _extract_name_slugs(raw_name: str) -> List[str]:
    """Extracts 1-2 clean lowercase domain slug candidates from a company/trade name."""
    if not raw_name:
        return []
    cleaned = _strip_accents(raw_name).lower()
    cleaned = LEGAL_SUFFIX_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    tokens = [t for t in cleaned.split() if t and t not in CONNECTOR_WORDS]
    if not tokens:
        return []

    slugs: List[str] = []

    def _add(candidate: str) -> None:
        if not candidate or len(candidate) < 4 or len(candidate) > 32:
            return
        if candidate.isdigit():
            return
        if candidate in GENERIC_STANDALONE_SLUGS:
            return
        if candidate not in slugs:
            slugs.append(candidate)

    # 1. Joined meaningful tokens (up to 3 words, e.g. "suplidora renma" -> "suplidorarenma")
    if len(tokens) == 1:
        _add(tokens[0])
    elif len(tokens) == 2:
        _add("".join(tokens))
        # Also try distinctive second token if first is a generic prefix (e.g. "grupo acme" -> "acme")
        if tokens[0] in GENERIC_STANDALONE_SLUGS and len(tokens[1]) >= 4:
            _add(tokens[1])
    else:
        _add("".join(tokens[:2]))
        _add("".join(tokens[:3]))
        if tokens[0] in GENERIC_STANDALONE_SLUGS and len(tokens[1]) >= 4:
            _add("".join(tokens[1:3]))

    return slugs[:2]


def generate_candidate_domains(
    legal_name: str,
    trade_name: str = "",
    country: str = "CO",
    max_domains: int = 4,
) -> List[str]:
    """
    Generates high-probability country-aware candidate domains for a company.
    Prioritizes `trade_name` (commercial brand) over `legal_name` (statutory name).
    """
    c_code = (country or "CO").strip().upper()
    tlds = COUNTRY_TLD_MAP.get(c_code, (".com",))

    slugs: List[str] = []
    for raw in (trade_name, legal_name):
        for slug in _extract_name_slugs(raw):
            if slug not in slugs:
                slugs.append(slug)

    if not slugs:
        return []

    domains: List[str] = []
    # Try primary slug across country TLDs first, then secondary slug on top TLD + .com
    primary_slug = slugs[0]
    for tld in tlds:
        dom = f"{primary_slug}{tld}"
        if dom not in domains:
            domains.append(dom)
        if len(domains) >= max_domains:
            return domains

    for sec_slug in slugs[1:]:
        for tld in (tlds[0], ".com"):
            dom = f"{sec_slug}{tld}"
            if dom not in domains:
                domains.append(dom)
            if len(domains) >= max_domains:
                return domains

    return domains[:max_domains]


def resolve_domain_dns(domain: str, timeout: float = 1.5) -> Tuple[bool, str]:
    """
    Fast DNS pre-check (A record + optional MX record).
    Avoids wasting TCP/TLS handshakes on nonexistent domains.
    Returns (has_web_dns, mx_host).
    """
    host = (domain or "").strip().lower().lstrip(".")
    if not host or "." not in host:
        return False, ""

    resolver = dns.resolver.Resolver()
    resolver.timeout = timeout
    resolver.lifetime = timeout

    has_a = False
    try:
        answers = resolver.resolve(host, "A")
        has_a = bool(answers)
    except Exception:
        # Try www.<host> in case apex A record is absent
        try:
            answers = resolver.resolve(f"www.{host}", "A")
            has_a = bool(answers)
        except Exception:
            has_a = False

    if not has_a:
        return False, ""

    mx_host = resolve_mx_host(host, timeout=timeout)
    return True, mx_host


def resolve_mx_host(domain: str, timeout: float = 1.5) -> str:
    """Resolves primary MX exchange host for a domain, or empty string if none."""
    host = (domain or "").strip().lower().lstrip(".")
    if not host or "." not in host:
        return ""
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = timeout
        resolver.lifetime = timeout
        records = resolver.resolve(host, "MX")
        best = sorted(records, key=lambda rec: rec.preference)[0]
        return best.exchange.to_text().rstrip(".")
    except Exception:
        return ""


class LakehouseEnricherService:
    """
    Demand-driven, zero-API-cost Lakehouse enricher (Phase C Milestone C1).
    """

    def __init__(
        self,
        sql_adapter: Optional[SqlOrderAdapter] = None,
        dns_checker: Optional[Callable[[str], Tuple[bool, str]]] = None,
        mx_resolver: Optional[Callable[[str], str]] = None,
        auditor_factory: Optional[Callable[[], WebsiteAuditor]] = None,
        website_timeout: float = 4.0,
    ):
        self.sql_adapter = sql_adapter or SqlOrderAdapter()
        self.dns_checker = dns_checker or resolve_domain_dns
        self.mx_resolver = mx_resolver or resolve_mx_host
        self._auditor_factory = auditor_factory or (lambda: WebsiteAuditor(timeout=website_timeout))
        self._thread_local = threading.local()

    def _get_thread_auditor(self) -> WebsiteAuditor:
        auditor = getattr(self._thread_local, "auditor", None)
        if auditor is None:
            auditor = self._auditor_factory()
            self._thread_local.auditor = auditor
        return auditor

    def _verify_email_mx(self, email: str, hint_mx: str = "") -> str:
        if not email or "@" not in email:
            return ""
        dom = email.split("@", 1)[1].strip().lower()
        if not dom or "." not in dom:
            return ""
        if hint_mx and dom in hint_mx:
            return hint_mx
        return self.mx_resolver(dom) or ""

    def enrich_single_company(
        self,
        company: Dict[str, Any],
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """
        Runs Stage 1 (Cross-Registry Join) -> Stage 2 (DNS + WebsiteAuditor) -> Stage 4 (3NF Persist)
        for a single Layer 1 company record.
        """
        company_id = str(company["company_id"])
        tax_id = str(company.get("tax_id") or "")
        country = str(company.get("country") or "CO").strip().upper()
        legal_name = str(company.get("legal_name") or "").strip()
        trade_name = str(company.get("trade_name") or "").strip()
        raw_existing = str(company.get("website_url") or "").strip()
        existing_website = (
            raw_existing
            if raw_existing.startswith(("http://", "https://"))
            and not any(p in raw_existing.lower() for p in ("sin sitio web", "presencia en linkedin", "no provisto", "por verificar"))
            else ""
        )
        has_existing_contact = bool(company.get("has_contact_channel"))

        # ------------------------------------------------------------------
        # Stage 1: Internal Cross-Registry Tax-ID Join ($0.00, instant SQL)
        # ------------------------------------------------------------------
        stage1_email = ""
        stage1_mx = ""
        stage1_phone = ""
        stage1_website = existing_website
        stage1_summary = str(company.get("business_summary") or "").strip()
        stage1_ciiu = str(company.get("primary_ciiu") or "").strip()

        cross = self.sql_adapter.cross_match_company_with_leads_inventory(country, tax_id)
        if cross:
            c_web = (cross.get("website_url") or "").strip()
            if (
                c_web.startswith(("http://", "https://"))
                and not any(p in c_web.lower() for p in ("sin sitio web", "presencia en linkedin", "no provisto", "por verificar"))
            ):
                stage1_website = stage1_website or c_web
            stage1_email = (cross.get("email") or "").strip()
            stage1_mx = (cross.get("mx_host") or "").strip()
            stage1_phone = (cross.get("phone") or "").strip()
            if not stage1_summary and cross.get("business_summary"):
                stage1_summary = str(cross["business_summary"]).strip()
            if not stage1_ciiu and cross.get("primary_ciiu"):
                stage1_ciiu = str(cross["primary_ciiu"]).strip()

            # Complete Stage 1 hit: verified website + at least one direct contact channel
            if stage1_website and (stage1_email or stage1_phone):
                if stage1_email and not stage1_mx:
                    stage1_mx = self._verify_email_mx(stage1_email)
                if not dry_run:
                    self.sql_adapter.record_company_enrichment_result(
                        company_id=company_id,
                        website_url=stage1_website,
                        website_status="ONLINE_ACTIVE_HTTP200",
                        enrichment_status="enriched",
                        enrichment_source="cross_registry",
                        business_summary=stage1_summary or None,
                        primary_ciiu=stage1_ciiu or None,
                        email=stage1_email or None,
                        mx_host=stage1_mx or None,
                        phone=stage1_phone or None,
                    )
                return {
                    "company_id": company_id,
                    "country": country,
                    "outcome": "enriched_cross_registry",
                    "website_url": stage1_website,
                    "email": stage1_email,
                    "phone": stage1_phone,
                }

        # ------------------------------------------------------------------
        # Stage 2: Country-Aware DNS Pre-Check + WebsiteAuditor ($0.00)
        # ------------------------------------------------------------------
        auditor = self._get_thread_auditor()
        audit_name = f"{trade_name} {legal_name}".strip() if trade_name else legal_name

        # Build ordered probe list: existing/Stage-1 URL first (if any), then generated candidate domains
        probe_urls: List[Tuple[str, str]] = []
        if stage1_website and stage1_website.startswith("http"):
            host = re.sub(r"^https?://", "", stage1_website).split("/")[0].replace("www.", "").strip().lower()
            if host:
                probe_urls.append((stage1_website, host))

        for cand_domain in generate_candidate_domains(legal_name, trade_name=trade_name, country=country, max_domains=4):
            if not any(h == cand_domain for _, h in probe_urls):
                probe_urls.append((f"https://{cand_domain}", cand_domain))

        discovered_url = ""
        discovered_contacts: Dict[str, Any] = {}
        discovered_mx_hint = ""

        for candidate_url, candidate_host in probe_urls:
            dns_ok, mx_hint = self.dns_checker(candidate_host)
            if not dns_ok:
                continue

            try:
                is_ok, final_url, _note, contacts = auditor.audit_and_extract(
                    candidate_url,
                    audit_name,
                    trust_verified_url=False,
                    country_hint=country,
                )
            except TypeError:
                is_ok, final_url, _note, contacts = auditor.audit_and_extract(
                    candidate_url,
                    audit_name,
                    trust_verified_url=False,
                )
            if is_ok and final_url and final_url.startswith("http"):
                discovered_url = final_url
                discovered_contacts = contacts or {}
                discovered_mx_hint = mx_hint
                break

        # ------------------------------------------------------------------
        # Stage 4: Non-Destructive 3NF Persistence & Cooldown Classification
        # ------------------------------------------------------------------
        if discovered_url:
            primary_email = (discovered_contacts.get("primary_email") or stage1_email or "").strip()
            additional_emails = [
                e for e in (discovered_contacts.get("additional_emails") or [])
                if e and e != primary_email
            ]
            whatsapp = (discovered_contacts.get("whatsapp") or "").strip()
            primary_phone = (discovered_contacts.get("primary_phone") or stage1_phone or "").strip()
            additional_phones = [
                p for p in (discovered_contacts.get("additional_phones") or [])
                if p and p not in (primary_phone, whatsapp)
            ]

            mx_host = stage1_mx
            if primary_email:
                mx_host = self._verify_email_mx(primary_email, hint_mx=discovered_mx_hint) or mx_host

            evidence = discovered_contacts.get("business_evidence") or {}
            web_summary = (evidence.get("business_summary") or "").strip()
            final_summary = web_summary or stage1_summary

            if not dry_run:
                self.sql_adapter.record_company_enrichment_result(
                    company_id=company_id,
                    website_url=discovered_url,
                    website_status="ONLINE_ACTIVE_HTTP200",
                    enrichment_status="enriched",
                    enrichment_source="dns_probe",
                    business_summary=final_summary or None,
                    primary_ciiu=stage1_ciiu or None,
                    email=primary_email or None,
                    mx_host=mx_host or None,
                    phone=primary_phone or None,
                    whatsapp=whatsapp or None,
                    additional_emails=additional_emails or None,
                    additional_phones=additional_phones or None,
                )
            return {
                "company_id": company_id,
                "country": country,
                "outcome": "enriched_dns_probe",
                "website_url": discovered_url,
                "email": primary_email,
                "phone": whatsapp or primary_phone,
            }

        # No live aligned website discovered
        has_any_contact = bool(has_existing_contact or stage1_email or stage1_phone)
        if has_any_contact:
            if stage1_email and not stage1_mx:
                stage1_mx = self._verify_email_mx(stage1_email)
            if not dry_run:
                self.sql_adapter.record_company_enrichment_result(
                    company_id=company_id,
                    website_url=None,
                    website_status="NO_WEBSITE_CONFIRMED",
                    enrichment_status="no_website_confirmed",
                    enrichment_source="dns_probe",
                    business_summary=stage1_summary or None,
                    primary_ciiu=stage1_ciiu or None,
                    email=stage1_email or None,
                    mx_host=stage1_mx or None,
                    phone=stage1_phone or None,
                )
            return {
                "company_id": company_id,
                "country": country,
                "outcome": "no_website_confirmed",
                "website_url": "",
                "email": stage1_email,
                "phone": stage1_phone,
            }

        # Neither website nor contact found -> sleep for 90-day cooldown
        if not dry_run:
            self.sql_adapter.record_company_enrichment_result(
                company_id=company_id,
                website_url=None,
                website_status="NO_INDEXED_PRESENCE",
                enrichment_status="exhausted_90d",
                enrichment_source="dns_probe",
                business_summary=stage1_summary or None,
                primary_ciiu=stage1_ciiu or None,
            )
        return {
            "company_id": company_id,
            "country": country,
            "outcome": "exhausted_90d",
            "website_url": "",
            "email": "",
            "phone": "",
        }

    def run_batch(
        self,
        country: Optional[str] = None,
        limit: Optional[int] = None,
        cooldown_days: Optional[int] = None,
        max_workers: Optional[int] = None,
        dry_run: bool = False,
        respect_runtime_toggle: bool = True,
    ) -> Dict[str, Any]:
        """
        Runs a full demand-driven enrichment batch for a single country (or all countries if country=None).
        """
        t0 = time.time()
        settings_svc = RuntimeSettingsService(self.sql_adapter)

        if respect_runtime_toggle and not bool(settings_svc.get("enricher_enabled", True)):
            logger.info("[LakehouseEnricher] Disabled via runtime setting `enricher_enabled=false`. Skipping.")
            return {
                "status": "disabled",
                "country": country or "ALL",
                "processed": 0,
                "enriched_cross_registry": 0,
                "enriched_dns_probe": 0,
                "no_website_confirmed": 0,
                "exhausted_90d": 0,
                "errors": 0,
                "elapsed_seconds": round(time.time() - t0, 2),
            }

        eff_limit = int(limit if limit is not None else settings_svc.get("enricher_max_companies_per_run", 250))
        eff_cooldown = int(cooldown_days if cooldown_days is not None else settings_svc.get("enricher_cooldown_days", 90))
        eff_workers = max(1, int(max_workers if max_workers is not None else settings_svc.get("enricher_dns_workers", 16)))

        c_filter = None if (not country or country.strip().upper() == "ALL") else country.strip().upper()
        queue = self.sql_adapter.get_companies_for_enrichment(
            country=c_filter,
            limit=eff_limit,
            cooldown_days=eff_cooldown,
        )

        counts = {
            "enriched_cross_registry": 0,
            "enriched_dns_probe": 0,
            "no_website_confirmed": 0,
            "exhausted_90d": 0,
            "errors": 0,
        }
        p0_count = sum(1 for c in queue if int(c.get("enrichment_priority") or 10) >= 100)
        sample_enriched: List[Dict[str, str]] = []

        if not queue:
            return {
                "status": "ok",
                "country": c_filter or "ALL",
                "processed": 0,
                "p0_demand_count": 0,
                **counts,
                "sample_enriched": [],
                "elapsed_seconds": round(time.time() - t0, 2),
            }

        def _worker(comp: Dict[str, Any]) -> Dict[str, Any]:
            return self.enrich_single_company(comp, dry_run=dry_run)

        if eff_workers == 1:
            for comp in queue:
                try:
                    res = _worker(comp)
                    outcome = res["outcome"]
                    counts[outcome] = counts.get(outcome, 0) + 1
                    if outcome.startswith("enriched_") and len(sample_enriched) < 10:
                        sample_enriched.append(
                            {
                                "company_id": res["company_id"],
                                "legal_name": str(comp.get("legal_name") or ""),
                                "website_url": res.get("website_url") or "",
                                "email": res.get("email") or "",
                                "phone": res.get("phone") or "",
                                "outcome": outcome,
                            }
                        )
                except Exception as exc:
                    logger.warning(f"[LakehouseEnricher] Error enriching {comp.get('company_id')}: {exc}")
                    counts["errors"] += 1
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=eff_workers) as executor:
                future_to_comp = {executor.submit(_worker, comp): comp for comp in queue}
                for fut in concurrent.futures.as_completed(future_to_comp):
                    comp = future_to_comp[fut]
                    try:
                        res = fut.result()
                        outcome = res["outcome"]
                        counts[outcome] = counts.get(outcome, 0) + 1
                        if outcome.startswith("enriched_") and len(sample_enriched) < 10:
                            sample_enriched.append(
                                {
                                    "company_id": res["company_id"],
                                    "legal_name": str(comp.get("legal_name") or ""),
                                    "website_url": res.get("website_url") or "",
                                    "email": res.get("email") or "",
                                    "phone": res.get("phone") or "",
                                    "outcome": outcome,
                                }
                            )
                    except Exception as exc:
                        logger.warning(f"[LakehouseEnricher] Error enriching {comp.get('company_id')}: {exc}")
                        counts["errors"] += 1

        elapsed = round(time.time() - t0, 2)
        return {
            "status": "ok",
            "country": c_filter or "ALL",
            "processed": len(queue),
            "p0_demand_count": p0_count,
            "dry_run": dry_run,
            **counts,
            "sample_enriched": sample_enriched,
            "elapsed_seconds": elapsed,
        }
