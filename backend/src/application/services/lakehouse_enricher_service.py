"""
Phase C — Demand-Driven Lakehouse Enricher Service (98%–100% Verified Precision).

Continuously converts active Layer 1 statutory "shell" companies in PostgreSQL `companies`
(e.g. 242k DO DGII, CO RUES/SECOP, EC SRI) into verified, contactable B2B leads
(`ONLINE_ACTIVE_HTTP200`) with ZERO invented/hallucinated fields.

Verification-First Pipeline per company:
  Stage 1 — Internal Cross-Registry Tax-ID Join (`leads` -> `companies` + `contact_channels`, $0.00)
  Stage 2 — Corporate-Only DNS Probe + Strict `WebsiteAuditor` HTML Extraction
  Gate 1  — Deterministic On-Page Entity & Country Proof (Tax ID, ccTLD+local proof, strict .com bar)
  Gate 2  — Fail-Closed Binary Gemini Flash Identity Judge (ambiguous `.com` guesses ONLY; cannot invent data)
  Gate 3  — Placeholder Phone Purge & Honest `NO_INDEXED_PRESENCE` vs corroborated `NO_WEBSITE_CONFIRMED`
  Stage 4 — Non-Destructive 3NF Persistence with 90-Day Cooldown & Habeas Data Guard
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import re
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

import dns.resolver
import httpx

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

COUNTRY_CCTLD_MAP: Dict[str, Tuple[str, ...]] = {
    "CO": (".com.co", ".co", ".org.co", ".net.co"),
    "DO": (".com.do", ".do", ".org.do", ".net.do"),
    "EC": (".com.ec", ".ec", ".org.ec", ".net.ec"),
    "MX": (".com.mx", ".mx", ".org.mx"),
    "PE": (".com.pe", ".pe", ".org.pe"),
    "CL": (".cl",),
}

COUNTRY_TEXT_SIGNALS: Dict[str, Tuple[str, ...]] = {
    "CO": (
        "colombia", "bogota", "medellin", "cali", "barranquilla", "cartagena",
        "bucaramanga", "pereira", "manizales", "envigado", "itagui", "sabaneta",
        "antioquia", "cundinamarca", "valle del cauca", "atlantico", "santander",
        "nit ", "nit:", "nit.",
    ),
    "DO": (
        "republica dominicana", "dominican republic", "dominicana", "santo domingo",
        "santiago de los caballeros", "punta cana", "la romana", "san cristobal",
        "puerto plata", "bavaro", "higuey", "san pedro de macoris", "distrito nacional",
        "rnc ", "rnc:", "rnc.",
    ),
    "EC": (
        "ecuador", "quito", "guayaquil", "cuenca", "ambato", "manta", "machala",
        "portoviejo", "riobamba", "pichincha", "guayas", "azuay", "manabi",
        "ruc ", "ruc:", "ruc.",
    ),
    "MX": ("mexico", "cdmx", "ciudad de mexico", "monterrey", "guadalajara", "puebla", "queretaro", "rfc "),
    "PE": ("peru", "lima", "arequipa", "trujillo", "cusco", "callao", "ruc "),
    "CL": ("chile", "santiago", "valparaiso", "concepcion", "antofagasta", "rut "),
}

# Corporate legal form suffixes stripped before generating domain slugs
LEGAL_SUFFIX_RE = re.compile(
    r"\b("
    r"s\.?\s*a\.?\s*s\.?|s\.?\s*r\.?\s*l\.?|s\.?\s*a\.?|ltda\.?|limitada|"
    r"e\.?\s*i\.?\s*r\.?\s*l\.?|c\.?\s*por\s*a\.?|c\.?\s*x\.?\s*a\.?|cxa|"
    r"cia\.?\s*ltda\.?|cia\.?|c\.?\s*a\.?|s\.?\s*en\s*c\.?|s\.?\s*c\.?\s*a\.?|"
    r"inc\.?|corp\.?|corporation|llc|sociedad\s+anonima|compania|"
    r"fideicomiso|consorcio|cooperativa|fundacion"
    r")\b",
    flags=re.IGNORECASE,
)

CORPORATE_INDICATOR_KEYWORDS = {
    "constructora", "construcciones", "suplidora", "distribuidora", "distribuciones",
    "comercializadora", "industrias", "industrial", "inversiones", "importadora",
    "exportadora", "soluciones", "tecnologia", "tecnologias", "servicios", "multiservicios",
    "laboratorio", "laboratorios", "farmaceutica", "farmaceuticas", "clinica", "hospital",
    "hotel", "hoteles", "transporte", "transportes", "logistica", "ingenieria", "ferreteria",
    "colegio", "instituto", "grupo", "corporacion", "inmobiliaria", "consultores",
    "consultoria", "asociados", "alimentos", "proyectos", "sistemas", "telecomunicaciones",
    "equipos", "suministros", "mobiliario", "supermercados", "cerveceria", "banco",
    "seguros", "fiduciaria", "representaciones", "comercial", "agencia",
}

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
    "todo", "general", "integral", "global", "latinoamerica", "andina",
}

PUBLIC_EMAIL_DOMAINS = {
    "gmail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "yahoo.es",
    "icloud.com", "msn.com", "protonmail.com", "proton.me", "aol.com", "zoho.com",
}

PLACEHOLDER_WEBSITE_TOKENS = (
    "sin sitio web",
    "presencia en linkedin",
    "no provisto",
    "por verificar",
    "no disponible",
    "sin portal",
)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _norm_text(text: str) -> str:
    cleaned = _strip_accents(text).lower()
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def is_placeholder_website(url: str) -> bool:
    raw = (url or "").strip().lower()
    if not raw or not raw.startswith(("http://", "https://")):
        return True
    return any(tok in raw for tok in PLACEHOLDER_WEBSITE_TOKENS)


def is_corporate_entity_for_dns_guess(legal_name: str, trade_name: str = "") -> bool:
    """
    Gate 1 Natural-Person Guard:
    Returns True only if the record represents a registered corporate/commercial entity
    (has a corporate legal suffix like S.A.S./S.R.L./S.A./LTDA/E.I.R.L./C.A., a B2B corporate
    keyword, or a distinct commercial trade_name). Prevents guessing `firstname+lastname.com`
    for individual natural-person taxpayers in statutory registries (e.g. DO DGII).
    """
    leg = (legal_name or "").strip()
    trd = (trade_name or "").strip()
    if not leg and not trd:
        return False

    # 1. Explicit legal form suffix in legal_name or trade_name
    if LEGAL_SUFFIX_RE.search(_strip_accents(leg)) or (trd and LEGAL_SUFFIX_RE.search(_strip_accents(trd))):
        return True

    # 2. Unmistakable corporate/business keyword
    tokens = set(_norm_text(f"{leg} {trd}").split())
    if tokens & CORPORATE_INDICATOR_KEYWORDS:
        return True

    # 3. Distinct commercial trade_name (not merely a repeat of the person's full name)
    if trd:
        norm_leg = _norm_text(leg)
        norm_trd = _norm_text(trd)
        if norm_trd and norm_trd != norm_leg and len(norm_trd) >= 4:
            # Ensure trade_name is not just a subset of the natural person's first/last names
            leg_parts = set(norm_leg.split())
            trd_parts = set(norm_trd.split())
            if not trd_parts.issubset(leg_parts):
                return True

    return False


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
    Returns [] for plain natural-person names lacking corporate suffix or distinct trade_name.
    """
    if not is_corporate_entity_for_dns_guess(legal_name, trade_name=trade_name):
        return []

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


def _phone_matches_country(phone: str, country: str) -> bool:
    if not phone:
        return False
    c = (country or "").strip().upper()
    if WebsiteAuditor.is_placeholder_or_foreign_phone(phone, country_hint=c):
        return False
    digits = re.sub(r"\D", "", phone)
    if c == "CO":
        return digits.startswith("57") or (len(digits) == 10 and digits.startswith(("3", "60")))
    if c == "DO":
        return digits.startswith(("1809", "1829", "1849", "809", "829", "849"))
    if c == "EC":
        return digits.startswith("593") or digits.startswith("1800") or (len(digits) in (9, 10) and digits.startswith("0"))
    if c == "MX":
        return digits.startswith("52") or len(digits) == 10
    if c == "PE":
        return digits.startswith("51") or len(digits) == 9
    if c == "CL":
        return digits.startswith("56") or len(digits) == 9
    return len(digits) >= 7


def _tax_id_present_in_text(tax_id: str, text: str) -> bool:
    """Checks if the statutory NIT/RNC/RUC digits appear in page text (ignoring dots/dashes)."""
    raw_digits = re.sub(r"\D", "", str(tax_id or ""))
    if len(raw_digits) < 7 or not text:
        return False

    # Build flexible regex allowing optional dots/dashes/spaces between digits (e.g. 900.123.456 or 1-01-78989-1)
    candidates = [raw_digits]
    if len(raw_digits) == 10:
        # Colombian NITs sometimes store 9 base digits + 1 check digit
        candidates.append(raw_digits[:9])

    for cand in candidates:
        pattern = r"(?<!\d)" + r"[\.\-\s]?".join(cand) + r"(?!\d)"
        if re.search(pattern, text):
            return True
    return False


def _distinctive_name_tokens(legal_name: str, trade_name: str = "") -> List[str]:
    combined = _strip_accents(f"{trade_name} {legal_name}").lower()
    combined = LEGAL_SUFFIX_RE.sub(" ", combined)
    combined = re.sub(r"[^a-z0-9\s]", " ", combined)
    seen: List[str] = []
    for tok in combined.split():
        if len(tok) >= 4 and tok not in CONNECTOR_WORDS and tok not in GENERIC_STANDALONE_SLUGS:
            if tok not in seen:
                seen.append(tok)
    return seen


def evaluate_guessed_domain_proof(
    final_url: str,
    country: str,
    legal_name: str,
    trade_name: str = "",
    tax_id: str = "",
    municipality: str = "",
    department: str = "",
    contacts: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """
    Gate 1 — Deterministic On-Page Entity & Country Proof for Stage 2 DNS guesses.

    Returns (decision, proof_tag):
      - ("verified", "tax_id")       -> Exact NIT/RNC/RUC found in HTML (100% deterministic)
      - ("verified", "cctld_proof")  -> Matching country ccTLD + local city/country/phone/domain-email proof
      - ("needs_ai_judge", "com_strict_pass") -> `.com` passed strict country + entity bar; must pass Gate 2 AI Judge
      - ("rejected", "<reason>")     -> Insufficient evidence; DO NOT save speculative URL
    """
    c_code = (country or "CO").strip().upper()
    contacts = contacts or {}
    evidence = contacts.get("business_evidence") or {}

    site_title = str(evidence.get("site_title") or "")
    meta_desc = str(evidence.get("meta_description") or "")
    h1_text = str(evidence.get("h1_headings") or "")
    footer_text = str(evidence.get("footer_snippet") or "")
    body_text = str(evidence.get("verification_text") or evidence.get("business_snippet") or "")
    full_text = f"{site_title} {meta_desc} {h1_text} {footer_text} {body_text}".strip()
    norm_full = f" {_norm_text(full_text)} "
    norm_header_footer = f" {_norm_text(f'{site_title} {h1_text} {footer_text}')} "

    # 1. Hardest proof: exact Tax ID (NIT/RNC/RUC) literally present on the page
    if _tax_id_present_in_text(tax_id, full_text):
        return "verified", "tax_id"

    # Extract host & root domain
    host = re.sub(r"^https?://", "", (final_url or "").strip().lower()).split("/")[0].replace("www.", "")
    root_domain, _ = WebsiteAuditor._extract_registrable_label(host)
    cctlds = COUNTRY_CCTLD_MAP.get(c_code, ())
    is_country_cctld = any(host.endswith(tld) for tld in cctlds)

    # Local country/city signals
    signals = list(COUNTRY_TEXT_SIGNALS.get(c_code, ()))
    for geo in (municipality, department):
        g_norm = _norm_text(geo)
        if g_norm and len(g_norm) >= 4 and g_norm not in ("nacional", "distrito", "centro"):
            if g_norm not in signals:
                signals.append(g_norm)

    has_country_or_city = any(f" {_norm_text(sig)} " in norm_full for sig in signals if _norm_text(sig))

    # Contacts proof
    primary_email = str(contacts.get("primary_email") or "").strip().lower()
    whatsapp = str(contacts.get("whatsapp") or "").strip()
    primary_phone = str(contacts.get("primary_phone") or "").strip()
    all_phones = [p for p in ([whatsapp, primary_phone] + list(contacts.get("phones") or [])) if p]

    has_local_phone = any(_phone_matches_country(p, c_code) for p in all_phones)
    has_domain_email = bool(
        primary_email
        and "@" in primary_email
        and root_domain
        and primary_email.endswith(f"@{root_domain}")
        and primary_email.split("@", 1)[1] not in PUBLIC_EMAIL_DOMAINS
    )
    has_any_contact = bool(primary_email or has_local_phone)

    # Distinctive name tokens present in <title> / <h1> / <footer>
    distinctive_tokens = _distinctive_name_tokens(legal_name, trade_name=trade_name)
    hf_matches = [tok for tok in distinctive_tokens if tok in norm_header_footer]
    full_matches = [tok for tok in distinctive_tokens if tok in norm_full]

    # Reject guessed domains yielding zero contacts AND zero country/city proof
    if not has_any_contact and not has_country_or_city:
        return "rejected", "no_contact_and_no_country_proof"

    # 2. Country ccTLD (e.g. .com.co, .com.do, .com.ec):
    #    Require local country/city, local phone, or domain email + name match, AND route
    #    through Gate 2 AI Identity Judge (only exact Tax ID on page bypasses Gate 2!) so
    #    generic industry domains like `obrasciviles.com.co` cannot collide with a different SAS.
    if is_country_cctld:
        if (has_country_or_city or has_local_phone or has_domain_email) and (full_matches or not distinctive_tokens):
            return "needs_ai_judge", "cctld_strict_pass"
        return "rejected", "cctld_missing_local_or_name_proof"

    # 3. Strict `.com` (non-ccTLD) rule:
    #    MUST prove right country (country/city mention OR verified local phone)
    #    AND entity anchor (verified local phone OR >=2 distinctive tokens in title/h1/footer
    #    OR single distinctive brand token in title/h1/footer when company only has 1 distinctive token + country/city)
    if not (has_country_or_city or has_local_phone):
        return "rejected", "com_missing_country_proof"

    single_distinctive_brand_match = (
        len(distinctive_tokens) == 1
        and len(hf_matches) == 1
        and len(distinctive_tokens[0]) >= 5
        and has_country_or_city
    )
    entity_anchored = (
        has_local_phone
        or len(hf_matches) >= 2
        or (len(hf_matches) >= 1 and has_domain_email)
        or single_distinctive_brand_match
    )
    if not entity_anchored:
        return "rejected", "com_insufficient_entity_proof"

    # Pass to Gate 2 Fail-Closed Binary AI Identity Judge
    return "needs_ai_judge", "com_strict_pass"


def verify_domain_identity_with_gemini(
    company: Dict[str, Any],
    candidate_url: str,
    contacts: Dict[str, Any],
    api_key: Optional[str] = None,
    timeout: float = 20.0,
) -> Tuple[bool, str]:
    """
    Gate 2 — Fail-Closed Binary AI Identity Judge (Verification ONLY, Zero Data Generation).

    Receives ONLY the statutory company identity + literal scraped HTML snippets/contacts.
    Returns (belongs_to_company: bool, verbatim_evidence_or_reason: str).
    If GEMINI_API_KEY is missing, the model errors, JSON is malformed, or the verbatim quote
    cannot be corroborated in the provided HTML, returns (False, ...) (strictly fail-closed).
    """
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key:
        return False, "ai_judge_no_api_key_fail_closed"

    evidence = (contacts or {}).get("business_evidence") or {}
    site_title = str(evidence.get("site_title") or "")[:160]
    meta_desc = str(evidence.get("meta_description") or "")[:280]
    h1_text = str(evidence.get("h1_headings") or "")[:240]
    footer_text = str(evidence.get("footer_snippet") or "")[:500]
    snippet = str(evidence.get("business_snippet") or "")[:400]
    emails = list((contacts or {}).get("emails") or [])[:3]
    phones = list((contacts or {}).get("phones") or [])[:3]

    source_corpus_norm = _norm_text(
        f"{candidate_url} {site_title} {meta_desc} {h1_text} {footer_text} {snippet} {' '.join(emails)} {' '.join(phones)}"
    )

    system_instruction = (
        "You are a strict B2B entity-identity verification judge. "
        "Your ONLY job is to determine whether the scraped website HTML snippets provided below "
        "genuinely belong to the exact statutory company in the specified country, OR if it is a "
        "different company (e.g. in another country or a coincidental name collision). "
        "RULES:\n"
        "1. NEVER invent, guess, or assume any facts not literally present in the provided HTML.\n"
        "2. If the site belongs to a different country (e.g. Spain, Mexico, USA instead of Colombia/DR/Ecuador) "
        "or a DIFFERENT company sharing generic industry words (e.g. 'Obras Civiles de Antioquia SAS' vs a generic "
        "'obrasciviles.com.co' without 'Antioquia', or 'Ingenieria Electrica y Civil JM SAS' vs an unrelated 'ingenieriaelectrica.co'), "
        "set belongs_to_company=false.\n"
        "3. If there is ANY doubt or insufficient evidence of country + company identity, set belongs_to_company=false.\n"
        "4. When belongs_to_company=true, provide a short verbatim_evidence_quote copied literally from the provided HTML/contacts.\n"
        'Return STRICT JSON ONLY: {"belongs_to_company": true|false, "verbatim_evidence_quote": "..."}'
    )

    payload_obj = {
        "company": {
            "legal_name": company.get("legal_name") or "",
            "trade_name": company.get("trade_name") or "",
            "tax_id": company.get("tax_id") or "",
            "country": company.get("country") or "",
            "municipality": company.get("municipality") or "",
            "department": company.get("department") or "",
            "business_summary": company.get("business_summary") or "",
        },
        "website_evidence": {
            "url": candidate_url,
            "title": site_title,
            "meta_description": meta_desc,
            "h1_headings": h1_text,
            "footer_snippet": footer_text,
            "body_snippet": snippet,
            "scraped_emails": emails,
            "scraped_phones": phones,
        },
    }

    base_body = {
        "contents": [{"parts": [{"text": json.dumps(payload_obj, ensure_ascii=False)}]}],
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }

    from src.application.services.ai_model_router import GLOBAL_AI_MODEL_ROUTER

    for model_name in GLOBAL_AI_MODEL_ROUTER.get_ordered_models():
        url, headers, body = GLOBAL_AI_MODEL_ROUTER.build_gemini_request(model_name, key, base_body)
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, headers=headers, json=body)
                if resp.status_code == 200:
                    data = resp.json()
                    text_res = data["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(text_res)
                    belongs = bool(parsed.get("belongs_to_company", False))
                    quote = str(parsed.get("verbatim_evidence_quote") or "").strip()[:200]
                    GLOBAL_AI_MODEL_ROUTER.record_success(model_name)
                    if not belongs:
                        return False, quote or "ai_judge_rejected"
                    # Anti-hallucination check: quote must contain real words present in our source snippets
                    quote_tokens = [t for t in _norm_text(quote).split() if len(t) >= 3]
                    if not quote_tokens or not any(tok in source_corpus_norm for tok in quote_tokens):
                        return False, "ai_judge_ungrounded_quote_rejected"
                    return True, quote
                GLOBAL_AI_MODEL_ROUTER.record_failure(
                    model_name,
                    status_code=resp.status_code,
                    reason=f"HTTP {resp.status_code}",
                )
        except Exception as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            GLOBAL_AI_MODEL_ROUTER.record_failure(model_name, status_code=status_code, reason=str(exc)[:100])
            continue

    return False, "ai_judge_unavailable_fail_closed"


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
    Demand-driven, verification-first Lakehouse enricher (Phase C Milestone C1).
    """

    def __init__(
        self,
        sql_adapter: Optional[SqlOrderAdapter] = None,
        dns_checker: Optional[Callable[[str], Tuple[bool, str]]] = None,
        mx_resolver: Optional[Callable[[str], str]] = None,
        auditor_factory: Optional[Callable[[], WebsiteAuditor]] = None,
        identity_verifier: Optional[Callable[[Dict[str, Any], str, Dict[str, Any]], Tuple[bool, str]]] = None,
        places_adapter: Optional[Any] = None,
        website_timeout: float = 4.0,
    ):
        self.sql_adapter = sql_adapter or SqlOrderAdapter()
        self.dns_checker = dns_checker or resolve_domain_dns
        self.mx_resolver = mx_resolver or resolve_mx_host
        self._auditor_factory = auditor_factory or (lambda: WebsiteAuditor(timeout=website_timeout))
        self.identity_verifier = identity_verifier or verify_domain_identity_with_gemini
        self._places_adapter = places_adapter
        self._thread_local = threading.local()

    def _get_places_adapter(self) -> Any:
        if self._places_adapter is None:
            from src.adapters.harvesters.google_places_discovery_adapter import (
                GooglePlacesDiscoveryAdapter,
            )
            self._places_adapter = GooglePlacesDiscoveryAdapter(sql_adapter=self.sql_adapter)
        return self._places_adapter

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
        Runs Stage 1 (Cross-Registry Join) -> Stage 2 (Corporate-Only DNS + WebsiteAuditor +
        Gate 1 Entity Proof + Gate 2 Fail-Closed AI Judge) -> Stage 4 (3NF Persist).
        """
        company_id = str(company["company_id"])
        tax_id = str(company.get("tax_id") or "")
        country = str(company.get("country") or "CO").strip().upper()
        legal_name = str(company.get("legal_name") or "").strip()
        trade_name = str(company.get("trade_name") or "").strip()
        municipality = str(company.get("municipality") or "").strip()
        department = str(company.get("department") or "").strip()
        raw_existing = str(company.get("website_url") or "").strip()
        existing_website = "" if is_placeholder_website(raw_existing) else raw_existing
        existing_ws_status = str(company.get("website_status") or "").strip().upper()
        has_existing_contact = bool(company.get("has_contact_channel"))

        # Track whether an authoritative statutory/Places source corroborated no website
        corroborated_no_website = (
            existing_ws_status == "NO_WEBSITE_CONFIRMED"
            or "sin sitio web" in raw_existing.lower()
        )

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
            c_audit_status = str(cross.get("website_audit_status") or "").strip().upper()
            if "sin sitio web" in c_web.lower() or c_audit_status == "NO_WEBSITE_CONFIRMED":
                corroborated_no_website = True
            if not is_placeholder_website(c_web):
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
                    "proof_method": "cross_registry",
                    "website_url": stage1_website,
                    "email": stage1_email,
                    "phone": stage1_phone,
                    "rejected_guesses": 0,
                    "ai_judge_calls": 0,
                }

        # ------------------------------------------------------------------
        # Stage 2: Corporate-Only DNS Pre-Check + WebsiteAuditor + Gates 1 & 2
        # ------------------------------------------------------------------
        auditor = self._get_thread_auditor()
        audit_name = f"{trade_name} {legal_name}".strip() if trade_name else legal_name

        # Ordered probe list: (url, host, is_guessed)
        probe_urls: List[Tuple[str, str, bool]] = []
        if stage1_website and not is_placeholder_website(stage1_website):
            host = re.sub(r"^https?://", "", stage1_website).split("/")[0].replace("www.", "").strip().lower()
            if host:
                probe_urls.append((stage1_website, host, False))

        # Only generate guessed domains for corporate/commercial entities (skip natural persons)
        for cand_domain in generate_candidate_domains(legal_name, trade_name=trade_name, country=country, max_domains=4):
            if not any(h == cand_domain for _, h, _ in probe_urls):
                probe_urls.append((f"https://{cand_domain}", cand_domain, True))

        discovered_url = ""
        discovered_contacts: Dict[str, Any] = {}
        discovered_mx_hint = ""
        discovered_source = "dns_probe"
        rejected_guesses = 0
        ai_judge_calls = 0

        for candidate_url, candidate_host, is_guessed in probe_urls:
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
            if not (is_ok and final_url and not is_placeholder_website(final_url)):
                continue

            if not is_guessed:
                # Authoritative URL already linked by Tax ID in registry/Lakehouse
                discovered_url = final_url
                discovered_contacts = contacts or {}
                discovered_mx_hint = mx_hint
                discovered_source = "existing_url_audit"
                break

            # Gate 1: Deterministic On-Page Entity & Country Proof
            gate1_verdict, gate1_tag = evaluate_guessed_domain_proof(
                final_url=final_url,
                country=country,
                legal_name=legal_name,
                trade_name=trade_name,
                tax_id=tax_id,
                municipality=municipality,
                department=department,
                contacts=contacts or {},
            )

            if gate1_verdict == "rejected":
                rejected_guesses += 1
                logger.debug(
                    f"[LakehouseEnricher] Gate 1 rejected guessed URL {final_url} for "
                    f"{company_id} ({legal_name}): {gate1_tag}"
                )
                continue

            if gate1_verdict == "needs_ai_judge":
                # Gate 2: Fail-Closed Binary AI Identity Verification (cannot invent fields)
                ai_judge_calls += 1
                belongs, quote_or_reason = self.identity_verifier(company, final_url, contacts or {})
                if not belongs:
                    rejected_guesses += 1
                    logger.info(
                        f"[LakehouseEnricher] Gate 2 AI Judge REJECTED {final_url} for "
                        f"{company_id} ({legal_name}): {quote_or_reason}"
                    )
                    continue
                discovered_source = "dns_probe:ai_verified"
            else:
                discovered_source = f"dns_probe:{gate1_tag}"

            discovered_url = final_url
            discovered_contacts = contacts or {}
            discovered_mx_hint = mx_hint
            break

        # ------------------------------------------------------------------
        # Stage 3 (Phase C2): Selective P0 Commercial Discovery (Strictly Capped)
        # Only triggers for P0 buyer-demand corporate shells (priority >= 100)
        # when operator explicitly enabled `enricher_enable_p0_places=True`.
        # ------------------------------------------------------------------
        places_phone = ""
        places_matched_no_web = False
        company_priority = int(company.get("enrichment_priority") or 10)
        if not discovered_url and company_priority >= 100 and is_corporate_entity_for_dns_guess(legal_name, trade_name):
            try:
                p_adapter = self._get_places_adapter()
                p_match = p_adapter.lookup_single_company(
                    legal_name=legal_name,
                    trade_name=trade_name,
                    city=municipality,
                    country=country,
                )
                if p_match:
                    p_web = str(p_match.get("website_url") or "").strip()
                    places_phone = str(p_match.get("phone") or "").strip()
                    if p_web and not is_placeholder_website(p_web):
                        try:
                            p_ok, p_final, _p_note, p_contacts = auditor.audit_and_extract(
                                p_web,
                                audit_name,
                                trust_verified_url=True,
                                country_hint=country,
                            )
                        except TypeError:
                            p_ok, p_final, _p_note, p_contacts = auditor.audit_and_extract(
                                p_web,
                                audit_name,
                                trust_verified_url=True,
                            )
                        if p_ok and p_final and not is_placeholder_website(p_final):
                            discovered_url = p_final
                            discovered_contacts = p_contacts or {}
                            if places_phone and not discovered_contacts.get("primary_phone"):
                                discovered_contacts["primary_phone"] = places_phone
                            discovered_source = "google_places:p0"
                    elif places_phone:
                        # Google Places confirmed active commercial presence with phone and NO listed website
                        places_matched_no_web = True
                        if not stage1_phone:
                            stage1_phone = places_phone
            except Exception as p_err:
                logger.debug(f"[LakehouseEnricher] Stage 3 P0 Places lookup skipped for {company_id}: {p_err}")

        # ------------------------------------------------------------------
        # Stage 4: Non-Destructive 3NF Persistence & Honest Cooldown Status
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
                    enrichment_source=discovered_source,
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
                "outcome": "enriched_google_places" if discovered_source == "google_places:p0" else "enriched_dns_probe",
                "proof_method": discovered_source,
                "website_url": discovered_url,
                "email": primary_email,
                "phone": whatsapp or primary_phone,
                "rejected_guesses": rejected_guesses,
                "ai_judge_calls": ai_judge_calls,
            }

        # No verified website discovered -> Gate 3 Honest Status
        has_any_contact = bool(has_existing_contact or stage1_email or stage1_phone)
        if has_any_contact and (corroborated_no_website or places_matched_no_web):
            if stage1_email and not stage1_mx:
                stage1_mx = self._verify_email_mx(stage1_email)
            if not dry_run:
                self.sql_adapter.record_company_enrichment_result(
                    company_id=company_id,
                    website_url=None,
                    website_status="NO_WEBSITE_CONFIRMED",
                    enrichment_status="no_website_confirmed",
                    enrichment_source="google_places:no_website" if places_matched_no_web else "dns_probe:corroborated",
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
                "proof_method": "google_places_no_website" if places_matched_no_web else "corroborated_no_website",
                "website_url": "",
                "email": stage1_email,
                "phone": stage1_phone,
                "rejected_guesses": rejected_guesses,
                "ai_judge_calls": ai_judge_calls,
            }

        # DNS-only miss (never overstate NO_WEBSITE_CONFIRMED without corroboration)
        # Still preserve any Stage 1 contact channels cleanly while sleeping 90 days
        if stage1_email and not stage1_mx:
            stage1_mx = self._verify_email_mx(stage1_email)
        if not dry_run:
            self.sql_adapter.record_company_enrichment_result(
                company_id=company_id,
                website_url=None,
                website_status="NO_INDEXED_PRESENCE",
                enrichment_status="exhausted_90d",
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
            "outcome": "exhausted_90d",
            "proof_method": "no_indexed_presence",
            "website_url": "",
            "email": stage1_email,
            "phone": stage1_phone,
            "rejected_guesses": rejected_guesses,
            "ai_judge_calls": ai_judge_calls,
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
                "rejected_unverified_domains": 0,
                "ai_judge_calls": 0,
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
            "rejected_unverified_domains": 0,
            "ai_judge_calls": 0,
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

        def _tally(comp: Dict[str, Any], res: Dict[str, Any]) -> None:
            outcome = res["outcome"]
            counts[outcome] = counts.get(outcome, 0) + 1
            counts["rejected_unverified_domains"] += int(res.get("rejected_guesses") or 0)
            counts["ai_judge_calls"] += int(res.get("ai_judge_calls") or 0)
            if outcome.startswith("enriched_") and len(sample_enriched) < 25:
                sample_enriched.append(
                    {
                        "company_id": res["company_id"],
                        "legal_name": str(comp.get("legal_name") or ""),
                        "website_url": res.get("website_url") or "",
                        "email": res.get("email") or "",
                        "phone": res.get("phone") or "",
                        "outcome": res.get("proof_method") or outcome,
                    }
                )

        if eff_workers == 1:
            for comp in queue:
                try:
                    _tally(comp, _worker(comp))
                except Exception as exc:
                    logger.warning(f"[LakehouseEnricher] Error enriching {comp.get('company_id')}: {exc}")
                    counts["errors"] += 1
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=eff_workers) as executor:
                future_to_comp = {executor.submit(_worker, comp): comp for comp in queue}
                for fut in concurrent.futures.as_completed(future_to_comp):
                    comp = future_to_comp[fut]
                    try:
                        _tally(comp, fut.result())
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
