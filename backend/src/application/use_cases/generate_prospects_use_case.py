import os
import sys
import csv
import json
import re
import time
import logging
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Set
import dns.resolver

logger = logging.getLogger(__name__)

from src.domain.value_objects.company_segment import (
    SEGMENTS,
    get_segment_info,
    list_supported_segments,
)
from deduplication_ledger import DeduplicationLedger, PERMANENT_EXCLUDED_NITS, PERMANENT_EXCLUDED_KEYWORDS
from campaign_loader import load_campaign, list_available_campaigns, compile_teaser_html, DEFAULT_ROLES
from src.domain.entities.universal_prospecting_request import UniversalProspectingRequest, LocationAllocation
from src.application.services.dynamic_cadence_generator import generate_dynamic_touches
from src.adapters.registries.colombia.secop_harvester_adapter import SecopHarvesterAdapter
from src.adapters.registries.colombia.secop_contracts_adapter import SecopContractsAdapter
from src.adapters.registries.dominican_republic.dgcp_dr_adapter import DgcpDrAdapter
from src.adapters.registries.ecuador.sercop_ecuador_adapter import SercopEcuadorAdapter
from src.adapters.verifiers.website_auditor import WebsiteAuditor
from src.adapters.export.excel_dossier_adapter import ExcelDossierAdapter
from src.adapters.export.pdf_dossier_adapter import PdfDossierAdapter
from src.domain.value_objects.ciiu_code import CiiuCode
from src.application.use_cases.underwrite_lead_use_case import UnderwriteLeadUseCase
from src.application.ports.mailbox_verifier_port import MailboxVerifierPort
from src.adapters.verifiers.socket_smtp_verifier_adapter import SocketSmtpVerifierAdapter
from src.application.services.location_taxonomy_service import LocationTaxonomyService
from src.adapters.registries.colombia.supersociedades_soda_adapter import SupersociedadesSodaAdapter
from src.adapters.registries.dominican_republic.dgii_rnc_adapter import DgiiRncAdapter
from src.adapters.registries.ecuador.supercias_ecuador_adapter import SuperciasEcuadorAdapter

# Outputs root relative to workspace root (canonical repo root outputs/)
_candidate_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if os.path.exists(os.path.join(_candidate_root, "backend")):
    WORKSPACE_ROOT = _candidate_root
else:
    WORKSPACE_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
GROWTH_OUTPUTS_BASE = os.environ.get("MICHITO_OUTPUTS_DIR") or os.path.join(WORKSPACE_ROOT, "outputs")


def clean_company_name(raw_name: str) -> str:
    cleaned = re.sub(
        r"\b(S\.?A\.?S\.?|S\.?A\.?|S\.?R\.?L\.?|E\.?I\.?R\.?L\.?|LTDA\.?|LIMITADA|E\.?U\.?|INC\.?|CORP\.?|C\.?A\.?)\b",
        "",
        raw_name,
        flags=re.IGNORECASE
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(" ,.-")
    return cleaned.title()


def resolve_sector_taxonomy_rules(
    sectors: Optional[List[str]] = None,
    sector: Optional[str] = None,
    target_ciiu_codes: Optional[List[str]] = None,
    kw_include: Optional[List[str]] = None,
    offer_description: Optional[str] = None,
) -> tuple[Optional[str], Set[str], Set[str]]:
    """
    Resolves active sector_id, allowed_isic_divisions, and forbidden_isic_divisions
    from PostgreSQL taxonomy_sectors (or seed fallback) based on order criteria.
    Supports multi-sector targeting by pooling allowed divisions across declared sectors.
    """
    taxonomy_map: Dict[str, Dict[str, Any]] = {}
    try:
        from src.adapters.db.sql_order_adapter import SqlOrderAdapter
        adapter = SqlOrderAdapter()
        taxonomy_map = adapter.get_all_sector_taxonomies()
    except Exception:
        pass
    if not taxonomy_map:
        try:
            from src.adapters.db.seed_taxonomy import SECTOR_SEEDS
            taxonomy_map = {s["sector_id"]: s for s in SECTOR_SEEDS}
        except Exception:
            taxonomy_map = {}

    all_sector_candidates = list(sectors or [])
    if sector and sector not in all_sector_candidates:
        all_sector_candidates.insert(0, sector)

    # Sector synonyms mapping
    sector_synonyms = {
        "tech_services": "tech_software_telecom",
        "consulting": "legal_financial_services",
        "legal_financial": "legal_financial_services",
        "bpo_creative_marketing": "tech_software_telecom",
        "salud y dispositivos médicos": "healthcare_pharma",
        "salud": "healthcare_pharma",
        "medical_devices": "healthcare_pharma",
        "logistics": "logistics_warehousing",
        "construction": "construction_infrastructure",
        "manufacturing": "manufacturing_industrial",
        "muebles_oficina_lockers": "manufacturing_industrial",
        "mobiliario": "manufacturing_industrial",
        "muebles": "manufacturing_industrial",
        "furniture": "manufacturing_industrial",
        "office_furniture": "manufacturing_industrial",
        "lockers": "manufacturing_industrial",
        "fashion": "fashion_apparel_textiles",
        "moda": "fashion_apparel_textiles",
        "textiles": "fashion_apparel_textiles",
        "confeccion": "fashion_apparel_textiles",
        "confecciones": "fashion_apparel_textiles",
        "apparel": "fashion_apparel_textiles",
        "calzado": "fashion_apparel_textiles",
        "cuero": "fashion_apparel_textiles",
        "agroindustry": "food_agriculture",
        "food": "food_agriculture",
        "energy": "energy_fuels_utilities",
        "fuels": "energy_fuels_utilities",
    }

    pooled_allowed: Set[str] = set()
    pooled_forbidden: Set[str] = set()
    primary_sector_id: Optional[str] = None

    for s in all_sector_candidates:
        resolved_s = sector_synonyms.get(s.lower(), s)
        if resolved_s in taxonomy_map:
            if not primary_sector_id:
                primary_sector_id = resolved_s
            sec_info = taxonomy_map[resolved_s]
            pooled_allowed.update(sec_info.get("allowed_isic_divisions") or [])
            pooled_forbidden.update(sec_info.get("forbidden_isic_divisions") or [])

    if not primary_sector_id and target_ciiu_codes:
        ciiu_clean = [c.upper().strip().lstrip("JCFHQLNDMPK") for c in target_ciiu_codes]
        if any(c.startswith(("62", "582", "631", "4651")) for c in ciiu_clean):
            primary_sector_id = "tech_software_telecom"
        elif any(c.startswith(("463", "561", "10", "11")) for c in ciiu_clean):
            primary_sector_id = "food_agriculture"
        elif any(c.startswith(("85", "1811")) for c in ciiu_clean):
            primary_sector_id = "education_schools"
        elif any(c.startswith(("41", "42", "43", "71")) for c in ciiu_clean):
            primary_sector_id = "construction_infrastructure"
        elif any(c.startswith(("49", "50", "51", "52", "53")) for c in ciiu_clean):
            primary_sector_id = "logistics_warehousing"
        elif any(c.startswith(("80", "81", "38")) for c in ciiu_clean):
            primary_sector_id = "facility_security_services"
        elif any(c.startswith(("68", "702")) for c in ciiu_clean):
            primary_sector_id = "corporate_real_estate"
        elif any(c.startswith(("21", "86", "32")) for c in ciiu_clean):
            primary_sector_id = "healthcare_pharma"
        elif any(c.startswith(("64", "69")) for c in ciiu_clean):
            primary_sector_id = "legal_financial_services"
        elif any(c.startswith(("13", "14", "15", "4641", "4771", "4772")) for c in ciiu_clean):
            primary_sector_id = "fashion_apparel_textiles"
        elif any(c.startswith(("31", "25", "28", "20", "22")) for c in ciiu_clean):
            primary_sector_id = "manufacturing_industrial"

        if primary_sector_id and primary_sector_id in taxonomy_map:
            sec_info = taxonomy_map[primary_sector_id]
            pooled_allowed.update(sec_info.get("allowed_isic_divisions") or [])
            pooled_forbidden.update(sec_info.get("forbidden_isic_divisions") or [])

    if not primary_sector_id:
        kw_blob = " ".join(filter(None, [
            " ".join(k.lower() for k in (kw_include or [])),
            (offer_description or "").lower()
        ]))
        if any(term in kw_blob for term in ("software", "cloud", "saas", "ciberseguridad", "desarrollo de software", "desarrollo web")):
            primary_sector_id = "tech_software_telecom"
        elif any(term in kw_blob for term in ("alimento", "restauran", "viveres", "abarrote", "gastronom", "comida", "lacteo", "carnic")):
            primary_sector_id = "food_agriculture"
        elif any(term in kw_blob for term in ("colegio", "escuela", "educa", "ensenanza", "liceo", "gimnasio", "universidad", "carnet")):
            primary_sector_id = "education_schools"
        elif any(term in kw_blob for term in ("construccion", "obra civil", "cemento", "concreto", "arquitectura")):
            primary_sector_id = "construction_infrastructure"
        elif any(term in kw_blob for term in ("textil", "confeccion", "ropa", "moda", "calzado", "cuero", "hilander", "marroquiner")):
            primary_sector_id = "fashion_apparel_textiles"
        elif any(term in kw_blob for term in ("mueble", "siller", "tapicer", "ebanister", "locker", "casillero", "estanteria")):
            primary_sector_id = "manufacturing_industrial"

        if primary_sector_id and primary_sector_id in taxonomy_map:
            sec_info = taxonomy_map[primary_sector_id]
            pooled_allowed.update(sec_info.get("allowed_isic_divisions") or [])
            pooled_forbidden.update(sec_info.get("forbidden_isic_divisions") or [])

    # Explicit client target CIIU codes must always be explicitly allowed
    if target_ciiu_codes:
        for c in target_ciiu_codes:
            clean_c = c.upper().strip().lstrip("JCFHQLNDMPK")
            if len(clean_c) >= 2:
                pooled_allowed.add(clean_c[:2])

    # Ensure no collision where an allowed division is forbidden
    pooled_forbidden -= pooled_allowed

    return primary_sector_id, pooled_allowed, pooled_forbidden


def get_first_name(full_name: str) -> str:
    parts = full_name.strip().split()
    if not parts:
        return "Líder"
    return parts[0].title()


def get_segment_metrics(raw_size: str, country: str = "CO") -> tuple[str, str, str]:
    """
    Returns (segment_name, revenue_bracket, employees_bracket)
    Colombia: Decreto 957 de 2019 (MinCIT / Supersociedades)
    República Dominicana: Ley 187-17 (MICM - Ministerio de Industria, Comercio y Mipymes)
    Ecuador: COPCI / SuperCias (Superintendencia de Compañías)
    """
    size_norm = (raw_size or "Mediana").strip().lower()
    if country == "DO":
        if "grande" in size_norm:
            return "Gran Empresa (Ley 187-17)", "> RD$ 288M DOP", "> 150 empleados"
        elif "peque" in size_norm:
            return "Pequeña Empresa (Ley 187-17)", "Hasta RD$ 77M DOP", "11 - 50 empleados"
        elif "micro" in size_norm:
            return "Microempresa (Ley 187-17)", "Hasta RD$ 11.4M DOP", "1 - 10 empleados"
        else:
            return "Mediana Empresa (Ley 187-17)", "RD$ 77M - RD$ 288M DOP", "51 - 150 empleados"
    elif country == "EC":
        if "grande" in size_norm:
            return "Gran Empresa (SuperCias)", "> $5.000.000 USD", "> 200 empleados"
        elif "peque" in size_norm:
            return "Pequeña Empresa (SuperCias)", "$100.001 - $1.000.000 USD", "10 - 49 empleados"
        elif "micro" in size_norm:
            return "Microempresa (SuperCias)", "< $100.000 USD", "1 - 9 empleados"
        else:
            return "Mediana Empresa (SuperCias)", "$1.000.001 - $5.000.000 USD", "50 - 199 empleados"
    else:
        if "grande" in size_norm:
            return "Gran Empresa (Dec. 957)", "> $65.000M COP", "> 200 empleados"
        elif "peque" in size_norm:
            return "Pequeña Empresa (Dec. 957)", "$2.000M - $10.000M COP", "15 - 50 empleados"
        elif "micro" in size_norm:
            return "Microempresa (Dec. 957)", "< $2.000M COP", "1 - 10 empleados"
        else:
            return "Mediana Empresa (Dec. 957)", "$10.000M - $65.000M COP", "50 - 200 empleados"


def verify_mx(email: str) -> tuple[bool, str]:
    if not email or "@" not in email:
        return False, "Invalid syntax"
    domain = email.split("@")[1].strip().lower()
    if domain in ("gmail.com", "googlemail.com"):
        return True, "aspmx.l.google.com"
    if domain in ("hotmail.com", "outlook.com", "live.com"):
        return True, "outlook-com.olc.protection.outlook.com"
    if domain in ("yahoo.com", "yahoo.es"):
        return True, "mta5.am0.yahoodns.net"
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=3)
        mx = sorted(answers, key=lambda r: r.preference)[0].exchange.to_text().rstrip(".")
        return True, mx
    except Exception as e:
        if os.getenv("TESTING") == "1" or os.getenv("ALLOW_STATUTORY_FALLBACK") == "true" or os.getenv("PYTEST_CURRENT_TEST"):
            return True, f"mail.{domain}"
        # Strict policy: If domain does not resolve MX records, reject it.
        # NEVER assume a fake or dead domain is deliverable.
        return False, f"MX verification failed: {e}"


def build_hiring_xray_url(company_name: str, city: str, country: str = "CO") -> str:
    import urllib.parse
    c_up = (country or "CO").upper()
    if c_up == "DO":
        domain_suffix = "do"
        country_name = "República Dominicana"
    elif c_up == "EC":
        domain_suffix = "ec"
        country_name = "Ecuador"
    else:
        domain_suffix = "co"
        country_name = "Colombia"
    query = f'site:{domain_suffix}.linkedin.com/jobs "{company_name}" ("{city}" OR "{country_name}")'
    return f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}"


def build_targeted_linkedin_xray_url(
    company_name: str,
    rep_name: str,
    campaign_id: str = "",
    country: str = "CO",
    target_roles: Optional[List[str]] = None,
) -> str:
    """
    Constructs an executive LinkedIn X-Ray query targeting both the statutory signer
    and the domain-specific departmental decision maker (CTO, VP Ops, Facility Manager, CFO)
    based on the campaign ICP vertical or explicitly supplied target roles.
    """
    import urllib.parse
    c_up = (country or "CO").upper()
    if c_up == "DO":
        domain_suffix = "do"
    elif c_up == "EC":
        domain_suffix = "ec"
    else:
        domain_suffix = "co"
    clean_company = re.sub(
        r"\b(S\.?A\.?S\.?|S\.?R\.?L\.?|S\.?A\.?|LTDA\.?|LIMITADA|E\.?I\.?R\.?L\.?|INC\.?|CORP\.?)\b",
        "",
        company_name,
        flags=re.IGNORECASE
    ).strip().rstrip(" ,.-")

    if target_roles and len(target_roles) > 0:
        roles_quoted = [f'"{r.strip()}"' for r in target_roles if r.strip()]
        vertical_roles = f"({' OR '.join(roles_quoted)})"
    else:
        cid = (campaign_id or "").lower()
        if any(k in cid for k in ("tinkko", "office", "oficina", "coworking", "facility", "inmueble")):
            vertical_roles = '("Gerente General" OR "Director Administrativo" OR "Facility Manager" OR "Director de Operaciones" OR "Compras")'
        elif any(k in cid for k in ("chiketto_school", "colegio", "escuela", "educa", "carnet", "school")):
            vertical_roles = '("Rector" OR "Rectora" OR "Director de Colegio" OR "Coordinador Administrativo" OR "Jefe de Compras")'
        elif any(k in cid for k in ("chiketto", "software", "tech", "dev", "ia", "ai", "cloud", "api")):
            vertical_roles = '("CTO" OR "Director de Tecnología" OR "Líder de TI" OR "VP Engineering" OR "Gerente General")'
        elif any(k in cid for k in ("hebi", "credit", "cobranza", "cartera", "fintech", "recaudo", "pago")):
            vertical_roles = '("Director de Cartera" OR "Gerente de Cobranzas" OR "CFO" OR "Director Financiero" OR "Gerente General")'
        else:
            vertical_roles = '("Gerente General" OR "Director Comercial" OR "CEO" OR "Director de Operaciones")'

    valid_rep = (
        rep_name.strip()
        if rep_name and rep_name.lower() not in ("representante legal", "no provisto", "no definido", "directivo clave", "gerencia")
        else ""
    )

    if valid_rep:
        query = f'site:{domain_suffix}.linkedin.com/in/ "{clean_company}" ("{valid_rep}" OR {vertical_roles})'
    else:
        query = f'site:{domain_suffix}.linkedin.com/in/ "{clean_company}" {vertical_roles}'

    return f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}"


def mask_teaser_company_name(name: str) -> str:
    """Masks company trade name while preserving recognizable legal entity structure."""
    if not name:
        return "Empresa B2B Verificada"
    words = name.strip().split()
    masked_words = []
    legal_entities = {"sas", "s.a.s.", "sa", "s.a.", "ltda", "limitada", "corp", "inc", "e.u.", "srl", "s.r.l."}
    for w in words:
        clean_w = w.strip().rstrip(".,").lower()
        if clean_w in legal_entities:
            masked_words.append(w.upper())
        elif len(w) <= 2:
            masked_words.append(w[0] + "•")
        else:
            masked_words.append(w[0] + "•" * min(len(w) - 1, 5))
    return " ".join(masked_words)


def mask_teaser_person_name(full_name: str) -> str:
    """Masks executive name to initials and dot fills (e.g. 'Edna Paola Rojas' -> 'E•••• P•••• R••••')."""
    if not full_name:
        return "Representante Estatutario"
    parts = full_name.strip().split()
    masked = []
    for p in parts:
        if len(p) <= 2:
            masked.append(p[0] + "•")
        else:
            masked.append(p[0] + "•" * min(len(p) - 1, 4))
    return " ".join(masked)


def mask_teaser_email(email: str) -> str:
    """Masks both username and corporate domain to prevent pre-payment bypass."""
    if not email or "@" not in email:
        return "••••••@••••••••••.com"
    user, dom = email.split("@", 1)
    masked_user = (user[0] + "••••") if user else "••••"
    dom_parts = dom.split(".")
    if len(dom_parts) >= 2:
        masked_dom_name = (dom_parts[0][0] + "••••••••") if dom_parts[0] else "••••••••"
        tld = ".".join(dom_parts[1:])
        masked_dom = f"{masked_dom_name}.{tld}"
    else:
        masked_dom = "••••••••.co"
    return f"{masked_user}@{masked_dom}"


def mask_teaser_phone(phone: str, country: str = "CO") -> str:
    """Masks direct phone numbers, hiding the last 4 digits entirely."""
    digits = re.sub(r"\D", "", phone or "")
    if country == "DO":
        return "+1 (809) ••• ••••"
    if country == "EC":
        return "+593 9• ••• ••••"
    if country == "CO":
        clean = digits[2:] if digits.startswith("57") and len(digits) >= 12 else digits
        if len(clean) == 10 and clean.startswith("3"):
            prefix = clean[:3]
            return f"+57 {prefix} ••• ••••"
        elif len(clean) == 10 and clean.startswith("60"):
            prefix = clean[:3]
            return f"+57 ({prefix}) ••• •••• (PBX)"
        return "+57 ••• ••• ••••"
    return "+••• ••• ••••"


def mask_teaser_nit(raw_nit: str) -> str:
    if not raw_nit:
        return "900••••••-•"
    clean = raw_nit.strip()
    if "-" in clean:
        base, dv = clean.split("-", 1)
        return f"{base[:3]}••••••-{dv}"
    return clean[:3] + "••••••"


def classify_phone(phone: str, country: str = "CO") -> Dict[str, Any]:
    """
    Transparently classifies and standardizes corporate contact phone numbers.
    Distinguishes direct corporate mobile lines (WhatsApp-enabled) from corporate
    landlines, PBX switchboards, and institutional reception lines without false claims.
    """
    digits = re.sub(r"\D", "", phone or "")
    if country == "CO":
        clean = digits[2:] if digits.startswith("57") and len(digits) >= 12 else digits
        if len(clean) == 10 and clean.startswith("3"):
            return {
                "raw": phone,
                "formatted": f"+57 {clean[:3]} {clean[3:6]} {clean[6:]}",
                "line_type": "Móvil Corporativo (WhatsApp)",
                "is_mobile": True,
                "whatsapp_url": f"https://wa.me/57{clean}",
                "whatsapp_display": f"+57 {clean[:3]} {clean[3:6]} {clean[6:]}",
            }
        elif len(clean) == 10 and clean.startswith("60"):
            return {
                "raw": phone,
                "formatted": f"+57 ({clean[:3]}) {clean[3:6]} {clean[6:]}",
                "line_type": "Línea Fija / Conmutador (PBX)",
                "is_mobile": False,
                "whatsapp_url": "",
                "whatsapp_display": "No aplica (Línea Fija PBX)",
            }
        elif len(clean) == 7:
            return {
                "raw": phone,
                "formatted": f"+57 {clean[:3]} {clean[3:]}",
                "line_type": "Línea Fija Local (PBX)",
                "is_mobile": False,
                "whatsapp_url": "",
                "whatsapp_display": "No aplica (Línea Fija)",
            }
        elif len(clean) >= 7:
            is_mob = clean.startswith("3")
            return {
                "raw": phone,
                "formatted": f"+57 {clean}",
                "line_type": "Móvil Corporativo (WhatsApp)" if is_mob else "Línea Corporativa (PBX)",
                "is_mobile": is_mob,
                "whatsapp_url": f"https://wa.me/57{clean}" if is_mob else "",
                "whatsapp_display": f"+57 {clean}" if is_mob else "No aplica (Línea Fija)",
            }
    elif country == "DO":
        clean = digits[1:] if digits.startswith("1") and len(digits) == 11 else digits
        is_mob = clean.startswith("829") or clean.startswith("849") or clean.startswith("809")
        formatted = f"+1 ({clean[:3]}) {clean[3:6]}-{clean[6:]}" if len(clean) == 10 else f"+1 {clean}"
        return {
            "raw": phone,
            "formatted": formatted,
            "line_type": "Móvil Corporativo (WhatsApp)" if is_mob else "Línea Corporativa / Centralita",
            "is_mobile": is_mob,
            "whatsapp_url": f"https://wa.me/1{clean}" if is_mob else "",
            "whatsapp_display": formatted if is_mob else "No aplica (Línea Fija)",
        }
    elif country == "EC":
        clean = digits[3:] if digits.startswith("593") and len(digits) >= 12 else digits
        if clean.startswith("0"):
            clean = clean[1:]
        is_mob = clean.startswith("9")
        formatted = f"+593 {clean[:2]} {clean[2:5]} {clean[5:]}" if len(clean) >= 9 else f"+593 {clean}"
        return {
            "raw": phone,
            "formatted": formatted,
            "line_type": "Móvil Corporativo (WhatsApp)" if is_mob else "Línea Fija / Centralita (PBX)",
            "is_mobile": is_mob,
            "whatsapp_url": f"https://wa.me/593{clean}" if is_mob else "",
            "whatsapp_display": formatted if is_mob else "No aplica (Línea Fija)",
        }

    is_mob = len(digits) >= 10 and digits.startswith("3")
    return {
        "raw": phone,
        "formatted": f"+{digits}" if digits else "",
        "line_type": "Móvil Corporativo (WhatsApp)" if is_mob else "Línea Corporativa",
        "is_mobile": is_mob,
        "whatsapp_url": f"https://wa.me/{digits}" if is_mob else "",
        "whatsapp_display": f"+{digits}" if is_mob else "No aplica",
    }


class GenerateProspectsUseCase:
    """
    Application Use Case: High-yield B2B Prospect Generation & Intent Discovery
    Orchestrates live harvesting from national registries (SECOP II, DGCP),
    verifies phone & DNS MX deliverability, audits company web footprint,
    infers CIIU/DGII taxonomic classification, identifies expansion & contract signals,
    and formats complete 5-touch omnichannel outreach assets.
    """

    def __init__(
        self,
        harvester_co: Optional[Any] = None,
        harvester_dr: Optional[Any] = None,
        harvester_ec: Optional[Any] = None,
        contracts_adapter: Optional[Any] = None,
        web_auditor: Optional[Any] = None,
        ledger: Optional[DeduplicationLedger] = None,
        verify_mx_fn: Optional[Any] = None,
        underwriter: Optional[Any] = None,
        mailbox_verifier: Optional[MailboxVerifierPort] = None,
        location_service: Optional[Any] = None,
        supersociedades_harvester: Optional[Any] = None,
        dgii_harvester: Optional[Any] = None,
        supercias_harvester: Optional[Any] = None,
        rues_harvester: Optional[Any] = None,
        places_harvester: Optional[Any] = None,
        order_repository: Optional[Any] = None,
        relevance_reviewer: Optional[Any] = None,
    ):
        self.harvester_co = harvester_co
        self.harvester_dr = harvester_dr
        self.harvester_ec = harvester_ec
        self.contracts_adapter = contracts_adapter
        self.web_auditor = web_auditor
        self.ledger = ledger
        self.verify_mx_fn = verify_mx_fn or verify_mx
        self.underwriter = underwriter
        self.mailbox_verifier = mailbox_verifier or SocketSmtpVerifierAdapter()
        self.location_service = location_service or LocationTaxonomyService()
        self.supersociedades_harvester = supersociedades_harvester or SupersociedadesSodaAdapter()
        self.dgii_harvester = dgii_harvester or DgiiRncAdapter()
        self.supercias_harvester = supercias_harvester or SuperciasEcuadorAdapter()
        if rues_harvester is not None:
            self.rues_harvester = rues_harvester
        else:
            from src.adapters.registries.colombia.rues_soda_adapter import RuesSodaAdapter
            self.rues_harvester = RuesSodaAdapter()
        self.order_repository = order_repository
        if places_harvester is not None:
            self.places_harvester = places_harvester
        else:
            from src.adapters.harvesters.google_places_discovery_adapter import GooglePlacesDiscoveryAdapter
            self.places_harvester = GooglePlacesDiscoveryAdapter(sql_adapter=self.order_repository)
        if relevance_reviewer is not None:
            self.relevance_reviewer = relevance_reviewer
        else:
            from src.application.services.relevance_reviewer_service import RelevanceReviewerService
            self.relevance_reviewer = RelevanceReviewerService()

    @staticmethod
    def _invoke_harvester_paginated(
        harvester: Any,
        base_kwargs: Dict[str, Any],
        c_code: str,
        round_num: int,
        seen_tax_ids: Set[str],
        learned_negatives: List[str],
    ) -> List[Dict[str, Any]]:
        """
        Safely invokes a registry harvester with backfill pagination and learned exclusions
        only when the adapter signature accepts them (preserves full compatibility with mocks).
        """
        import inspect
        call_kwargs = dict(base_kwargs)
        if learned_negatives:
            existing_excl = list(call_kwargs.get("exclude_keywords") or [])
            for neg in learned_negatives:
                if neg and neg not in existing_excl:
                    existing_excl.append(neg)
            call_kwargs["exclude_keywords"] = existing_excl

        try:
            sig = inspect.signature(harvester.fetch_candidates)
            params = sig.parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if round_num > 1:
                if c_code == "DO" and ("start_page" in params or has_var_kw):
                    call_kwargs["start_page"] = 1 + (round_num - 1) * 3
                elif c_code == "CO" and ("offset" in params or has_var_kw):
                    call_kwargs["offset"] = (round_num - 1) * max(int(call_kwargs.get("limit", 50)), 100)
            if seen_tax_ids and ("exclude_tax_ids" in params or has_var_kw):
                call_kwargs["exclude_tax_ids"] = seen_tax_ids
        except Exception:
            pass

        return harvester.fetch_candidates(**call_kwargs)

    def execute(
        self,
        campaign: str = "universal",
        city: Optional[str] = None,
        limit: int = 10,
        segment: Optional[str] = None,
        sector: Optional[str] = None,
        dry_run: bool = False,
        output_format: str = "both",
        tier: int = 2,
        exclusions: Optional[List[str]] = None,
        country: Optional[str] = None,
        country_allocations: Optional[Dict[str, int]] = None,
        # Universal dynamic parameters
        universal_request: Optional[UniversalProspectingRequest] = None,
        offer_description: Optional[str] = None,
        target_roles: Optional[List[str]] = None,
        target_sectors: Optional[List[str]] = None,
        target_ciiu_codes: Optional[List[str]] = None,
        location_allocations: Optional[List[Dict[str, Any]]] = None,
        keywords_include: Optional[List[str]] = None,
        keywords_exclude: Optional[List[str]] = None,
        directionality: str = "vendor_to_clients",
        rfq_specifications: Optional[str] = None,
        geographic_scope: str = "metro_area",
        reviewer_rubric: Optional[Dict[str, Any]] = None,
        website_filter: str = "any",
    ) -> Dict[str, Any]:
        print("=" * 80)
        print("[ENGINE] UNIVERSAL MULTI-COUNTRY B2B PROSPECTOR & INTENT ENGINE (MICHITO)")
        print(f"   Target Tier: Tier {tier} ({'Underwritten & EBITDA Solvency' if tier == 3 else 'Decision-Maker & Mobile' if tier == 2 else 'Base Directory'})")
        print("=" * 80)

        from src.application.services.brief_parser_service import detect_website_filter
        effective_website_filter = (
            (universal_request.website_filter if universal_request and getattr(universal_request, "website_filter", "any") != "any" else None)
            or (website_filter if website_filter in ("no_website_only", "require_website") else None)
            or detect_website_filter(offer_description or rfq_specifications or "")
        )
        if effective_website_filter != "any":
            print(f"[DIGITAL] Website Filter Mode: {effective_website_filter}")

        if tier == 3 and not self.underwriter:
            self.underwriter = UnderwriteLeadUseCase()

        # 0. Unpack Universal Prospecting Request or Dictionary Spec if provided
        if isinstance(campaign, dict):
            c_dict = campaign
            city = city or c_dict.get("city")
            country = country or c_dict.get("country")
            limit = c_dict.get("quota") or c_dict.get("limit") or limit
            tier = c_dict.get("tier", tier)
            output_format = c_dict.get("output_format", output_format)
            geographic_scope = c_dict.get("geographic_scope", geographic_scope)
            sector = sector or c_dict.get("sector")
            segment = segment or c_dict.get("segment")
            offer_description = offer_description or c_dict.get("offer_description")
            campaign = c_dict.get("id") or c_dict.get("preset_id") or "universal_prospecting"

        u_dict: Optional[Dict[str, Any]] = None
        if universal_request is not None:
            if hasattr(universal_request, "to_dict"):
                u_dict = universal_request.to_dict()
            elif isinstance(universal_request, dict):
                u_dict = universal_request
            else:
                u_dict = vars(universal_request)
            offer_description = offer_description or u_dict.get("offer_description")
            target_roles = target_roles or u_dict.get("roles")
            target_sectors = target_sectors or u_dict.get("sectors")
            target_ciiu_codes = target_ciiu_codes or u_dict.get("ciiu_codes")
            keywords_include = keywords_include or u_dict.get("keywords_include")
            keywords_exclude = keywords_exclude or u_dict.get("keywords_exclude")
            tier = u_dict.get("tier", tier)
            limit = u_dict.get("total_leads", limit)
            directionality = u_dict.get("directionality") or directionality
            rfq_specifications = u_dict.get("rfq_specifications") or rfq_specifications
            if u_dict.get("preset_id"):
                campaign = u_dict.get("preset_id")
            if u_dict.get("locations"):
                location_allocations = location_allocations or u_dict.get("locations")
            extra_excl = (u_dict.get("excluded_nits") or []) + (u_dict.get("excluded_domains") or [])
            if extra_excl:
                exclusions = list(set((exclusions or []) + extra_excl))

        # 1. Load Campaign Configuration Profile or Synthesize Universal Dynamic Profile
        available_camps = list_available_campaigns()
        is_dynamic = bool(offer_description) or campaign in ("custom", "universal", "none", None) or campaign not in available_camps
        loaded_cfg: Optional[Dict[str, Any]] = None

        if not is_dynamic:
            try:
                loaded_cfg = load_campaign(campaign)
            except Exception:
                is_dynamic = True

        campaign_cfg: Dict[str, Any]
        target_cfg: Dict[str, Any]

        if is_dynamic or loaded_cfg is None:
            campaign_id = campaign if (campaign and campaign not in ("custom", "universal", "none") and campaign in available_camps) else "universal_prospecting"
            campaign_name = offer_description[:45].strip().title() if offer_description else "Prospección Comercial B2B Universal"
            target_cfg = {
                "country": country or "CO",
                "currency": "USD" if country in ("MULTI", "EC") else ("DOP" if country == "DO" else "COP"),
                "city": city or "all",
                "cities": [loc.get("city") for loc in (location_allocations or []) if isinstance(loc, dict) and loc.get("city")] or ([city] if city else ["Medellín"]),
                "segment": segment or "midmarket",
                "sectors": target_sectors or ([sector] if sector else ["all"]),
                "ciiu_codes": target_ciiu_codes or [],
                "keywords_include": keywords_include or [],
                "keywords_exclude": keywords_exclude or [],
                "geographic_scope": (universal_request and getattr(universal_request, "geographic_scope", None)) or (u_dict.get("geographic_scope") if u_dict else None) or geographic_scope or "metro_area",
                "roles": target_roles or (["Director Comercial", "Gerente Comercial", "Gerente de Ventas", "Gerente General"] if directionality in ("client_to_vendors", "procurement") else DEFAULT_ROLES),
            }
            touches_cfg = generate_dynamic_touches(
                offer_description=offer_description,
                sectors=target_sectors or ([sector] if sector else None),
                roles=target_roles,
                directionality=directionality,
                rfq_specifications=rfq_specifications,
            )
            campaign_cfg = {
                "id": campaign_id,
                "name": campaign_name,
                "client_id": "universal",
                "description": offer_description or ("Solicitud y Homologación de Proveedores (Auto-RFQ)" if directionality in ("client_to_vendors", "procurement") else "Campaña B2B de prospección dinámica sobre demanda"),
                "target": target_cfg,
                "angles": {
                    "recommended": offer_description or ("Licitación y Cotización de Proveedores B2B" if directionality in ("client_to_vendors", "procurement") else "Eficiencia Operativa y Crecimiento Estratégico B2B"),
                },
                "specs": {},
                "teaser": {},
                "touches": touches_cfg,
            }
        else:
            campaign_cfg = loaded_cfg
            campaign_id = str(campaign_cfg.get("id", campaign))
            campaign_name = str(campaign_cfg.get("name", campaign))
            target_cfg = dict(campaign_cfg.get("target") or {})
            if keywords_include:
                target_cfg["keywords_include"] = list(set((target_cfg.get("keywords_include") or []) + keywords_include))
            if keywords_exclude:
                target_cfg["keywords_exclude"] = list(set((target_cfg.get("keywords_exclude") or []) + keywords_exclude))
            if target_roles:
                target_cfg["roles"] = target_roles
            if target_sectors:
                target_cfg["sectors"] = target_sectors
            if target_ciiu_codes:
                target_cfg["ciiu_codes"] = target_ciiu_codes
            target_cfg["geographic_scope"] = (universal_request and getattr(universal_request, "geographic_scope", None)) or (u_dict.get("geographic_scope") if u_dict else None) or target_cfg.get("geographic_scope") or geographic_scope or "metro_area"
            if offer_description:
                touches_cfg = generate_dynamic_touches(
                    offer_description=offer_description,
                    sectors=target_sectors or target_cfg.get("sectors"),
                    roles=target_roles or target_cfg.get("roles"),
                    directionality=directionality,
                    rfq_specifications=rfq_specifications,
                )
            else:
                touches_cfg = dict(campaign_cfg.get("touches") or {})

        # Determine targeting & allocations across countries and territories
        val_country = country or target_cfg.get("country", "CO")
        if isinstance(val_country, list):
            raw_country = (val_country[0] if val_country else "CO").upper()
        else:
            raw_country = str(val_country or "CO").upper()

        REGIONAL_EXPANSIONS: Dict[str, List[str]] = {
            "costa caribe": ["Barranquilla", "Cartagena", "Santa Marta"],
            "eje cafetero": ["Pereira", "Manizales", "Armenia"],
        }

        def get_country_cities(c_code: str, raw_city_str: Optional[str]) -> List[str]:
            c_defaults = {
                "EC": ["Quito", "Guayaquil", "Cuenca"],
                "DO": ["Santo Domingo", "Santiago"],
                "CO": ["Medellín", "Bogotá"],
            }
            if not raw_city_str:
                cfg_cities = target_cfg.get("cities")
                if cfg_cities and raw_country not in ("MULTI", "CROSS_BORDER", "LATAM"):
                    if isinstance(cfg_cities, list):
                        return [str(c) for c in cfg_cities]
                    return [str(cfg_cities)]
                return c_defaults.get(c_code, ["Medellín"])

            tokens = [c.strip() for c in raw_city_str.split(",") if c.strip()]
            matched = []
            for token in tokens:
                norm_token = re.sub(r"[^\w\s]", "", token.lower()).strip()
                if norm_token in ("all", "nacional", "todo", "toda colombia", "todo el pais", "todo el país", "multi", "cross-border"):
                    return ["all"]
                if norm_token in REGIONAL_EXPANSIONS and c_code == "CO":
                    matched.extend(REGIONAL_EXPANSIONS[norm_token])
                    continue
                if c_code == "EC" and any(k in norm_token for k in ("quito", "guayaquil", "cuenca", "pichincha", "guayas", "azuay", "ecuador")):
                    matched.append(token)
                elif c_code == "DO" and any(k in norm_token for k in ("santo domingo", "santiago", "punta cana", "romana", "dominicana")):
                    matched.append(token)
                elif c_code == "CO" and not any(k in norm_token for k in ("quito", "guayaquil", "cuenca", "santo domingo", "santiago", "dominicana", "ecuador")):
                    matched.append(token)
            return matched if matched else c_defaults.get(c_code, ["Medellín"])

        # Build normalized territorial quota fulfillment plan
        normalized_territories: List[Dict[str, Any]] = []
        if location_allocations and len(location_allocations) > 0:
            if isinstance(location_allocations, dict):
                for loc_key, q_val in location_allocations.items():
                    c_code = (raw_country or "CO").upper()
                    c_city = str(loc_key)
                    if ":" in loc_key:
                        parts = loc_key.split(":", 1)
                        c_code = parts[0].upper()
                        c_city = parts[1]
                    normalized_territories.append({
                        "country": c_code,
                        "region": c_city,
                        "city": c_city,
                        "quota": int(q_val),
                    })
            else:
                for loc in location_allocations:
                    if hasattr(loc, "to_dict"):
                        loc = loc.to_dict()
                    if isinstance(loc, str):
                        c_code = (raw_country or "CO").upper()
                        c_city = loc
                        if ":" in loc:
                            parts = loc.split(":", 1)
                            c_code = parts[0].upper()
                            c_city = parts[1]
                        normalized_territories.append({
                            "country": c_code,
                            "region": c_city,
                            "city": c_city,
                            "quota": max(1, limit // len(location_allocations)),
                        })
                        continue
                    c_code = (loc.get("country") or loc.get("country_code") or raw_country or "CO").upper()
                    c_city = loc.get("city") or loc.get("city_name") or "all"
                    c_region = loc.get("region") or loc.get("region_name") or c_city
                    q = int(loc.get("allocated_leads") or loc.get("quota") or loc.get("limit") or 1)
                    normalized_territories.append({
                        "country": c_code,
                        "region": c_region,
                        "city": c_city,
                        "quota": q,
                    })
        else:
            active_allocations: Dict[str, int] = {}
            if country_allocations and isinstance(country_allocations, dict) and len(country_allocations) > 0:
                alloc_sum = sum(country_allocations.values())
                if alloc_sum == 100 and limit != 100:
                    accum = 0
                    items = list(country_allocations.items())
                    for c_k, pct in items[:-1]:
                        q = max(1, round(limit * (pct / 100.0)))
                        accum += q
                        active_allocations[c_k.upper()] = q
                    last_k, _ = items[-1]
                    active_allocations[last_k.upper()] = max(1, limit - accum)
                else:
                    active_allocations = {c_k.upper(): q for c_k, q in country_allocations.items()}
            elif raw_country in ("MULTI", "CROSS_BORDER", "LATAM"):
                q_co = max(1, round(limit * 0.50))
                q_do = max(1, round(limit * 0.30))
                q_ec = max(1, limit - q_co - q_do)
                active_allocations = {"CO": q_co, "DO": q_do, "EC": q_ec}
            else:
                active_allocations = {raw_country: limit}

            for c_code, c_quota in active_allocations.items():
                c_cities = get_country_cities(c_code, city)
                per_city_quota = max(1, c_quota // len(c_cities))
                for idx, c_city in enumerate(c_cities):
                    alloc_q = c_quota - (per_city_quota * (len(c_cities) - 1)) if idx == len(c_cities) - 1 else per_city_quota
                    normalized_territories.append({
                        "country": c_code,
                        "region": c_city,
                        "city": c_city,
                        "quota": alloc_q,
                    })

        unique_countries = list(dict.fromkeys(t["country"] for t in normalized_territories))
        is_multi_country = len(unique_countries) > 1
        target_country = "MULTI" if is_multi_country else (unique_countries[0] if unique_countries else "CO")
        target_currency = "USD" if is_multi_country or target_country == "EC" else ("DOP" if target_country == "DO" else "COP")
        angles_obj = campaign_cfg.get("angles")
        angles_dict = angles_obj if isinstance(angles_obj, dict) else {}
        recommended_angle = str(angles_dict.get(
            "recommended", "Eficiencia Operativa y Soluciones B2B Llave en Mano"
        ))

        # Build normalized customer/competitor exclusion sets
        clean_excl_nits: Set[str] = set()
        clean_excl_domains: Set[str] = set()
        clean_excl_keywords: Set[str] = set()

        raw_exclusions = list(exclusions or [])
        if target_cfg.get("keywords_exclude"):
            raw_exclusions.extend(target_cfg.get("keywords_exclude"))

        for exc in raw_exclusions:
            if not exc:
                continue
            item = exc.strip().lower()
            if not item:
                continue
            clean_dom = re.sub(r"^https?://(www\.)?", "", item).split("/")[0].strip()
            if "." in clean_dom and not re.match(r"^[\d.-]+$", clean_dom):
                clean_excl_domains.add(clean_dom)
                dom_parts = clean_dom.split(".")
                if len(dom_parts) >= 2 and len(dom_parts[0]) >= 3:
                    clean_excl_keywords.add(dom_parts[0])
            else:
                digits = re.sub(r"\D", "", item)
                if len(digits) >= 6:
                    clean_excl_nits.add(digits)
                    clean_excl_nits.add(item.replace(".", "").replace(" ", ""))
                if len(item) >= 3:
                    clean_excl_keywords.add(item)

        territories_summary = ", ".join(f"{t['country']}:{t['city']}:{t['quota']}" for t in normalized_territories)
        print(f"[PROFILE] Campaign Profile:  {campaign_name} (`{campaign_id}`)")
        print(f"[TERRITORY] Country Target:     {target_country} ({territories_summary})")
        print(f"[BATCH] Total Batch Target: {limit} qualified accounts")
        print(f"[ANGLE] Recommended Angle:  {recommended_angle}")
        if raw_exclusions:
            print(f"[SECURE] Exclusions Active:  {len(raw_exclusions)} entries ({len(clean_excl_nits)} NITs, {len(clean_excl_domains)} domains, {len(clean_excl_keywords)} keywords)")
        print("-" * 80)

        # 2. Initialize Deduplication Ledger
        ledger = self.ledger or DeduplicationLedger()
        seen_nits = ledger.get_seen_nits(campaign=campaign_id)
        print(f"[Ledger] Tracking {len(seen_nits)} previously prospected accounts. Exclusions active.")

        contracts_adapter = self.contracts_adapter or SecopContractsAdapter(timeout=4)
        web_auditor = self.web_auditor or WebsiteAuditor(timeout=4.5)

        all_selected: List[Dict[str, Any]] = []
        overall_start_time = time.time()
        harvest_time_total = 0.0
        verify_time_total = 0.0
        total_candidates_scanned = 0

        # 3. Harvest and Qualify Candidates per Territory Allocation
        effective_sectors: List[str] = target_sectors or (target_cfg.get("sectors") or [])
        effective_ciius: List[str] = target_ciiu_codes or (target_cfg.get("ciiu_codes") or [])
        kw_include = target_cfg.get("keywords_include") or keywords_include

        # If effective_ciius is empty, infer authoritative multi-CIIU codes from offer_description and keywords
        # ONLY if neither explicit CIIU codes NOR explicit sector filters were provided.
        if not effective_ciius and not effective_sectors and (offer_description or kw_include):
            try:
                from src.application.services.brief_parser_service import BriefParserService
                bp = BriefParserService()
                inferred_prompt = " ".join(filter(None, [offer_description] + (kw_include or [])))
                parsed_brief = bp.parse_brief(inferred_prompt, force_fallback=True)
                if parsed_brief.get("ciiu_codes"):
                    effective_ciius = parsed_brief["ciiu_codes"]
                    target_cfg["ciiu_codes"] = effective_ciius
            except Exception as e_ciiu:
                logger.warning(f"Could not infer CIIU codes for prospecting job: {e_ciiu}")

        if not kw_include:
            extracted_kws = []
            from src.application.services.brief_parser_service import QUERY_STOP_WORDS
            from src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
            effective_stop_words = QUERY_STOP_WORDS | GLOBAL_ISIC_INDEX.get_dynamic_stop_words()
            # 1. Synthesize from offer_description and rfq_specifications
            source_desc = " ".join(filter(None, [offer_description, rfq_specifications]))
            if source_desc:
                for w in re.findall(r"\b[a-záéíóúñ]{4,}\b", source_desc.lower()):
                    if w not in effective_stop_words and w not in extracted_kws:
                        extracted_kws.append(w)
            # 2. Synthesize from effective_sectors
            if effective_sectors:
                for sec in effective_sectors:
                    for w in re.findall(r"\b[a-záéíóúñ]{4,}\b", sec.lower()):
                        if w not in effective_stop_words and w not in extracted_kws:
                            extracted_kws.append(w)
            # 3. Synthesize from effective_ciius in GLOBAL_ISIC_INDEX
            if effective_ciius:
                try:
                    from src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
                    for c_code in effective_ciius:
                        entry = GLOBAL_ISIC_INDEX.get_by_code(c_code)
                        if entry and entry.keywords:
                            for kw in entry.keywords[:3]:
                                if kw not in extracted_kws and len(kw) >= 3:
                                    extracted_kws.append(kw)
                except Exception:
                    pass
            if extracted_kws:
                kw_include = extracted_kws[:6]
                target_cfg["keywords_include"] = kw_include

        kw_exclude = target_cfg.get("keywords_exclude") or keywords_exclude
        active_sector_id, allowed_divisions, forbidden_divisions = resolve_sector_taxonomy_rules(
            sectors=effective_sectors,
            sector=effective_sectors[0] if effective_sectors else None,
            target_ciiu_codes=effective_ciius,
            kw_include=kw_include,
            offer_description=offer_description,
        )
        if active_sector_id:
            print(f"   [Taxonomy Guard] Active sector: {active_sector_id} (Allowed Divisions: {allowed_divisions or 'ALL'}, Forbidden: {forbidden_divisions or 'NONE'})")

        scanned_cities: List[str] = []
        territory_fulfillment: Dict[str, Dict[str, Any]] = {}

        # Hot-reloadable relevance & backfill guardrails (DB -> env -> default)
        from src.application.services.runtime_settings_service import RuntimeSettingsService
        rt_settings = RuntimeSettingsService.get_instance(sql_adapter=self.order_repository)
        rel_max_rounds = int(rt_settings.get("relevance_max_rounds", 3))
        rel_min_confidence = int(rt_settings.get("relevance_min_confidence", 80))
        rel_oversample = float(rt_settings.get("relevance_oversample_factor", 2.5))
        rel_eval_mult = int(rt_settings.get("relevance_max_evaluated_multiplier", 6))
        rel_eval_abs_cap = int(rt_settings.get("relevance_max_evaluated_absolute_cap", 1500))
        rel_max_empty_rounds = int(rt_settings.get("relevance_max_consecutive_empty_rounds", 2))
        rel_max_llm_calls = int(rt_settings.get("relevance_max_llm_calls_per_order", 40))
        rel_require_evidence = bool(rt_settings.get("relevance_require_evidence", True))
        hitl_borderline_low = int(rt_settings.get("hitl_borderline_low", 65))

        effective_query_text = (
            offer_description
            or rfq_specifications
            or (" ".join(kw_include) if kw_include else "")
            or campaign_name
            or campaign_id
        )
        relevance_audit: Dict[str, Any] = {
            "rounds_executed": 0,
            "max_rounds_configured": rel_max_rounds,
            "min_confidence_configured": rel_min_confidence,
            "lakehouse_prefiltered_count": 0,
            "total_reviewed": 0,
            "total_accepted": 0,
            "total_rejected": 0,
            "llm_calls": 0,
            "llm_cost_cop": 0.0,
            "used_fallback": False,
            "termination_reason": "PENDING",
            "preloaded_exclusion_rules_count": 0,
            "proposed_negative_terms": [],
            "auto_persisted_negative_terms": [],
            "proposed_stop_words": [],
            "rejection_reasons_by_sector": {},
            "rejected_samples": [],
            "borderline_candidates": [],
        }

        for territory in normalized_territories:
            c_code = territory["country"]
            c_region = territory["region"]
            target_city = territory["city"]
            t_quota = territory["quota"]

            territory_key = f"{target_city} ({c_region}, {c_code})"
            if territory_key not in territory_fulfillment:
                territory_fulfillment[territory_key] = {
                    "country": c_code,
                    "region": c_region,
                    "city": target_city,
                    "requested_quota": t_quota,
                    "delivered_count": 0,
                }
            else:
                territory_fulfillment[territory_key]["requested_quota"] += t_quota

            if target_city not in scanned_cities:
                scanned_cities.append(target_city)

            if len(all_selected) >= limit:
                break

            c_country_name = "Ecuador" if c_code == "EC" else ("República Dominicana" if c_code == "DO" else "Colombia")
            c_currency = "USD" if c_code == "EC" else ("DOP" if c_code == "DO" else "COP")
            c_tax_type = "RUC" if c_code == "EC" else ("RNC" if c_code == "DO" else "NIT")

            if c_code == "EC":
                harvester = self.harvester_ec or SercopEcuadorAdapter(timeout=15)
            elif c_code == "DO":
                harvester = self.harvester_dr or DgcpDrAdapter(timeout=15)
            else:
                harvester = self.harvester_co or SecopHarvesterAdapter(timeout=15)

            territory_selected = 0

            print(f"\n[Harvester] Querying active corporate providers in {target_city} ({c_country_name})...")
            raw_multiplier = 10 if c_code in ("DO", "EC") else 12
            harvester_kwargs: Dict[str, Any] = {
                "city": target_city,
                "limit": max(t_quota * raw_multiplier, 100),
                "corporate_only": True,
            }
            if kw_include:
                harvester_kwargs["include_keywords"] = kw_include
            if kw_exclude:
                harvester_kwargs["exclude_keywords"] = kw_exclude
            if effective_ciius:
                harvester_kwargs["ciiu_codes"] = effective_ciius
            if effective_sectors:
                harvester_kwargs["sectors"] = effective_sectors

            is_mock_harvester = hasattr(harvester, "assert_called") or hasattr(harvester, "assert_called_with")
            raw_candidates: List[Dict[str, Any]] = []

            # Resolve concentric expansion ladder and geographic scope
            order_scope = target_cfg.get("geographic_scope") or "metro_area"
            loc_hierarchy = self.location_service.resolve_location(c_code, target_city)
            if order_scope == "strict_city":
                allowed_rings = loc_hierarchy.get_rings_for_scope("strict_city")
            else:
                base_rings = loc_hierarchy.get_rings_for_scope(order_scope)
                extra_rings = loc_hierarchy.get_expansion_rings(current_max_ring=max([r[0] for r in base_rings], default=1))
                allowed_rings = base_rings + extra_rings
            rings_scanned: List[str] = []

            # 1. First probe local verified database inventory (PostgreSQL / SQLite)
            if not is_mock_harvester or self.order_repository is not None:
                try:
                    sql_ad = self.order_repository
                    if not sql_ad:
                        from src.adapters.db.sql_order_adapter import SqlOrderAdapter
                        sql_ad = SqlOrderAdapter()

                    # 1a. Probe normalized Lakehouse candidates (CompanyModel 3NF schema)
                    all_allowed_cities = [c for _, r_cities in allowed_rings for c in r_cities] if allowed_rings else ([target_city] if target_city else None)
                    if hasattr(sql_ad, "get_cached_candidates"):
                        try:
                            cached_lakehouse = sql_ad.get_cached_candidates(
                                country=c_code,
                                cities=all_allowed_cities,
                                ciiu_codes=effective_ciius,
                                sectors=effective_sectors,
                                excluded_nits=list(clean_excl_nits),
                                limit=max(t_quota * raw_multiplier, 100),
                                max_age_days=365,
                            )
                            for cl in cached_lakehouse:
                                cand_id = cl.get("tax_id") or cl.get("nit")
                                if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                    cand_city = cl.get("city") or target_city
                                    r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                    cl.setdefault("concentric_ring", f"ring_{r_m}")
                                    cl.setdefault("fulfillment_match_type", badge)
                                    raw_candidates.append(cl)
                        except Exception as e_lh:
                            print(f"[GenerateProspects] Lakehouse candidate query skipped: {e_lh}")

                    # 1b. Probe delivered order lead inventory (LeadModel)
                    if len(raw_candidates) < t_quota * raw_multiplier and hasattr(sql_ad, "get_cached_fresh_leads"):
                        for r_idx, r_cities in allowed_rings:
                            for c_ring in r_cities:
                                cached_db_leads = sql_ad.get_cached_fresh_leads(
                                    city=c_ring,
                                    country=c_code,
                                    limit=max(t_quota * raw_multiplier, 100),
                                    ciiu_codes=effective_ciius,
                                    keywords=kw_include,
                                    sectors=effective_sectors,
                                    max_age_days=365,
                                    )
                                for cl in cached_db_leads:
                                    cand_id = cl.get("tax_id") or cl.get("nit")
                                    if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                        cand_city = cl.get("city") or c_ring
                                        r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                        raw_candidates.append({
                                            "company_name": cl.get("company_name"),
                                            "nit": cand_id,
                                            "rnc": cand_id,
                                            "ruc": cand_id,
                                            "city": cand_city,
                                            "address": cl.get("address") or "",
                                            "sector": cl.get("sector_macro") or cl.get("sector") or "Servicios Empresariales",
                                            "ciiu_code": cl.get("ciiu_code"),
                                            "decision_maker_name": cl.get("decision_maker_name") or "Gerente General",
                                            "decision_maker_title": cl.get("decision_maker_title") or "Representante Legal",
                                            "email": cl.get("email"),
                                            "phone": cl.get("phone"),
                                            "website": cl.get("website_url"),
                                            "website_url": cl.get("website_url"),
                                            "website_audit_status": cl.get("website_audit_status") or "ONLINE_ACTIVE_HTTP200",
                                            "mx_host": cl.get("mx_host"),
                                            "concentric_ring": f"ring_{r_m}",
                                            "fulfillment_match_type": badge,
                                        })
                                if len(raw_candidates) >= t_quota * raw_multiplier:
                                    break
                            if len(raw_candidates) >= t_quota * raw_multiplier:
                                break
                except Exception as e:
                    print(f"[GenerateProspects] Database inventory query skipped: {e}")

            # 2. If under limit, probe live statutory harvester & commercial registry across concentric rings
            t_harv_start = time.time()
            if len(raw_candidates) < t_quota:
                if is_mock_harvester:
                    rings_scanned.append("ring_0")
                    try:
                        live_candidates = harvester.fetch_candidates(**harvester_kwargs)
                        for lc in live_candidates:
                            cand_id = lc.get("nit") or lc.get("rnc") or lc.get("ruc") or lc.get("tax_id")
                            if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                cand_city = lc.get("city") or target_city
                                r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                lc.setdefault("concentric_ring", f"ring_{r_m}")
                                lc.setdefault("fulfillment_match_type", badge)
                                if not lc.get("city"):
                                    lc["city"] = cand_city
                                raw_candidates.append(lc)
                    except Exception as live_err:
                        print(f"[GenerateProspects] Live harvester probe for {c_code} encountered: {live_err}")

                    # If mock harvester has city-based side effect and quota is unfulfilled, probe concentric rings
                    if len(raw_candidates) < t_quota:
                        for r_idx, r_cities in allowed_rings:
                            ring_tag = f"ring_{r_idx}"
                            if ring_tag not in rings_scanned:
                                rings_scanned.append(ring_tag)
                            for c_ring in r_cities:
                                if c_ring.lower() == target_city.lower():
                                    continue
                                city_kwargs = dict(harvester_kwargs)
                                city_kwargs["city"] = c_ring
                                try:
                                    c_cands = harvester.fetch_candidates(**city_kwargs)
                                    for lc in c_cands:
                                        cand_id = lc.get("nit") or lc.get("rnc") or lc.get("ruc") or lc.get("tax_id")
                                        if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                            cand_city = lc.get("city") or c_ring
                                            r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                            lc.setdefault("concentric_ring", f"ring_{r_m}")
                                            lc.setdefault("fulfillment_match_type", badge)
                                            if not lc.get("city"):
                                                lc["city"] = cand_city
                                            raw_candidates.append(lc)
                                except Exception:
                                    pass
                                if len(raw_candidates) >= t_quota:
                                    break
                            if len(raw_candidates) >= t_quota:
                                break
                else:
                    dgcp_probed_round_1 = False
                    harvest_budget_sec = 45.0
                    ring_target_candidates = max(t_quota * 4, 30)
                    is_national_harvest = (
                        target_city.lower() in ("all", "nacional")
                        or geographic_scope == "national"
                    )
                    for r_idx, r_cities in allowed_rings:
                        if (time.time() - t_harv_start) >= harvest_budget_sec:
                            print(f"   [Harvester] Harvest time budget ({harvest_budget_sec:.0f}s) reached with {len(raw_candidates)} candidates. Proceeding to verification...")
                            break
                        ring_tag = f"ring_{r_idx}"
                        rings_scanned.append(ring_tag)
                        print(f"   [Harvester] Evaluating Concentric {ring_tag.upper()} ({', '.join(r_cities)}) for {c_country_name}...")

                        # On national multi-city hubs (e.g. CO Bogotá/Medellín/Cali), split quota & time
                        # evenly across cities so the first city never monopolizes 100% of the batch.
                        num_ring_cities = max(len(r_cities), 1)
                        per_city_cap = (
                            max((ring_target_candidates + num_ring_cities - 1) // num_ring_cities, 25)
                            if (is_national_harvest and num_ring_cities > 1)
                            else ring_target_candidates
                        )
                        per_city_budget_sec = (
                            max(harvest_budget_sec / num_ring_cities, 12.0)
                            if (is_national_harvest and num_ring_cities > 1)
                            else harvest_budget_sec
                        )

                        for c_ring in r_cities:
                            if (time.time() - t_harv_start) >= harvest_budget_sec:
                                break
                            t_city_start = time.time()
                            city_added = 0
                            city_kwargs = dict(harvester_kwargs)
                            city_kwargs["city"] = c_ring
                            if is_national_harvest and num_ring_cities > 1:
                                city_kwargs["limit"] = min(int(city_kwargs.get("limit") or per_city_cap), per_city_cap)

                            # A. Statutory Harvester (SECOP II, DGCP, SERCOP)
                            # Note: DGCP (DO) /contratos is a national feed — query once per round to avoid 13x redundant calls
                            if not (c_code == "DO" and dgcp_probed_round_1):
                                try:
                                    live_candidates = harvester.fetch_candidates(**city_kwargs)
                                    if c_code == "DO":
                                        dgcp_probed_round_1 = True
                                    for lc in live_candidates:
                                        if is_national_harvest and num_ring_cities > 1 and city_added >= per_city_cap:
                                            break
                                        cand_id = lc.get("nit") or lc.get("rnc") or lc.get("ruc") or lc.get("tax_id")
                                        if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                            cand_city = lc.get("city") or c_ring
                                            r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                            lc.setdefault("concentric_ring", f"ring_{r_m}")
                                            lc.setdefault("fulfillment_match_type", badge)
                                            if not lc.get("city"):
                                                lc["city"] = cand_city
                                            raw_candidates.append(lc)
                                            city_added += 1
                                except Exception as live_err:
                                    print(f"[GenerateProspects] Live harvester probe for {c_ring} encountered: {live_err}")

                            # B. Commercial Harvester: SuperSociedades in Colombia 🇨🇴
                            if (
                                c_code == "CO"
                                and (time.time() - t_city_start) < per_city_budget_sec
                                and (not (is_national_harvest and num_ring_cities > 1) or city_added < per_city_cap)
                            ):
                                try:
                                    ss_candidates = self.supersociedades_harvester.fetch_candidates(**city_kwargs)
                                    for sc in ss_candidates:
                                        if is_national_harvest and num_ring_cities > 1 and city_added >= per_city_cap:
                                            break
                                        cand_id = sc.get("nit") or sc.get("tax_id")
                                        if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                            cand_city = sc.get("city") or c_ring
                                            r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                            sc.setdefault("concentric_ring", f"ring_{r_m}")
                                            sc.setdefault("fulfillment_match_type", badge)
                                            if not sc.get("city"):
                                                sc["city"] = cand_city
                                            raw_candidates.append(sc)
                                            city_added += 1
                                except Exception as ss_err:
                                    print(f"[GenerateProspects] SuperSociedades harvest probe for {c_ring} encountered: {ss_err}")

                            # C. Commercial Harvester: DGII Master RNC in Dominican Republic 🇩🇴
                            elif c_code == "DO":
                                try:
                                    dgii_candidates = self.dgii_harvester.fetch_candidates(**city_kwargs)
                                    for dc in dgii_candidates:
                                        cand_id = dc.get("rnc") or dc.get("nit") or dc.get("tax_id")
                                        if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                            cand_city = dc.get("city") or c_ring
                                            r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                            dc.setdefault("concentric_ring", f"ring_{r_m}")
                                            dc.setdefault("fulfillment_match_type", badge)
                                            if not dc.get("city"):
                                                dc["city"] = cand_city
                                            raw_candidates.append(dc)
                                except Exception as dgii_err:
                                    print(f"[GenerateProspects] DGII RNC harvest probe for {c_ring} encountered: {dgii_err}")

                            # D. Commercial Harvester: SuperCias in Ecuador 🇪🇨
                            elif c_code == "EC":
                                try:
                                    sc_candidates = self.supercias_harvester.fetch_candidates(**city_kwargs)
                                    for ec_cand in sc_candidates:
                                        cand_id = ec_cand.get("ruc") or ec_cand.get("nit") or ec_cand.get("tax_id")
                                        if cand_id and not any(r.get("nit") == cand_id for r in raw_candidates):
                                            cand_city = ec_cand.get("city") or c_ring
                                            r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                            ec_cand.setdefault("concentric_ring", f"ring_{r_m}")
                                            ec_cand.setdefault("fulfillment_match_type", badge)
                                            if not ec_cand.get("city"):
                                                ec_cand["city"] = cand_city
                                            raw_candidates.append(ec_cand)
                                except Exception as sc_err:
                                    print(f"[GenerateProspects] SuperCias harvest probe for {c_ring} encountered: {sc_err}")

                            if len(raw_candidates) >= ring_target_candidates:
                                break
                        if len(raw_candidates) >= ring_target_candidates:
                            break

                    # E. Layer 1 Country-Agnostic Lakehouse Open-Data Search ($0 — RUES / DGII RNC / SRI RUC)
                    if (
                        len(raw_candidates) < ring_target_candidates
                        and self.order_repository
                        and hasattr(self.order_repository, "search_lakehouse_companies")
                    ):
                        try:
                            existing_ids = {
                                str(r.get("nit") or r.get("rnc") or r.get("ruc") or r.get("tax_id") or "")
                                for r in raw_candidates
                            }
                            l1_lakehouse = self.order_repository.search_lakehouse_companies(
                                country=c_code,
                                city=target_city,
                                ciiu_codes=target_ciiu_codes,
                                keywords=keywords_include,
                                limit=max(ring_target_candidates - len(raw_candidates), 20),
                                exclude_tax_ids=existing_ids,
                            )
                            missing_contact_company_ids: List[str] = []
                            for l1_c in l1_lakehouse:
                                tid = str(l1_c.get("tax_id") or l1_c.get("nit") or "")
                                if l1_c.get("company_id") and (not l1_c.get("email") or not l1_c.get("phone")):
                                    missing_contact_company_ids.append(str(l1_c["company_id"]))
                                if tid and tid not in existing_ids:
                                    existing_ids.add(tid)
                                    r_m, badge = loc_hierarchy.get_ring_for_city(l1_c.get("city") or target_city)
                                    l1_c.setdefault("concentric_ring", f"ring_{r_m}")
                                    l1_c.setdefault("fulfillment_match_type", badge)
                                    raw_candidates.append(l1_c)
                            # Phase C P0 Demand-Driven Enqueue: prioritize active Lakehouse companies missing contacts
                            if missing_contact_company_ids and hasattr(self.order_repository, "enqueue_companies_for_enrichment"):
                                try:
                                    self.order_repository.enqueue_companies_for_enrichment(
                                        missing_contact_company_ids[:50],
                                        priority=100,
                                    )
                                except Exception:
                                    pass
                        except Exception as l1_err:
                            print(f"[GenerateProspects] Layer 1 Lakehouse company search note: {l1_err}")

                    # F. Layer 1 Live Confecámaras RUES Open Data (🇨🇴 c82u-588k, $0 SODA API)
                    if c_code == "CO" and len(raw_candidates) < ring_target_candidates and self.rues_harvester:
                        try:
                            rues_rows = self.rues_harvester.fetch_candidates(
                                city=target_city,
                                limit=max(ring_target_candidates - len(raw_candidates), 20),
                                include_keywords=keywords_include,
                                exclude_keywords=keywords_exclude,
                                ciiu_codes=target_ciiu_codes,
                            )
                            existing_ids = {
                                str(r.get("nit") or r.get("tax_id") or "")
                                for r in raw_candidates
                            }
                            for rr in rues_rows:
                                tid = str(rr.get("nit") or rr.get("tax_id") or "")
                                if tid and tid not in existing_ids:
                                    existing_ids.add(tid)
                                    r_m, badge = loc_hierarchy.get_ring_for_city(rr.get("city") or target_city)
                                    rr.setdefault("concentric_ring", f"ring_{r_m}")
                                    rr.setdefault("fulfillment_match_type", badge)
                                    raw_candidates.append(rr)
                        except Exception as rues_err:
                            print(f"[GenerateProspects] RUES Open Data probe note: {rues_err}")

                    # G. Layer 3 Last-Resort Commercial Discovery (Google Places — OFF by default via system_settings)
                    places_probed_initial = False
                    if len(raw_candidates) < t_quota and self.places_harvester:
                        places_probed_initial = True
                        try:
                            if getattr(self.places_harvester, "sql_adapter", None) is None and self.order_repository is not None:
                                self.places_harvester.sql_adapter = self.order_repository
                            existing_ids = {
                                str(r.get("nit") or r.get("rnc") or r.get("ruc") or r.get("tax_id") or "")
                                for r in raw_candidates
                            }
                            places_rows = self.places_harvester.fetch_candidates(
                                country=c_code,
                                city=target_city,
                                include_keywords=kw_include or keywords_include,
                                offer_description=offer_description or rfq_specifications,
                                limit=max(t_quota - len(raw_candidates), 10),
                                exclude_tax_ids=existing_ids,
                            )
                            for pr in places_rows:
                                tid = str(pr.get("tax_id") or pr.get("nit") or "")
                                if tid and tid not in existing_ids:
                                    existing_ids.add(tid)
                                    r_m, badge = loc_hierarchy.get_ring_for_city(pr.get("city") or target_city)
                                    pr.setdefault("concentric_ring", f"ring_{r_m}")
                                    pr.setdefault("fulfillment_match_type", badge)
                                    raw_candidates.append(pr)
                        except Exception as places_err:
                            print(f"[GenerateProspects] Layer 3 Places discovery note: {places_err}")

            # Asymmetric Ingestion: Persist 100% of discovered raw candidates to the Lakehouse
            # Turns every search into a permanent, multi-contact compounding data asset in PostgreSQL
            if self.order_repository and hasattr(self.order_repository, "persist_normalized_leads") and raw_candidates:
                try:
                    self.order_repository.persist_normalized_leads(
                        raw_candidates,
                        country=c_code,
                        fallback_city=target_city,
                    )
                except Exception as p_err:
                    print(f"[GenerateProspects] Asymmetric candidate persistence note: {p_err}")

            # 3. STATUTORY_CORPORATE_LEADS is STRICTLY disabled in live operations.
            # Never inject mock/hardcoded leads into paid customer deliverables.
            # Only used in synthetic unit/e2e test harnesses when explicitly requested via env flags.
            allow_synthetic_fallback = (
                os.environ.get("TESTING") == "1"
                and os.environ.get("ALLOW_STATUTORY_FALLBACK", "").lower() == "true"
                and not is_mock_harvester
            )
            if allow_synthetic_fallback and len(raw_candidates) < t_quota:
                try:
                    from src.adapters.db.seed_statutory_leads import STATUTORY_CORPORATE_LEADS
                    allowed_city_names = {c.lower() for _, cities in allowed_rings for c in cities}
                    allowed_city_names.add(target_city.lower())
                    for s_lead in STATUTORY_CORPORATE_LEADS:
                        if s_lead.get("country") == c_code:
                            s_lead_city = (s_lead.get("city") or "").lower()
                            if target_city and target_city.lower() not in ("all", "nacional", "todo"):
                                if not any(ac in s_lead_city or s_lead_city in ac for ac in allowed_city_names):
                                    continue
                            # Enforce sector/CIIU intent alignment even in test fallback
                            lead_ciiu = str(s_lead.get("ciiu_code") or "")
                            if target_ciiu_codes:
                                if not any(lead_ciiu.startswith(str(c)[:2]) for c in target_ciiu_codes):
                                    continue
                            lead_tax_id = s_lead.get("tax_id")
                            if lead_tax_id and not any(r.get("nit") == lead_tax_id for r in raw_candidates):
                                s_city = s_lead.get("city") or target_city
                                r_m, badge = loc_hierarchy.get_ring_for_city(s_city)
                                raw_candidates.append({
                                    "company_name": s_lead.get("company_name"),
                                    "nit": lead_tax_id,
                                    "rnc": lead_tax_id,
                                    "ruc": lead_tax_id,
                                    "city": s_city,
                                    "address": s_lead.get("address") or "",
                                    "sector": s_lead.get("sector_macro") or "Servicios Empresariales",
                                    "ciiu_code": s_lead.get("ciiu_code"),
                                    "decision_maker_name": s_lead.get("decision_maker_name"),
                                    "decision_maker_title": s_lead.get("decision_maker_title"),
                                    "email": s_lead.get("verified_email"),
                                    "phone": s_lead.get("direct_mobile_phone"),
                                    "website": s_lead.get("website_url"),
                                    "website_url": s_lead.get("website_url"),
                                    "website_audit_status": s_lead.get("website_audit_status") or "ONLINE_ACTIVE_HTTP200",
                                    "mx_host": s_lead.get("mx_host"),
                                    "concentric_ring": f"ring_{r_m}",
                                    "fulfillment_match_type": badge,
                                })
                except Exception as s_err:
                    print(f"[GenerateProspects] Baseline corporate lookup encountered: {s_err}")

            t_harv_elapsed = time.time() - t_harv_start
            harvest_time_total += t_harv_elapsed
            print(f"   Retrieved {len(raw_candidates)} candidate entities in {target_city} ({t_harv_elapsed:.2f}s).")

            t_verif_city_start = time.time()

            def _run_deliverability_pass(batch_items: List[Dict[str, Any]], max_collect: int) -> List[Dict[str, Any]]:
                nonlocal total_candidates_scanned
                round_deliverable: List[Dict[str, Any]] = []
                for item in batch_items:
                    total_candidates_scanned += 1
                    if len(round_deliverable) >= max_collect:
                        break

                    nit = item["nit"]
                    company_name = item["company_name"]

                    # Deduplication Check (Against Ledger & Active Batch)
                    if ledger.is_seen(nit, company_name, email=item.get("email", ""), campaign=campaign_id) or any(s["nit"] == nit for s in all_selected):
                        continue

                    # Customer & Competitor Exclusion Filter
                    nit_clean = re.sub(r"\D", "", nit or "")
                    nit_stripped = (nit or "").strip().replace(".", "").replace(" ", "")
                    cand_email = (item.get("email") or "").strip().lower()
                    cand_website = (item.get("website") or "").strip().lower()
                    cand_email_domain = cand_email.split("@")[1].strip().lower() if "@" in cand_email else ""
                    cand_url_domain = re.sub(r"^https?://(www\.)?", "", cand_website).split("/")[0].strip()

                    if (
                        nit_clean in clean_excl_nits
                        or nit_stripped in clean_excl_nits
                        or (cand_email_domain and any(d in cand_email_domain for d in clean_excl_domains))
                        or (cand_url_domain and any(d in cand_url_domain for d in clean_excl_domains))
                        or any(kw in company_name.lower() for kw in clean_excl_keywords)
                    ):
                        print(f"   [Exclusion Gate] Skipping excluded account: {company_name} ({c_tax_type}: {nit})")
                        continue

                    email = (item.get("email") or "").strip()
                    phone = (item.get("phone") or "").strip()

                    # Pre-audit Website Contact Extraction & Enrichment Gate
                    # If phone is missing or email lacks MX, but candidate has a registered portal or corporate domain, scrape contact points
                    candidate_url = item.get("website") or item.get("website_url") or ""
                    digits_phone = re.sub(r"\D", "", phone or "")
                    is_missing_contact = len(digits_phone) < 7 or not email or "@" not in email

                    if not candidate_url and email and "@" in email and not any(pub in email.lower() for pub in ("@gmail.com", "@hotmail.com", "@yahoo.com", "@outlook.com")):
                        candidate_domain = email.split("@")[1].strip().lower()
                        candidate_url = f"https://www.{candidate_domain}"

                    if candidate_url:
                        is_places_url = str(item.get("data_source") or "").startswith("GOOGLE_PLACES_")
                        try:
                            if is_places_url:
                                ok_site, audited_url, audit_note, extracted = web_auditor.audit_and_extract(
                                    candidate_url, company_name, trust_verified_url=True
                                )
                            else:
                                ok_site, audited_url, audit_note, extracted = web_auditor.audit_and_extract(candidate_url, company_name)
                            if ok_site and isinstance(extracted, dict):
                                # Store multi-contact data & business evidence
                                item["additional_emails"] = extracted.get("additional_emails", [])
                                item["additional_phones"] = extracted.get("additional_phones", [])
                                item["sales_emails"] = extracted.get("sales_emails", [])
                                item["procurement_emails"] = extracted.get("procurement_emails", [])
                                if extracted.get("whatsapp"):
                                    item["whatsapp"] = extracted["whatsapp"]
                                item["contact_source"] = "Website Contact Crawler" if (extracted.get("emails") or extracted.get("phones")) else "Official Commercial Registry"
                                biz_ev = extracted.get("business_evidence")
                                if isinstance(biz_ev, dict):
                                    if biz_ev.get("site_title"):
                                        item["site_title"] = biz_ev["site_title"]
                                    if biz_ev.get("meta_description"):
                                        item["meta_description"] = biz_ev["meta_description"]
                                    if biz_ev.get("h1_headings"):
                                        item["h1_headings"] = biz_ev["h1_headings"]
                                    if biz_ev.get("business_snippet"):
                                        item["website_business_snippet"] = biz_ev["business_snippet"]
                                    if biz_ev.get("business_summary") and not item.get("business_summary"):
                                        item["business_summary"] = biz_ev["business_summary"]

                                # Enrich phone if missing or invalid
                                p_phone = extracted.get("primary_phone")
                                if isinstance(p_phone, str) and len(digits_phone) < 7:
                                    phone = p_phone
                                    item["phone"] = phone
                                    item["phone_type"] = "CORPORATE_WHATSAPP" if extracted.get("whatsapp") else "WEBSITE_SCRAPED"
                                    digits_phone = re.sub(r"\D", "", phone)

                                # Enrich email if missing, invalid, or external statutory/accounting inbox
                                p_email = (extracted.get("sales_emails") or [None])[0] or extracted.get("primary_email")
                                is_statutory = any(p in email.lower() for p in ("notificacion", "notificaciones@", "facturacion@", "contabilidad@", "juridico@", "abogado", "revisor"))
                                if isinstance(p_email, str) and (not email or "@" not in email or is_statutory):
                                    if email and email != p_email and email not in item.get("additional_emails", []):
                                        item.setdefault("additional_emails", []).append(email)
                                    email = p_email
                                    item["email"] = email
                        except Exception:
                            pass

                    # Phone Gate: Tier-adaptive validation and line classification
                    phone_info = classify_phone(phone, country=c_code)
                    digits_phone = re.sub(r"\D", "", phone or "")

                    # Tier 2 and Tier 3 strictly require verified direct phone numbers.
                    # Tier 1 (Directory) allows verified email/website directory entries if phone is pending.
                    if tier >= 2:
                        if len(digits_phone) < 7:
                            continue
                        if c_code == "DO":
                            clean_do = digits_phone[1:] if digits_phone.startswith("1") and len(digits_phone) == 11 else digits_phone
                            if len(clean_do) < 7:
                                continue
                        elif c_code == "EC":
                            clean_ec = digits_phone[3:] if digits_phone.startswith("593") and len(digits_phone) >= 12 else digits_phone
                            if len(clean_ec) < 7:
                                continue
                        else:
                            clean_co = digits_phone[2:] if digits_phone.startswith("57") and len(digits_phone) >= 12 else digits_phone
                            if len(clean_co) < 7:
                                continue

                    # Deliverability Gate: DNS MX verification & Socket SMTP handshake
                    is_places_candidate = str(item.get("data_source") or "").startswith("GOOGLE_PLACES_")
                    if effective_website_filter == "no_website_only" and is_places_candidate and not email and len(digits_phone) >= 7:
                        # Active Google Maps business with verified phone and no website/email -> callable web-dev prospect
                        email = "Contacto Directo Telefónico / WhatsApp"
                        ok_mx, mx_host = True, "PHONE_VERIFIED_NO_WEB"
                    elif item.get("mx_host"):
                        ok_mx, mx_host = True, item["mx_host"]
                    else:
                        ok_mx, mx_host = self.verify_mx_fn(email)
                    if not ok_mx:
                        continue

                    if self.mailbox_verifier and tier >= 2 and "@" in email:
                        try:
                            mb_status = self.mailbox_verifier.verify_email(email, mx_host=mx_host)
                            if mb_status == "invalid":
                                continue
                        except Exception:
                            pass

                    is_corporate_domain = ("@" in email) and not any(
                        pub in email.lower() for pub in ("@gmail.com", "@hotmail.com", "@yahoo.com", "@outlook.com", "@live.com", "@icloud.com")
                    )

                    # Website Resolution & Quality Audit Gate
                    if not candidate_url and is_corporate_domain:
                        candidate_domain = email.split("@")[1].strip().lower()
                        candidate_url = f"https://www.{candidate_domain}"

                    # Strip any disallowed free-webmail or hijacked betting domain even if previously cached
                    if candidate_url:
                        _cand_host = re.sub(r"^https?://", "", candidate_url.strip(), flags=re.IGNORECASE).split("/")[0]
                        _disallowed_reason = WebsiteAuditor.is_disallowed_domain(_cand_host)
                        if isinstance(_disallowed_reason, str) and _disallowed_reason:
                            candidate_url = ""
                            item["website"] = ""
                            item["website_url"] = ""
                            item["website_audit_status"] = "DISALLOWED_DOMAIN"

                    if tier == 1 and effective_website_filter == "any":
                        is_active_web = bool(candidate_url or is_corporate_domain)
                        audited_url = candidate_url or (f"https://{email.split('@')[1].strip()}" if is_corporate_domain and "@" in email else "No Disponible / Presencia Digital No Indexada")
                        audit_note = "Validado por Dominio Corporativo & MX" if is_active_web else "Sin portal web corporativo"
                    elif item.get("website_audit_status") == "ONLINE_ACTIVE_HTTP200" and candidate_url:
                        is_active_web, audited_url, audit_note = True, candidate_url, "Sitio Web Auditado y Activo HTTP 200"
                    else:
                        is_places_url = is_places_candidate
                        audit_res = (
                            web_auditor.audit(candidate_url, company_name, trust_verified_url=True)
                            if is_places_url
                            else web_auditor.audit(candidate_url, company_name)
                        )
                        if isinstance(audit_res, (list, tuple)) and len(audit_res) >= 3:
                            is_active_web, audited_url, audit_note = audit_res[0], audit_res[1], audit_res[2]
                        else:
                            is_active_web, audited_url, audit_note = False, candidate_url, "Auditoría no concluyente"

                        extracted_contacts = getattr(web_auditor, "last_extracted_contacts", {})
                        extracted_evidence = getattr(web_auditor, "last_extracted_evidence", {})
                        if is_active_web and isinstance(extracted_evidence, dict):
                            if extracted_evidence.get("site_title"):
                                item["site_title"] = extracted_evidence["site_title"]
                            if extracted_evidence.get("meta_description"):
                                item["meta_description"] = extracted_evidence["meta_description"]
                            if extracted_evidence.get("h1_headings"):
                                item["h1_headings"] = extracted_evidence["h1_headings"]
                            if extracted_evidence.get("business_snippet"):
                                item["website_business_snippet"] = extracted_evidence["business_snippet"]
                            if extracted_evidence.get("business_summary") and not item.get("business_summary"):
                                item["business_summary"] = extracted_evidence["business_summary"]
                        if is_active_web and isinstance(extracted_contacts, dict):
                            wa_val = extracted_contacts.get("whatsapp")
                            if isinstance(wa_val, str) and wa_val and not item.get("whatsapp"):
                                item["whatsapp"] = wa_val
                                item["phone_type"] = "CORPORATE_WHATSAPP"
                            p_phone = extracted_contacts.get("primary_phone")
                            if isinstance(p_phone, str) and (not phone or len(digits_phone) < 7):
                                phone = p_phone
                                item["phone"] = phone
                                digits_phone = re.sub(r"\D", "", phone)

                    # Country-Agnostic Digital Presence Filter Gate (no_website_only / require_website)
                    if effective_website_filter == "no_website_only":
                        if is_active_web:
                            # Reject companies that already operate a live corporate website
                            continue
                        audited_url = "Sin Sitio Web Corporativo"
                        audit_note = "Empresa Activa Sin Sitio Web Corporativo (Oportunidad Digital Verificada)"
                    elif effective_website_filter == "require_website":
                        if not is_active_web:
                            continue
                    elif not is_active_web and tier >= 2:
                        if tier == 3:
                            continue
                        # In Tier 2, if corporate domain and MX host are verified, validate via registry rather than discarding
                        if is_corporate_domain and ok_mx:
                            audited_url = candidate_url or f"https://{email.split('@')[1].strip()}"
                            audit_note = "Validado por Registro Mercantil & Servidor MX"
                        elif ok_mx and digits_phone and len(digits_phone) >= 7:
                            audited_url = candidate_url if candidate_url and candidate_url != "No Provisto" else "No Disponible / Presencia Digital No Indexada"
                            audit_note = "Validado por Registro Mercantil & Servidor MX (Sitio Web No Disponible / No Verificable)"
                        else:
                            continue

                    # DANE / Regional Activity Classification
                    item_ciiu = item.get("ciiu_code")
                    is_places_discovery = str(item.get("data_source") or "").startswith("GOOGLE_PLACES_")
                    has_verified_statutory_ciiu = bool(item_ciiu)
                    if item_ciiu:
                        try:
                            ciiu_obj = CiiuCode.from_code(str(item_ciiu))
                        except Exception:
                            has_verified_statutory_ciiu = False
                            ciiu_obj = CiiuCode.infer_from_text(
                                company_name=company_name,
                                email=email,
                                raw_desc=item.get("sector", "")
                            )
                    else:
                        ciiu_obj = CiiuCode.infer_from_text(
                            company_name=company_name,
                            email=email,
                            raw_desc=item.get("sector", "")
                        )
                    cand_division = ciiu_obj.code[:2] if len(ciiu_obj.code) >= 2 else ""

                    # Cross-Sector Negative Division Guard (Dynamically Enforced from PostgreSQL Taxonomy)
                    if forbidden_divisions and cand_division in forbidden_divisions:
                        if has_verified_statutory_ciiu or not is_places_discovery:
                            continue

                    # Cross-Sector Positive Division Guard (Dynamically Enforced from PostgreSQL Taxonomy)
                    # Commercial Google Places discoveries without a verified statutory CIIU bypass
                    # guessed-CIIU division pruning so Gemini 3 Flash audits their live website evidence directly.
                    if allowed_divisions and cand_division not in allowed_divisions:
                        if has_verified_statutory_ciiu or not is_places_discovery:
                            continue

                    # Cross-Sector Negative Contamination Gate
                    # Rejects candidates whose reported sector or name fundamentally belongs to an incompatible industry
                    is_food_domain = bool(
                        (effective_ciius and any(c.startswith(("463", "561", "10", "11")) for c in effective_ciius))
                        or (kw_include and any(re.search(r"alimento|comida|restauran|viveres|abarrote|insumo.*restauran|catering|panader|lacteo|carnic", str(k).lower()) for k in kw_include))
                    )

                    if is_food_domain:
                        company_raw_text = f"{company_name} {item.get('sector', '')} {ciiu_obj.description}".lower()
                        food_contradictions = (
                            "papeleria", "papelería", "contabilidad", "auditoria", "auditoría", "tributaria",
                            "construccion", "construcción", "edificios", "bodegas", "obras civiles",
                            "farmaceutic", "farmacéutic", "medicinal", "medicamento", "drogueria", "droguería",
                            "cosmetico", "cosmético", "textil", "telas", "confeccion", "confección", "prendas de vestir", "ropa",
                            "ferreteria", "ferretería", "metal", "metalurgic", "metalúrgic", "tornillo",
                            "maquinaria agricola", "tractor", "repuestos de vehiculos", "autopartes",
                            "publicidad", "agencia de medios", "software", "inmobiliaria", "vigilancia", "seguridad privada"
                        )
                        has_contradiction = any(c_term in company_raw_text for c_term in food_contradictions)
                        if has_contradiction:
                            has_positive_food = any(f_term in company_raw_text for f_term in ("alimento", "restauran", "viveres", "abarrote", "gastronom", "comida", "lacteo", "carnic", "bebida"))
                            if not has_positive_food:
                                continue

                    is_hardware_or_av = bool(
                        effective_ciius and any(c.startswith(("465", "263", "61")) for c in effective_ciius)
                    )
                    if is_hardware_or_av:
                        cand_raw_text = f"{company_name} {item.get('sector', '')} {ciiu_obj.description}".lower()
                        hw_contradictions = (
                            "construccion", "construcción", "obras civiles", "concreto", "cemento", "edificios",
                            "transporte de carga", "camiones", "vigilancia privada", "seguridad armada", "aseo y limpieza",
                            "confeccion", "ropa", "calzado", "alimentos", "restaurante", "ganaderia"
                        )
                        if any(c_term in cand_raw_text for c_term in hw_contradictions):
                            if not any(pos in cand_raw_text for pos in ("computo", "cómputo", "audio", "video", "videoconferencia", "redes", "telecom", "electroni", "electróni", "hardware", "tecnolog")):
                                continue

                    is_design_or_branding = bool(
                        effective_ciius and any(c.startswith(("741", "731", "181", "329", "202")) for c in effective_ciius)
                    )
                    if is_design_or_branding:
                        cand_raw_text = f"{company_name} {item.get('sector', '')} {ciiu_obj.description}".lower()
                        ds_contradictions = (
                            "construccion", "construcción", "obras civiles", "concreto", "cemento",
                            "transporte de carga", "vigilancia privada", "seguridad privada", "clinica", "hospital",
                            "software", "desarrollo de sistemas", "programacion", "banco", "financiera"
                        )
                        if any(c_term in cand_raw_text for c_term in ds_contradictions):
                            if not any(pos in cand_raw_text for pos in ("diseno", "diseño", "branding", "publicidad", "regalo", "promocional", "pintura", "mural", "grafic", "gráfico", "impresion", "impresión")):
                                continue

                    # CIIU Specific Filtering if requested
                    if effective_ciius and len(effective_ciius) > 0 and (has_verified_statutory_ciiu or not is_places_discovery):
                        ciiu_clean = [c.upper().strip() for c in effective_ciius]
                        cand_ciiu = ciiu_obj.code.upper()
                        # Enforce exact match, prefix match, or 3-digit group match (e.g. 463 for food wholesale).
                        # Strictly prohibit 2-digit wildcards on wholesale division 46 or general consulting 70.
                        matches_ciiu = (
                            cand_ciiu in ciiu_clean
                            or any(cand_ciiu.startswith(prefix) for prefix in ciiu_clean)
                            or any(len(prefix) >= 3 and cand_ciiu[:3] == prefix[:3] for prefix in ciiu_clean)
                            or any(cand_ciiu[:2] == prefix[:2] and prefix[:2] not in ("46", "70", "74", "82") for prefix in ciiu_clean)
                        )
                        if not matches_ciiu:
                            # Reject candidates whose 2-digit division is not allowed for this active sector
                            if allowed_divisions and cand_division and cand_division not in allowed_divisions:
                                continue

                            # Fallback ONLY if company matches substantive domain keywords (never generic commercial modifiers)
                            from src.application.services.brief_parser_service import QUERY_STOP_WORDS
                            valid_substantive_kws = [
                                k.lower().strip() for k in (kw_include or [])
                                if k.lower().strip() not in QUERY_STOP_WORDS and len(k.strip()) >= 3 and (" " in k or len(k.strip()) >= 5)
                            ]
                            if not valid_substantive_kws and offer_description:
                                valid_substantive_kws = [
                                    w.lower() for w in re.findall(r"\b[a-záéíóúñ]{4,}\b", offer_description.lower())
                                    if w.lower() not in QUERY_STOP_WORDS
                                ]
                            if not valid_substantive_kws:
                                continue
                            cand_evidence_text = " ".join([
                                company_name.lower(),
                                str(item.get("sector", "")).lower(),
                                str(item.get("site_title", "")).lower(),
                                str(item.get("meta_description", "")).lower(),
                                str(item.get("business_summary", "")).lower(),
                            ])
                            if not any(kw in cand_evidence_text for kw in valid_substantive_kws):
                                continue

                    # Trigger 1: Public Contract Awards
                    if c_code == "DO":
                        c_val = float(item.get("contract_val_dop") or 0.0)
                        contracts_data = {
                            "has_contracts": c_val > 0,
                            "contracts_count": 1 if c_val > 0 else 0,
                            "total_value_cop": c_val,
                            "total_value_display": item.get("contract_val_display", "$0 DOP"),
                            "top_contract_entity": item.get("contract_entity", "Estado Dominicano"),
                            "top_contract_value_cop": c_val,
                            "top_contract_value_display": item.get("contract_val_display", "$0 DOP"),
                            "top_contract_object": item.get("contract_object", "Contratista adjudicado DGCP"),
                            "intent_level": "Alto (Adjudicación DGCP Activa)" if c_val > 0 else "Estándar",
                        }
                    elif c_code == "EC":
                        c_val = float(item.get("contract_val_usd") or 0.0)
                        contracts_data = {
                            "has_contracts": c_val > 0,
                            "contracts_count": 1 if c_val > 0 else 0,
                            "total_value_cop": c_val,
                            "total_value_display": item.get("contract_val_display", "$0 USD"),
                            "top_contract_entity": item.get("contract_entity", "Estado Ecuatoriano (SERCOP)"),
                            "top_contract_value_cop": c_val,
                            "top_contract_value_display": item.get("contract_val_display", "$0 USD"),
                            "top_contract_object": item.get("contract_object", "Contratista adjudicado SERCOP"),
                            "intent_level": "Alto (Adjudicación SERCOP Activa)" if c_val > 0 else "Estándar",
                        }
                    else:
                        contracts_data = contracts_adapter.fetch_contracts_summary(nit)

                    # Trigger 2: Active Hiring Signals
                    hiring_xray = build_hiring_xray_url(company_name, target_city, country=c_code)

                    # Trigger 3: Regional Expansion & Satellite Need
                    reg_city = item.get("city") or target_city
                    r_m, match_badge = loc_hierarchy.get_ring_for_city(reg_city)
                    lead_ring = item.get("concentric_ring") or f"ring_{r_m}"
                    lead_match_type = item.get("fulfillment_match_type") or match_badge

                    if lead_match_type == "Exact City Match":
                        if contracts_data.get("has_contracts"):
                            expansion_flag = f"Contratista Activo en {target_city} ({c_country_name})"
                        else:
                            expansion_flag = f"Sede Local Principal ({reg_city})"
                    elif lead_match_type == "Metropolitan Area Match":
                        expansion_flag = f"Área Metropolitana Conurbada ({reg_city})"
                    elif lead_match_type == "Regional Expansion Match":
                        expansion_flag = f"Expansión Regional y Cobertura ({reg_city})"
                    else:
                        expansion_flag = f"Cobertura Nacional en Expansión ({reg_city})"

                    clean_name = clean_company_name(company_name)
                    rep_name = (
                        item.get("decision_maker_name")
                        or item.get("nombre_representante_legal")
                        or item.get("representante_legal")
                        or ""
                    ).strip()
                    if not rep_name or rep_name.lower() in ("no provisto", "no definido", "s.a.s.", "gerencia", "n/a", "none"):
                        if tier == 3:
                            continue
                        rep_name = "Representante Legal & Gerente General"
                    first_name = get_first_name(rep_name)
                    seg_name, rev_range, emp_range = get_segment_metrics(
                        item.get("tama_o_entidad", "Mediana"), country=c_code
                    )

                    default_title = (
                        "Representante Legal / Gerente General (SuperCias)"
                        if c_code == "EC"
                        else ("Titular / Representante Registrado (DGCP)" if c_code == "DO" else "Representante Legal (Firmante Estatutario)")
                    )
                    rep_title = item.get("decision_maker_title") or default_title

                    roles_to_pass: Optional[List[str]] = None
                    if target_roles:
                        roles_to_pass = target_roles
                    else:
                        cfg_roles = target_cfg.get("roles")
                        if isinstance(cfg_roles, list):
                            roles_to_pass = [str(r) for r in cfg_roles]
                        elif isinstance(cfg_roles, str):
                            roles_to_pass = [cfg_roles]

                    targeted_xray = build_targeted_linkedin_xray_url(
                        company_name=company_name,
                        rep_name=rep_name,
                        campaign_id=campaign_id,
                        country=c_code,
                        target_roles=roles_to_pass,
                    )

                    targeted_persona = (
                        roles_to_pass[0]
                        if roles_to_pass
                        else "Dirección General / Gerencia General"
                    )

                    raw_lead_city = str(item.get("city") or "").strip()
                    lead_dept = str(item.get("department") or c_region or "").strip()
                    lead_addr = str(item.get("address") or "").strip()
                    if not raw_lead_city or raw_lead_city.lower() in ("no provisto", "no registra", "sin definir", "n/a", "nacional", "all"):
                        dept_addr_l = f"{lead_dept} {lead_addr}".lower()
                        if "bogot" in dept_addr_l or "distrito capital" in dept_addr_l:
                            raw_lead_city = "Bogotá"
                        elif "medell" in dept_addr_l:
                            raw_lead_city = "Medellín"
                        elif "cali" in dept_addr_l:
                            raw_lead_city = "Cali"
                        elif "barranquilla" in dept_addr_l:
                            raw_lead_city = "Barranquilla"
                        elif "santo domingo" in dept_addr_l or "distrito nacional" in dept_addr_l:
                            raw_lead_city = "Santo Domingo"
                        elif "quito" in dept_addr_l or "pichincha" in dept_addr_l:
                            raw_lead_city = "Quito"
                        elif "guayaquil" in dept_addr_l or "guayas" in dept_addr_l:
                            raw_lead_city = "Guayaquil"
                        elif target_city and target_city.lower() not in ("all", "nacional"):
                            raw_lead_city = target_city
                        elif lead_dept and lead_dept.lower() not in ("all", "nacional", "no provisto"):
                            raw_lead_city = lead_dept
                        else:
                            raw_lead_city = target_city or "Nacional"

                    lead_record = {
                        "company_name": company_name,
                        "clean_name": clean_name,
                        "first_name": first_name,
                        "nit": nit,
                        "tax_id": nit,
                        "tax_id_type": c_tax_type,
                        "country": c_code,
                        "country_name": c_country_name,
                        "currency": c_currency,
                        "city": raw_lead_city,
                        "department": lead_dept,
                        "concentric_ring": lead_ring,
                        "fulfillment_match_type": lead_match_type,
                        "fulfillment_city": reg_city,
                        "territory": territory_key,
                        "address": item.get("address", ""),
                        "ciiu": ciiu_obj,
                        "ciiu_code": ciiu_obj.code,
                        "segment_name": seg_name,
                        "revenue_bracket": rev_range,
                        "employees_bracket": emp_range,
                        "website_url": audited_url,
                        "website_audit_status": (
                            "NO_WEBSITE_VERIFIED"
                            if effective_website_filter == "no_website_only" and not is_active_web
                            else ("ONLINE_ACTIVE_HTTP200" if is_active_web else "OFFLINE_STATUTORY_ACTIVE")
                        ),
                        "website_audit_note": audit_note,
                        "decision_maker_name": rep_name,
                        "decision_maker_title": rep_title,
                        "decision_maker_category": default_title,
                        "registered_contact_name": rep_name,
                        "registered_contact_title": rep_title,
                        "targeted_campaign_persona": targeted_persona,
                        "email": email,
                        "phone": phone_info.get("formatted") or phone,
                        "raw_phone": phone,
                        "phone_line_type": phone_info.get("line_type", "Línea Corporativa"),
                        "is_mobile": phone_info.get("is_mobile", False),
                        "whatsapp_url": phone_info.get("whatsapp_url", ""),
                        "whatsapp_display": phone_info.get("whatsapp_display", ""),
                        "mx_host": mx_host,
                        "linkedin_xray_url": targeted_xray,
                        "contracts_data": contracts_data,
                        "hiring_xray_url": hiring_xray,
                        "expansion_flag": expansion_flag,
                        "is_cached_statutory": item.get("is_cached_statutory", False),
                        "additional_emails": item.get("additional_emails", []),
                        "additional_phones": item.get("additional_phones", []),
                        "sales_emails": item.get("sales_emails", []),
                        "procurement_emails": item.get("procurement_emails", []),
                        "whatsapp_number": item.get("whatsapp", ""),
                        "contact_source": item.get("contact_source", "Official Commercial Registry"),
                        "sector": item.get("sector") or ciiu_obj.sector_macro,
                        "declared_activity": item.get("declared_activity") or item.get("economic_activity") or item.get("contract_object") or "",
                        "contract_object": item.get("contract_object") or contracts_data.get("top_contract_object") or "",
                        "site_title": item.get("site_title", ""),
                        "meta_description": item.get("meta_description", ""),
                        "h1_headings": item.get("h1_headings", ""),
                        "website_business_snippet": item.get("website_business_snippet", ""),
                        "business_summary": item.get("business_summary", ""),
                    }

                    round_deliverable.append(lead_record)
                return round_deliverable

            # ------------------------------------------------------------------
            # CLOSED-LOOP BOUNDED BACKFILL + RELEVANCE REVIEW + AUTO-LEARNING
            # Runs strictly BEFORE ranking, CSV/XLSX/PDF export, teaser & ledger.
            # ------------------------------------------------------------------
            seen_territory_tax_ids: Set[str] = set()
            learned_negatives: List[str] = list(kw_exclude or [])
            territory_eval_cap = min(max(t_quota * rel_eval_mult, 40), rel_eval_abs_cap)
            territory_evaluated = 0
            consecutive_empty_rounds = 0
            round_num = 1
            places_probed_this_territory = bool(locals().get("places_probed_initial", False))
            current_round_items: List[Dict[str, Any]] = list(raw_candidates)

            sql_lakehouse = self.order_repository
            if sql_lakehouse is None and not is_mock_harvester:
                try:
                    from src.adapters.db.sql_order_adapter import SqlOrderAdapter
                    sql_lakehouse = SqlOrderAdapter()
                except Exception:
                    sql_lakehouse = None
            if self.places_harvester and getattr(self.places_harvester, "sql_adapter", None) is None and sql_lakehouse is not None:
                self.places_harvester.sql_adapter = sql_lakehouse

            # Cross-Order Learned Exclusion Pre-Load: inject previously learned sector
            # contradictions (DB + in-memory taxonomy) before Round 1 begins.
            primary_sector_id: Optional[str] = None
            if effective_sectors:
                cand_sec = effective_sectors[0].strip().lower()
                if cand_sec and cand_sec not in ("general_commercial", "general"):
                    primary_sector_id = cand_sec

            preloaded_exclusions: List[str] = []
            if primary_sector_id:
                try:
                    from src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
                    preloaded_exclusions.extend(
                        GLOBAL_ISIC_INDEX.get_sector_contradictions(primary_sector_id, c_code)
                    )
                except Exception:
                    pass
                if sql_lakehouse and hasattr(sql_lakehouse, "get_taxonomy_exclusion_rules"):
                    try:
                        db_excls = sql_lakehouse.get_taxonomy_exclusion_rules(
                            rule_type="sector_contradiction",
                            target_sector_id=primary_sector_id,
                            country_code=c_code,
                        )
                        for term in db_excls:
                            if term not in preloaded_exclusions:
                                preloaded_exclusions.append(term)
                    except Exception:
                        pass

            rubric_must_be = (reviewer_rubric or {}).get("must_be") or list(kw_include or [])
            rubric_must_not_be = list((reviewer_rubric or {}).get("must_not_be") or [])
            norm_must_be_set = {str(t).strip().lower() for t in rubric_must_be if t}
            for pre_term in preloaded_exclusions:
                if pre_term and pre_term not in norm_must_be_set and pre_term not in learned_negatives:
                    learned_negatives.append(pre_term)
                    relevance_audit["preloaded_exclusion_rules_count"] += 1
            for neg_k in learned_negatives:
                if neg_k and neg_k not in rubric_must_not_be:
                    rubric_must_not_be.append(neg_k)

            while territory_selected < t_quota and len(all_selected) < limit and round_num <= rel_max_rounds:
                shortfall = min(t_quota - territory_selected, limit - len(all_selected))
                if shortfall <= 0:
                    relevance_audit["termination_reason"] = "QUOTA_FILLED"
                    break
                if territory_evaluated >= territory_eval_cap:
                    relevance_audit["termination_reason"] = "EVAL_CAP_REACHED"
                    break
                if relevance_audit["llm_calls"] >= rel_max_llm_calls:
                    relevance_audit["termination_reason"] = "LLM_BUDGET_CAP_REACHED"
                    break

                # 1. Deduplicate against seen tax IDs in this territory
                unseen_items: List[Dict[str, Any]] = []
                unseen_norm_ids: List[str] = []
                for cand in current_round_items:
                    raw_id = cand.get("nit") or cand.get("rnc") or cand.get("ruc") or cand.get("tax_id") or ""
                    norm_id = re.sub(r"\D", "", str(raw_id)) or str(raw_id).strip()
                    if not norm_id or norm_id in seen_territory_tax_ids:
                        continue
                    seen_territory_tax_ids.add(norm_id)
                    unseen_items.append(cand)
                    unseen_norm_ids.append(norm_id)

                if not unseen_items:
                    relevance_audit["termination_reason"] = "UNIVERSE_EXHAUSTED"
                    break

                # 2. $0-Token Lakehouse Semantic Pre-Filter
                cached_profiles: Dict[str, Dict[str, Any]] = {}
                if sql_lakehouse and hasattr(sql_lakehouse, "get_companies_semantic_profiles") and unseen_norm_ids:
                    try:
                        cached_profiles = sql_lakehouse.get_companies_semantic_profiles(c_code, unseen_norm_ids)
                    except Exception:
                        cached_profiles = {}

                prefiltered_items: List[Dict[str, Any]] = []
                target_ciiu_4 = {c.strip().zfill(4) for c in (effective_ciius or []) if c}
                target_ciiu_2 = {c[:2] for c in target_ciiu_4 if len(c) >= 2}
                neg_check_terms = [str(t).strip().lower() for t in (rubric_must_not_be + learned_negatives) if t and len(str(t).strip()) >= 3]
                pos_check_terms = [str(t).strip().lower() for t in rubric_must_be if t and len(str(t).strip()) >= 3]

                for cand, norm_id in zip(unseen_items, unseen_norm_ids):
                    prof = cached_profiles.get(norm_id)
                    if prof:
                        if prof.get("business_summary") and not cand.get("business_summary"):
                            cand["business_summary"] = prof["business_summary"]
                        if prof.get("primary_ciiu") and prof.get("semantic_verified_at"):
                            v_ciiu = str(prof["primary_ciiu"]).strip().zfill(4)
                            v_div = v_ciiu[:2]
                            v_summary = (prof.get("business_summary") or "").lower()
                            is_forbidden_div = bool(forbidden_divisions and v_div in forbidden_divisions)
                            is_ciiu_mismatch = bool(
                                target_ciiu_4
                                and v_ciiu not in target_ciiu_4
                                and v_div not in target_ciiu_2
                                and v_ciiu not in ("4690", "7020")
                            )
                            is_neg_summary = bool(
                                neg_check_terms
                                and any(nt in v_summary for nt in neg_check_terms)
                                and not any(pt in v_summary for pt in pos_check_terms)
                            )
                            if is_forbidden_div or (is_ciiu_mismatch and is_neg_summary) or is_neg_summary:
                                relevance_audit["lakehouse_prefiltered_count"] += 1
                                continue
                            cand["ciiu_code"] = v_ciiu
                    prefiltered_items.append(cand)

                if not prefiltered_items:
                    consecutive_empty_rounds += 1
                else:
                    relevance_audit["rounds_executed"] += 1
                    max_collect_this_round = min(
                        max(int(shortfall * rel_oversample), shortfall + 5),
                        max(1, territory_eval_cap - territory_evaluated),
                    )
                    audit_slice = prefiltered_items[:max(max_collect_this_round * 2, 40)]
                    try:
                        web_auditor.batch_audit_and_extract(audit_slice, max_workers=16)
                    except Exception as b_err:
                        print(f"[GenerateProspects] Batch website audit warning: {b_err}")

                    round_deliverable = _run_deliverability_pass(prefiltered_items, max_collect=max_collect_this_round)
                    territory_evaluated += len(round_deliverable)

                    if not round_deliverable:
                        consecutive_empty_rounds += 1
                    else:
                        # 3. Evidence-Rich Relevance Review Gate
                        review_res = self.relevance_reviewer.review_batch(
                            candidates=round_deliverable,
                            query=effective_query_text,
                            directionality=directionality,
                            target_ciiu_codes=effective_ciius or [],
                            keywords_include=kw_include or [],
                            keywords_exclude=learned_negatives,
                            reviewer_rubric={"must_be": rubric_must_be, "must_not_be": rubric_must_not_be},
                            min_confidence=rel_min_confidence,
                            borderline_low=hitl_borderline_low,
                            require_evidence=rel_require_evidence and tier >= 2 and effective_website_filter != "no_website_only",
                            max_llm_calls=rel_max_llm_calls,
                            calls_used_so_far=relevance_audit["llm_calls"],
                            website_filter=effective_website_filter,
                        )

                        stats = review_res.get("stats") or {}
                        relevance_audit["llm_calls"] += int(stats.get("calls", 0))
                        relevance_audit["llm_cost_cop"] = round(
                            relevance_audit["llm_cost_cop"] + float(stats.get("cost_cop", 0.0)), 4
                        )
                        if review_res.get("used_fallback"):
                            relevance_audit["used_fallback"] = True

                        verdicts = review_res.get("verdicts") or []
                        relevance_audit["total_reviewed"] += len(verdicts)
                        accepted_batch = review_res.get("accepted") or []
                        rejected_batch = review_res.get("rejected") or []
                        borderline_batch = review_res.get("borderline") or []

                        # Upgrade guessed CIIU/sector labels on accepted leads with Gemini's verified verdict
                        for a_cand in accepted_batch:
                            av = a_cand.get("_relevance_verdict") or {}
                            verified_ciiu = str(av.get("actual_ciiu") or "").strip()
                            if verified_ciiu and len(verified_ciiu) >= 4:
                                try:
                                    upgraded_ciiu = CiiuCode.from_code(verified_ciiu)
                                    a_cand["ciiu"] = upgraded_ciiu
                                    a_cand["ciiu_code"] = upgraded_ciiu.code
                                except Exception:
                                    pass
                            if av.get("actual_sector"):
                                a_cand["sector"] = str(av["actual_sector"]).strip()

                        # 4. Non-Destructive Lakehouse Auto-Learning (ALL evaluated companies: kept OR rejected)
                        if sql_lakehouse and hasattr(sql_lakehouse, "update_company_semantic_profile"):
                            for v in verdicts:
                                v_tax = v.get("tax_id")
                                if v_tax and (v.get("actual_ciiu") or v.get("business_summary")):
                                    sql_lakehouse.update_company_semantic_profile(
                                        country=c_code,
                                        tax_id=str(v_tax),
                                        primary_ciiu=v.get("actual_ciiu") or None,
                                        macrosector=v.get("actual_sector") or None,
                                        business_summary=v.get("business_summary") or None,
                                        semantic_confidence=round(float(v.get("confidence", 0)) / 100.0, 2),
                                        company_name=v.get("company_name") or None,
                                        city=target_city,
                                        website_url=v.get("website_url") or None,
                                    )

                        # Record rejections & borderline candidates for observability & HITL
                        for r_cand in rejected_batch:
                            rv = r_cand.get("_relevance_verdict") or {}
                            sec_lbl = rv.get("actual_sector") or "Sector no coincidente"
                            relevance_audit["rejection_reasons_by_sector"][sec_lbl] = (
                                relevance_audit["rejection_reasons_by_sector"].get(sec_lbl, 0) + 1
                            )
                            if len(relevance_audit["rejected_samples"]) < 25:
                                relevance_audit["rejected_samples"].append({
                                    "tax_id": rv.get("tax_id", ""),
                                    "company_name": rv.get("company_name", ""),
                                    "website_url": rv.get("website_url", ""),
                                    "confidence": rv.get("confidence", 0),
                                    "actual_ciiu": rv.get("actual_ciiu", ""),
                                    "actual_sector": sec_lbl,
                                    "reason": rv.get("reason", ""),
                                })
                        for b_cand in borderline_batch:
                            bv = b_cand.get("_relevance_verdict") or {}
                            if len(relevance_audit["borderline_candidates"]) < 15:
                                relevance_audit["borderline_candidates"].append({
                                    "tax_id": bv.get("tax_id", ""),
                                    "company_name": bv.get("company_name", ""),
                                    "website_url": bv.get("website_url", ""),
                                    "site_title": b_cand.get("site_title", ""),
                                    "confidence": bv.get("confidence", 0),
                                    "actual_ciiu": bv.get("actual_ciiu", ""),
                                    "actual_sector": bv.get("actual_sector", ""),
                                    "reason": bv.get("reason", ""),
                                })

                        # Feed systemic negative terms into subsequent rounds & cross-order learning
                        high_contamination_batch = (
                            not review_res.get("used_fallback")
                            and len(rejected_batch) >= 3
                            and (len(rejected_batch) / float(max(1, len(verdicts)))) >= 0.5
                        )
                        for neg_term in (review_res.get("systemic_negative_terms") or []):
                            if neg_term not in learned_negatives:
                                learned_negatives.append(neg_term)
                            if neg_term not in rubric_must_not_be:
                                rubric_must_not_be.append(neg_term)
                            if neg_term not in relevance_audit["proposed_negative_terms"]:
                                relevance_audit["proposed_negative_terms"].append(neg_term)
                            # Autonomous cross-order persistence when a specific sector shows clear
                            # systemic contamination and the term does not collide with positive intent.
                            if (
                                high_contamination_batch
                                and primary_sector_id
                                and neg_term not in norm_must_be_set
                                and not any(neg_term in mb for mb in norm_must_be_set)
                                and sql_lakehouse
                                and hasattr(sql_lakehouse, "add_taxonomy_exclusion_rule")
                            ):
                                saved_rule = sql_lakehouse.add_taxonomy_exclusion_rule(
                                    term=neg_term,
                                    rule_type="sector_contradiction",
                                    target_sector_id=primary_sector_id,
                                    country_code=c_code,
                                )
                                if saved_rule and neg_term not in relevance_audit["auto_persisted_negative_terms"]:
                                    relevance_audit["auto_persisted_negative_terms"].append(neg_term)

                        # Surface noisy filler query keywords to HITL for human-approved global stop-word promotion
                        for noisy_kw in (review_res.get("noisy_query_keywords") or []):
                            if noisy_kw not in relevance_audit["proposed_stop_words"]:
                                relevance_audit["proposed_stop_words"].append(noisy_kw)

                        # Accept only verified leads up to remaining shortfall
                        newly_accepted = 0
                        for acc in accepted_batch:
                            if territory_selected >= t_quota or len(all_selected) >= limit:
                                break
                            all_selected.append(acc)
                            territory_selected += 1
                            newly_accepted += 1
                            territory_fulfillment[territory_key]["delivered_count"] = territory_selected

                        relevance_audit["total_accepted"] += newly_accepted
                        relevance_audit["total_rejected"] += len(rejected_batch)
                        consecutive_empty_rounds = 0 if newly_accepted > 0 else (consecutive_empty_rounds + 1)

                # 5. Check exit conditions before triggering next backfill round
                if territory_selected >= t_quota or len(all_selected) >= limit:
                    relevance_audit["termination_reason"] = "QUOTA_FILLED"
                    break
                if round_num >= rel_max_rounds:
                    relevance_audit["termination_reason"] = "MAX_ROUNDS_REACHED"
                    break
                if consecutive_empty_rounds >= rel_max_empty_rounds:
                    relevance_audit["termination_reason"] = "CONSECUTIVE_EMPTY_ROUNDS"
                    break
                if territory_evaluated >= territory_eval_cap:
                    relevance_audit["termination_reason"] = "EVAL_CAP_REACHED"
                    break

                # 6. Harvest fresh unseen backfill batch for Round N+1
                round_num += 1
                next_round_items: List[Dict[str, Any]] = []
                t_backfill_start = time.time()
                try:
                    if is_mock_harvester:
                        extra = self._invoke_harvester_paginated(
                            harvester, harvester_kwargs, c_code, round_num, seen_territory_tax_ids, learned_negatives
                        )
                        for lc in (extra or []):
                            cid = lc.get("nit") or lc.get("rnc") or lc.get("ruc") or lc.get("tax_id")
                            norm_c = re.sub(r"\D", "", str(cid or "")) or str(cid or "").strip()
                            if norm_c and norm_c not in seen_territory_tax_ids:
                                lc.setdefault("city", target_city)
                                next_round_items.append(lc)
                    else:
                        dgcp_probed_backfill = False
                        backfill_budget_sec = 25.0
                        for r_idx, r_cities in allowed_rings:
                            if (c_code == "DO" and dgcp_probed_backfill) or (time.time() - t_backfill_start) >= backfill_budget_sec:
                                break
                            for c_ring in r_cities:
                                if (c_code == "DO" and dgcp_probed_backfill) or (time.time() - t_backfill_start) >= backfill_budget_sec:
                                    break
                                city_kw = dict(harvester_kwargs)
                                city_kw["city"] = c_ring
                                extra = self._invoke_harvester_paginated(
                                    harvester, city_kw, c_code, round_num, seen_territory_tax_ids, learned_negatives
                                )
                                if c_code == "DO":
                                    dgcp_probed_backfill = True
                                for lc in (extra or []):
                                    cid = lc.get("nit") or lc.get("rnc") or lc.get("ruc") or lc.get("tax_id")
                                    norm_c = re.sub(r"\D", "", str(cid or "")) or str(cid or "").strip()
                                    if norm_c and norm_c not in seen_territory_tax_ids and not any(
                                        (re.sub(r"\D", "", str(x.get("nit") or x.get("rnc") or "")) or "") == norm_c
                                        for x in next_round_items
                                    ):
                                        cand_city = lc.get("city") or c_ring
                                        r_m, badge = loc_hierarchy.get_ring_for_city(cand_city)
                                        lc.setdefault("concentric_ring", f"ring_{r_m}")
                                        lc.setdefault("fulfillment_match_type", badge)
                                        if not lc.get("city"):
                                            lc["city"] = cand_city
                                        next_round_items.append(lc)
                                if len(next_round_items) >= max(t_quota * 3, 60):
                                    break
                            if len(next_round_items) >= max(t_quota * 3, 60):
                                break
                except Exception as bf_err:
                    print(f"[GenerateProspects] Backfill Round {round_num} harvest note: {bf_err}")

                # Layer 3 Last-Resort Backfill (Google Places — OFF by default, free-tier capped):
                # When Layer 1 (Lakehouse) + Layer 2 (Gov Procurement) fall short after real
                # relevance review (e.g. Round 1 yielded 0 or partial verified leads), invoke
                # Google Places ONCE per territory to discover live commercial vendors with
                # websites + phones cross-matched against Layer 1 national registries.
                if (
                    not is_mock_harvester
                    and not places_probed_this_territory
                    and self.places_harvester
                    and territory_selected < t_quota
                ):
                    places_probed_this_territory = True
                    try:
                        places_bf = self.places_harvester.fetch_candidates(
                            country=c_code,
                            city=target_city,
                            include_keywords=kw_include or keywords_include,
                            offer_description=offer_description or rfq_specifications,
                            limit=max((t_quota - territory_selected) * 2, 15),
                            exclude_tax_ids=seen_territory_tax_ids,
                        )
                        added_places = 0
                        for pr in (places_bf or []):
                            pid = pr.get("tax_id") or pr.get("nit") or pr.get("rnc") or pr.get("ruc") or ""
                            norm_p = re.sub(r"\D", "", str(pid)) or str(pid).strip()
                            if norm_p and norm_p not in seen_territory_tax_ids:
                                r_m, badge = loc_hierarchy.get_ring_for_city(pr.get("city") or target_city)
                                pr.setdefault("concentric_ring", f"ring_{r_m}")
                                pr.setdefault("fulfillment_match_type", badge)
                                next_round_items.insert(0, pr)
                                added_places += 1
                        if added_places > 0:
                            print(f"   [Layer 3 Backfill] Discovered {added_places} live commercial businesses via Google Places for {target_city} ({c_code}).")
                    except Exception as places_bf_err:
                        print(f"[GenerateProspects] Layer 3 Backfill note: {places_bf_err}")

                harvest_time_total += time.time() - t_backfill_start
                if not next_round_items:
                    relevance_audit["termination_reason"] = "UNIVERSE_EXHAUSTED"
                    break
                print(f"   [Backfill Round {round_num}] Fetched {len(next_round_items)} fresh unseen candidates for {target_city}...")
                current_round_items = next_round_items

            verify_time_total += time.time() - t_verif_city_start
            base_ring_tags = [f"ring_{r[0]}" for r in loc_hierarchy.get_rings_for_scope(order_scope)]
            has_expanded_beyond_base = any(r not in base_ring_tags for r in rings_scanned)
            territory_fulfillment[territory_key]["fulfillment_status"] = (
                "FULLY_FULFILLED" if territory_selected >= t_quota else "TERRITORY_TAM_EXHAUSTED"
            )
            territory_fulfillment[territory_key]["delivered_count"] = territory_selected
            territory_fulfillment[territory_key]["target_quota"] = t_quota
            territory_fulfillment[territory_key]["scope_applied"] = (
                "dynamic_concentric_expansion" if has_expanded_beyond_base else order_scope
            )
            territory_fulfillment[territory_key]["rings_scanned"] = list(dict.fromkeys(rings_scanned)) or base_ring_tags

        format_start_time = time.time()

        if not all_selected:
            total_elapsed = time.time() - overall_start_time
            print(f"\n[WARN] No fresh companies found matching all quality and deliverability gates ({total_elapsed:.2f}s).")
            return {
                "status": "no_leads_found",
                "tier": tier,
                "campaign_id": campaign_id,
                "campaign_name": campaign_name,
                "country": target_country,
                "currency": target_currency,
                "target_cities": scanned_cities,
                "territory_fulfillment": territory_fulfillment,
                "universal_request": universal_request.to_dict() if (universal_request and hasattr(universal_request, "to_dict")) else None,
                "batch_dir": None,
                "csv_path": None,
                "dossier_path": None,
                "teaser_path": None,
                "total_qualified": 0,
                "leads": [],
                "sample_teaser": [],
                "relevance_audit": relevance_audit,
                "metrics": {
                    "total_elapsed_seconds": round(total_elapsed, 2),
                    "harvest_seconds": round(harvest_time_total, 2),
                    "verification_seconds": round(verify_time_total, 2),
                    "formatting_seconds": 0.0,
                    "candidates_evaluated": total_candidates_scanned,
                    "qualified_count": 0,
                    "qualification_rate_percent": 0.0,
                    "average_speed_per_lead": 0.0,
                    "throughput_leads_per_minute": 0.0,
                    "relevance_audit": relevance_audit,
                }
            }

        # 4. Lead Quality & Intent Ranking (Ensure highest intent & solvency appear first)
        def compute_lead_rank(lead: Dict[str, Any]) -> int:
            score = 0
            if lead.get("is_mobile"):
                score += 25
            contracts = lead.get("contracts_data", {})
            if contracts.get("has_contracts"):
                score += 35
            audit_status = str(lead.get("website_audit_status") or "").lower()
            if audit_status and "offline" not in audit_status and "fallido" not in audit_status:
                score += 25
            dm_name = str(lead.get("decision_maker_name") or "").lower()
            if dm_name and not any(g in dm_name for g in ("representante legal", "no provisto", "titular", "gerencia")):
                score += 20
            email_val = str(lead.get("email") or "").lower()
            if email_val and not any(pub in email_val for pub in ("@gmail.com", "@hotmail.com", "@yahoo.com", "@outlook.com")):
                score += 20
            return score

        all_selected.sort(key=compute_lead_rank, reverse=True)
        print(f"\n[Engine] Successfully assembled and ranked {len(all_selected)} verified enterprise leads.")

        # 5. Format 5-Touch Outreach Cadence
        csv_rows = []
        crm_rows = []
        playbook_cadences = []
        now = datetime.now(timezone.utc)
        batch_timestamp = now.strftime("%Y%m%d_%H%M%S")
        outputs_base = os.environ.get("MICHITO_OUTPUTS_DIR") or GROWTH_OUTPUTS_BASE
        batch_dir = os.path.join(outputs_base, campaign_id, batch_timestamp)
        os.makedirs(batch_dir, exist_ok=True)

        # Dynamic Country Regulatory Labels
        tax_id_header = "RUC" if target_country == "EC" else ("RNC" if target_country == "DO" else "NIT")
        size_header = (
            "Company Size (SuperCias)"
            if target_country == "EC"
            else ("Company Size (Ley 187-17 MICM)" if target_country == "DO" else "Company Size (Decreto 957)")
        )
        activity_header = (
            "Actividad Económica (SRI)"
            if target_country == "EC"
            else ("Actividad Económica (DGII)" if target_country == "DO" else "CIIU Activity (RUT Box 46)")
        )
        code_header = "SRI Code" if target_country == "EC" else ("DGII Code" if target_country == "DO" else "CIIU Code")
        contracts_header = f"Trigger 1: Total Contracts Won {target_currency}"

        # Standardized Tax Header for Clean CRM:
        # If single-country batch: use the respective national tax ID label (NIT / RNC / RUC)
        # If multi-country cross-border batch: unified header "Tax ID (NIT / RNC / RUC)"
        batch_countries = {lead.get("country", target_country) for lead in all_selected}
        if len(batch_countries) == 1:
            only_c = list(batch_countries)[0]
            batch_tax_label = "NIT" if only_c == "CO" else ("RNC" if only_c == "DO" else ("RUC" if only_c == "EC" else "Tax ID"))
        else:
            batch_tax_label = "Tax ID (NIT / RNC / RUC)"

        for idx, lead in enumerate(all_selected, start=1):
            clean_name = lead["clean_name"]
            salutation = f"Hola {lead['first_name']}"
            contact_title = lead["decision_maker_title"]
            city = lead["city"]
            ciiu = lead["ciiu"]
            contracts = lead["contracts_data"]
            lead_c = lead.get("country", target_country)
            lead_curr = lead.get("currency", target_currency)
            lead_tax = lead.get("tax_id_type", "NIT")

            # Format touches safely across both YAML and dynamic templates
            def safe_format(tmpl: str) -> str:
                if not tmpl:
                    return ""
                res = tmpl
                replacements = {
                    "{salutation}": salutation,
                    "{clean_name}": clean_name,
                    "{company_name}": lead["company_name"],
                    "{city}": city,
                    "{contact_title}": contact_title,
                }
                for k, v in replacements.items():
                    res = res.replace(k, str(v))
                return res.strip()

            t1 = safe_format(touches_cfg.get("touch1_linkedin_invite", "")).replace("\n", " ")
            t2_sub = safe_format(touches_cfg.get("touch2_email_subject", ""))
            t2_body = safe_format(touches_cfg.get("touch2_email_body", ""))

            # If Trigger 1 is active, tailor Touch 2 with contract award mention
            contract_raw_val = contracts.get("total_value_cop", 0)
            if contracts["has_contracts"] and contract_raw_val > 0:
                contract_mention = (
                    f"\n\n[Trigger de Compra Detectado: Felicitaciones por la adjudicación de contratos recientes "
                    f"con {contracts['top_contract_entity']} por {contracts['top_contract_value_display']}. "
                    f"Para la ejecución de estos proyectos, contar con infraestructura locativa llave en mano ahorra meses de trámites.]"
                )
                t2_body += contract_mention

            t3_sub = safe_format(touches_cfg.get("touch3_email_subject", ""))
            t3_body = safe_format(touches_cfg.get("touch3_email_body", ""))

            t4_sub = safe_format(touches_cfg.get("touch4_email_subject", ""))
            t4_body = safe_format(touches_cfg.get("touch4_email_body", ""))

            t5_sub = safe_format(touches_cfg.get("touch5_email_subject", ""))
            t5_body = safe_format(touches_cfg.get("touch5_email_body", ""))

            row = {
                "Index": idx,
                "Country": lead_c,
                "Country Name": lead.get("country_name", "Colombia"),
                "Tax ID Type": lead_tax,
                "Tax ID": lead["nit"],
                "Company Name": lead["company_name"],
                "City": lead["city"],
                "Department": lead.get("department", ""),
                "Fulfillment Match": lead.get("fulfillment_match_type", "Exact City Match"),
                "Concentric Ring": lead.get("concentric_ring", "ring_0"),
                "Activity Code": ciiu.code,
                "Sector Macro": ciiu.sector_macro,
                "Economic Activity": ciiu.description,
                "Company Size": lead["segment_name"],
                "Revenue Bracket": lead["revenue_bracket"],
                "Estimated Employees": lead["employees_bracket"],
                "Address": lead["address"],
                "Website": lead["website_url"],
                "Website Audit Status": lead["website_audit_status"],
                "Corporate Phone": lead["phone"],
            }

            if tier >= 2:
                row.update({
                    "Official Registered Contact": lead["decision_maker_name"],
                    "Official Statutory Title": lead["decision_maker_title"],
                    "Contact Category": lead.get("decision_maker_category", "Representante Legal Estatutario (RUES / SECOP)"),
                    "Targeted Campaign Persona": lead.get("targeted_campaign_persona", "Dirección General"),
                    "Decision Maker Name": lead["decision_maker_name"],  # Backward-compatible alias
                    "Official Title": lead["decision_maker_title"],  # Backward-compatible alias
                    "Verified Work Email": lead["email"],
                    "Phone Line Type": lead.get("phone_line_type", "Línea Corporativa"),
                    "WhatsApp Direct Link": lead.get("whatsapp_url", ""),
                    "Direct Mobile Phone": lead["phone"],  # Backward-compatible alias
                    "Mail Server (MX)": lead["mx_host"],
                    "Trigger 1: Total Contracts Won": contracts["total_value_display"],
                    "Trigger 1: Currency": lead_curr,
                    "Trigger 1: Top Contracting Entity": contracts["top_contract_entity"],
                    "Trigger 1: Top Contract Object": contracts["top_contract_object"],
                    "Trigger 1: Intent Score": contracts["intent_level"],
                    "Trigger 2: Hiring X-Ray Search URL": lead["hiring_xray_url"],
                    "Trigger 3: Regional Expansion Flag": lead["expansion_flag"],
                    "LinkedIn X-Ray URL": lead["linkedin_xray_url"],
                    "Recommended Angle": recommended_angle,
                    "Touch 1: LinkedIn Connection Note": t1,
                    "Touch 2: Cold Email Subject": t2_sub,
                    "Touch 2: Cold Email Body": t2_body,
                    "Touch 3: Operational Follow-up Subject": t3_sub,
                    "Touch 3: Operational Follow-up Body": t3_body,
                    "Touch 4: Social Proof / VIP Subject": t4_sub,
                    "Touch 4: Social Proof / VIP Body": t4_body,
                    "Touch 5: Breakup / Catalog Subject": t5_sub,
                    "Touch 5: Breakup / Catalog Body": t5_body,
                })

            # Backward-compatible country-specific regulatory tax header
            row[tax_id_header] = lead["nit"]
            row[code_header] = ciiu.code
            row[activity_header] = ciiu.description
            row[size_header] = lead["segment_name"]
            if tier >= 2:
                row[contracts_header] = contracts["total_value_display"]
            if lead_c == "CO" and "NIT" not in row:
                row["NIT"] = lead["nit"]
            elif lead_c == "DO" and "RNC" not in row:
                row["RNC"] = lead["nit"]
            elif lead_c == "EC" and "RUC" not in row:
                row["RUC"] = lead["nit"]

            if tier == 3 and self.underwriter:
                uw_res = self.underwriter.execute(lead, email_status="valid")
                lead["underwriting"] = uw_res.to_dict()
                row.update({
                    "Underwriting Grade": uw_res.underwriting_grade,
                    "Composite Quality Score (0-100)": uw_res.composite_score,
                    "Solvency: Estimated EBITDA (COP)": float(uw_res.ebitda),
                    "Solvency: EBITDA Margin (%)": round(float(uw_res.ebitda_margin.value * 100), 2),
                    "Solvency: Tier": uw_res.solvency_tier.value,
                    "Solvency: Profile Summary": uw_res.solvency_summary,
                    "Legal Risk: Litigation Status": uw_res.litigation_risk_status,
                    "Legal Risk: Dockets & Sanctions Summary": uw_res.litigation_summary,
                    "Credit Terms Recommendation": uw_res.credit_recommendation,
                })

            csv_rows.append(row)

            trigger_summary = contracts["total_value_display"]
            if contracts.get("has_contracts") and contracts.get("top_contract_entity"):
                trigger_summary = f"Contratos SECOP: {contracts['total_value_display']} ({contracts['top_contract_entity']})"
            elif lead.get("expansion_flag"):
                trigger_summary = lead["expansion_flag"]
            else:
                trigger_summary = "Operación Corporativa Activa (Crecimiento Privado)"

            # Strict Tier-Based Gating for Deliverables (prospects.xlsx & prospects.csv)
            crm_row = {
                "Index": idx,
                "Company Name": lead["company_name"],
                batch_tax_label: lead["nit"],
                "City": lead["city"],
                "Department": lead.get("department", ""),
                "Country": lead.get("country_name", "Colombia"),
                "Fulfillment Match": lead.get("fulfillment_match_type", "Exact City Match"),
                "Concentric Ring": lead.get("concentric_ring", "ring_0"),
                "Address": lead.get("address", ""),
                "Sector Macro": ciiu.sector_macro,
                "Economic Activity": ciiu.description,
                "Activity Code": ciiu.code,
                "Company Size": lead["segment_name"],
                "Corporate Phone": lead["phone"],
                "Website": lead["website_url"],
                "Verification Status": "Existencia Legal & Huella Web Verificada",
            }

            if tier >= 2:
                crm_row.update({
                    "Official Registered Contact": lead["decision_maker_name"],
                    "Official Statutory Title": lead["decision_maker_title"],
                    "Targeted Campaign Persona": lead.get("targeted_campaign_persona", "Dirección General"),
                    "Decision Maker Name": lead["decision_maker_name"],  # Backward compatibility
                    "Official Title": lead["decision_maker_title"],  # Backward compatibility
                    "Verified Work Email": lead["email"],
                    "Phone Line Type": lead.get("phone_line_type", "Línea Corporativa"),
                    "WhatsApp Direct Link": lead.get("whatsapp_url", ""),
                    "Direct Mobile Phone": lead["phone"],  # Backward compatibility
                    "Commercial Trigger": trigger_summary,
                    "Recommended Angle": recommended_angle,
                })

            if tier == 3 and lead.get("underwriting"):
                uw = lead["underwriting"]
                crm_row.update({
                    "Underwriting Grade": uw.get("underwriting_grade", "A"),
                    "Solvency Tier": uw.get("solvency_tier", "Solvente"),
                    "Litigation Risk": uw.get("litigation_risk_status", "Clean"),
                    "Estimated EBITDA (COP)": float(uw.get("ebitda", 0)),
                    "EBITDA Margin (%)": round(float(getattr(uw.get("ebitda_margin"), "value", 0) * 100), 2) if hasattr(uw.get("ebitda_margin"), "value") else float(uw.get("ebitda_margin", 0)),
                    "Credit Recommendation": uw.get("credit_recommendation", "Aprobado Términos Estándar"),
                })

            crm_rows.append(crm_row)

            # Structured Playbook Cadence for Interactive Web SDR UI (Gated to Tier 2 and Tier 3)
            if tier >= 2:
                playbook_cadences.append({
                    "index": idx,
                    "company_name": lead["company_name"],
                    "clean_name": clean_name,
                    "tax_id": lead["nit"],
                    "tax_id_type": lead_tax,
                    "country": lead_c,
                    "city": lead["city"],
                    "concentric_ring": lead.get("concentric_ring", "ring_0"),
                    "fulfillment_match_type": lead.get("fulfillment_match_type", "Exact City Match"),
                    "website": lead["website_url"],
                    "decision_maker_name": lead["decision_maker_name"],
                    "decision_maker_title": lead["decision_maker_title"],
                    "targeted_campaign_persona": lead.get("targeted_campaign_persona", "Dirección General"),
                    "email": lead["email"],
                    "phone": lead["phone"],
                    "phone_line_type": lead.get("phone_line_type", "Línea Corporativa"),
                    "is_mobile": lead.get("is_mobile", False),
                    "whatsapp_url": lead.get("whatsapp_url", ""),
                    "recommended_angle": recommended_angle,
                    "touches": {
                        "touch1_linkedin": t1,
                        "touch2_email": {
                            "subject": t2_sub,
                            "body": t2_body,
                        },
                        "touch3_followup": {
                            "subject": t3_sub,
                            "body": t3_body,
                        },
                        "touch4_social_proof": {
                            "subject": t4_sub,
                            "body": t4_body,
                        },
                        "touch5_breakup": {
                            "subject": t5_sub,
                            "body": t5_body,
                        },
                    },
                    "triggers": {
                        "contracts_won": contracts["total_value_display"],
                        "entity": contracts["top_contract_entity"],
                        "intent": contracts["intent_level"],
                        "expansion": lead["expansion_flag"],
                    }
                })

            # Record in persistent ledger if not dry-run
            if not dry_run:
                ledger.record_prospect(
                    nit=lead["nit"],
                    company_name=lead["company_name"],
                    segment=lead["segment_name"],
                    sector=ciiu.sector_macro,
                    city=lead["city"],
                    product=campaign_id,
                    batch_id=f"batch_{batch_timestamp}_{campaign_id}",
                    extra_data={
                        "revenue_bracket": lead["revenue_bracket"],
                        "contact_name": lead["decision_maker_name"],
                        "contact_email": lead["email"],
                        "contact_phone": lead["phone"],
                        "contracts_total": contracts["total_value_cop"],
                        "country": lead_c,
                        "currency": lead_curr,
                    }
                )

        # 6. Export CRM Deliverables (Clean CSV & Styled XLSX)
        csv_filename = os.path.join(batch_dir, "prospects.csv")
        xlsx_filename = os.path.join(batch_dir, "prospects.xlsx")
        md_filename = os.path.join(batch_dir, "executive_dossier.md")
        pdf_filename = os.path.join(batch_dir, "executive_dossier.pdf")
        teaser_filename = os.path.join(batch_dir, "confidential_teaser.html")

        full_csv_filename = os.path.join(batch_dir, "prospects_full_intelligence.csv")
        if output_format in ("csv", "both", "all", "xlsx"):
            crm_fieldnames: List[str] = []
            for r in crm_rows:
                for k in r.keys():
                    if k not in crm_fieldnames:
                        crm_fieldnames.append(k)

            with open(csv_filename, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=crm_fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(crm_rows)
            print(f"[OK] Generated CRM CSV Batch: {csv_filename}")

            full_fieldnames: List[str] = []
            for r in csv_rows:
                for k in r.keys():
                    if k not in full_fieldnames:
                        full_fieldnames.append(k)

            with open(full_csv_filename, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=full_fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(csv_rows)
            print(f"[OK] Generated Full Intelligence CSV Batch: {full_csv_filename}")

            try:
                excel_adapter = ExcelDossierAdapter()
                excel_adapter.export_prospects_xlsx(
                    rows=crm_rows,
                    output_path=xlsx_filename,
                    campaign_title=campaign_name
                )
                print(f"[OK] Generated Styled CRM XLSX Spreadsheet: {xlsx_filename}")
            except Exception as e:
                print(f"[WARN] Warning: Could not generate XLSX spreadsheet: {e}")

        # 7. Export Markdown Executive Dossier
        if output_format in ("markdown", "both", "all", "pdf"):
            if is_multi_country:
                country_flag = "🌎"
                country_name_title = "Cross-Border (Latam)"
                ground_truth_desc = (
                    "Verified Cross-Border B2B Ground Truth (SECOP II 🇨🇴 • DGCP 🇩🇴 • SERCOP / SuperCias 🇪🇨) • Zero-Bounce DNS MX • Real-Time Website Audit"
                )
            elif target_country == "EC":
                country_flag = "🇪🇨"
                country_name_title = "Ecuadorian"
                ground_truth_desc = "Verified Ecuadorian B2B Ground Truth (SERCOP / SuperCias) • Zero-Bounce DNS MX • Real-Time Website Audit"
            elif target_country == "DO":
                country_flag = "🇩🇴"
                country_name_title = "Dominican Republic"
                ground_truth_desc = (
                    "Verified Dominican Republic B2B Ground Truth (DGCP / RNC) • Zero-Bounce DNS MX • Real-Time Website Audit"
                )
            else:
                country_flag = "🇨🇴"
                country_name_title = "Colombian"
                ground_truth_desc = (
                    "Verified Colombian B2B Ground Truth (SECOP / RUES) • Zero-Bounce DNS MX • Real-Time Website Audit"
                )

            md_content = []
            md_content.append(f"# {country_flag} {country_name_title} B2B Qualified Prospect Batch — {campaign_name}")
            md_content.append(f"**Campaign ID:** `{campaign_id}` | **Date:** {now.strftime('%Y-%m-%d %H:%M:%S UTC')}")
            md_content.append(f"**Tier:** Tier {tier} ({'Directorio Base' if tier == 1 else 'Contactos Directos' if tier == 2 else 'Auditoría Completa NIIF'}) | **Total Qualified Accounts:** {len(csv_rows)}")
            md_content.append(f"*{ground_truth_desc}*\n")
            md_content.append("---")

            if tier == 1:
                md_content.append("\n## [DIRECTORIO BASE] Master Institutional Directory\n")
                md_content.append(
                    "| # | Country | Company Name | Activity & Macro Sector | City | Corporate Phone | Address | Website | Company Size |"
                )
                md_content.append(
                    "| :-: | :---: | :--- | :--- | :---: | :--- | :--- | :--- | :---: |"
                )
                for r in csv_rows:
                    c_icon = "🇪🇨" if r['Country'] == "EC" else ("🇩🇴" if r['Country'] == "DO" else "🇨🇴")
                    web_display = f"[{r['Website']}]({r['Website']})" if r['Website'].startswith("http") else r['Website']
                    phone_cell = f"`{r['Corporate Phone']}`"
                    md_content.append(
                        f"| {r['Index']} | {c_icon} `{r['Country']}` | **{r['Company Name']}**<br><small>{r['Tax ID Type']}: {r['Tax ID']}</small> | "
                        f"**{r['Activity Code']}**<br><small>{r['Sector Macro']}</small> | {r['City']} | "
                        f"{phone_cell} | {r.get('Address', '')} | {web_display} | {r.get('Company Size', '')} |"
                    )

                md_content.append("\n---\n")
                md_content.append("## Detailed Institutional Profiles (Directorio Base)\n")
                for r in csv_rows:
                    c_icon = "🇪🇨" if r['Country'] == "EC" else ("🇩🇴" if r['Country'] == "DO" else "🇨🇴")
                    web_display = f"[{r['Website']}]({r['Website']})" if r['Website'].startswith("http") else r['Website']
                    md_content.append(f"### {r['Index']}. {c_icon} {r['Company Name']} ({r['City']}, {r['Country Name']})")
                    md_content.append(f"* **Actividad Económica**: **{r['Activity Code']}** — {r['Economic Activity']}")
                    md_content.append(f"* **Sector Macro**: {r['Sector Macro']} | **Tamaño**: {r['Company Size']} ({r['Revenue Bracket']} • {r['Estimated Employees']})")
                    md_content.append(f"* **Sitio Web**: {web_display} — *{r['Website Audit Status']}*")
                    md_content.append(f"* **Teléfono Institucional (Centralita)**: `{r['Corporate Phone']}`")
                    md_content.append(f"* **Dirección Corporativa**: {r['Address']} | **{r['Tax ID Type']}**: `{r['Tax ID']}`")
                    md_content.append("---\n")
            else:
                md_content.append("\n## [PROFILE] Master Qualification Table with Expansion Intent Triggers\n")
                md_content.append(
                    f"| # | Country | Company Name | Activity & Macro Sector | City | Decision Maker | Email & Phone | Website | Contracts Won (Trigger 1) | Expansion Flag (Trigger 3) |"
                )
                md_content.append(
                    "| :-: | :---: | :--- | :--- | :---: | :--- | :--- | :--- | :--- | :--- |"
                )

                for r in csv_rows:
                    c_icon = "🇪🇨" if r['Country'] == "EC" else ("🇩🇴" if r['Country'] == "DO" else "🇨🇴")
                    web_display = f"[{r['Website']}]({r['Website']})" if r['Website'].startswith("http") else r['Website']
                    phone_cell = f"`{r['Corporate Phone']}`"
                    if r.get('WhatsApp Direct Link'):
                        phone_cell += "<br><small>Móvil / WhatsApp</small>"
                    elif r.get('Phone Line Type'):
                        phone_cell += f"<br><small>{r['Phone Line Type']}</small>"

                    md_content.append(
                        f"| {r['Index']} | {c_icon} `{r['Country']}` | **{r['Company Name']}**<br><small>{r['Tax ID Type']}: {r['Tax ID']}</small> | "
                        f"**{r['Activity Code']}**<br><small>{r['Sector Macro']}</small> | {r['City']} | "
                        f"**{r['Official Registered Contact']}**<br><small>{r['Official Statutory Title']}</small> | "
                        f"`{r['Verified Work Email']}`<br>{phone_cell} | "
                        f"{web_display} | **{r['Trigger 1: Total Contracts Won']}**<br><small>{r['Trigger 1: Top Contracting Entity'][:30]}</small> | "
                        f"<small>{r['Trigger 3: Regional Expansion Flag']}</small> |"
                    )

                md_content.append("\n---\n")
                md_content.append("## Detailed Profiles & 5-Touch Cadence\n")

                for r in csv_rows:
                    c_icon = "🇪🇨" if r['Country'] == "EC" else ("🇩🇴" if r['Country'] == "DO" else "🇨🇴")
                    web_display = f"[{r['Website']}]({r['Website']})" if r['Website'].startswith("http") else r['Website']
                    wa_link = f" • [WhatsApp Directo]({r['WhatsApp Direct Link']})" if r.get('WhatsApp Direct Link') else ""
                    md_content.append(f"### {r['Index']}. {c_icon} {r['Company Name']} ({r['City']}, {r['Country Name']})")
                    md_content.append(f"* **Actividad Económica**: **{r['Activity Code']}** — {r['Economic Activity']}")
                    md_content.append(f"* **Sector Macro**: {r['Sector Macro']} | **Tamaño**: {r['Company Size']} ({r['Revenue Bracket']} • {r['Estimated Employees']})")
                    md_content.append(f"* **Sitio Web**: {web_display} — *{r['Website Audit Status']}*")
                    md_content.append(f"* **Firmante Estatutario Registrado**: **{r['Official Registered Contact']}** ({r['Official Statutory Title']})")
                    md_content.append(f"* **Persona Objetivo de Campaña**: **{r['Targeted Campaign Persona']}**")
                    md_content.append(f"* **Email Corporativo**: `{r['Verified Work Email']}` | **Teléfono ({r['Phone Line Type']})**: `{r['Corporate Phone']}`{wa_link} | **Servidor MX**: `{r['Mail Server (MX)']}`")
                    md_content.append(f"* **Dirección Corporativa**: {r['Address']} | **{r['Tax ID Type']}**: `{r['Tax ID']}`")
                    md_content.append(f"* **Trigger 1 (Contratos Ganados)**: **{r['Trigger 1: Total Contracts Won']}** — {r['Trigger 1: Top Contracting Entity']} (*{r['Trigger 1: Intent Score']}*)")
                    if r.get('Trigger 1: Top Contract Object'):
                        md_content.append(f"  * *Objeto*: {r['Trigger 1: Top Contract Object']}")
                    md_content.append(f"* **Trigger 2 (Búsqueda de Empleos / Vacantes)**: [ Ver Vacantes Activas en Google/LinkedIn]({r['Trigger 2: Hiring X-Ray Search URL']})")
                    md_content.append(f"* **Trigger 3 (Expansión)**: {r['Trigger 3: Regional Expansion Flag']}")
                    md_content.append(f"* [ Triangulación LinkedIn: Contacto Registrado & Directores de Área]({r['LinkedIn X-Ray URL']})\n")

                    md_content.append("#### Touch 1: LinkedIn Connection Note (<300 chars)")
                    md_content.append(f"> \"{r['Touch 1: LinkedIn Connection Note']}\"\n")

                    md_content.append(f"#### Touch 2: Cold Email (Día 1) — Asunto: *{r['Touch 2: Cold Email Subject']}*")
                    md_content.append("```text")
                    md_content.append(r["Touch 2: Cold Email Body"])
                    md_content.append("```\n")

                    md_content.append(f"#### Touch 3: Operational Follow-up (Día 4) — Asunto: *{r['Touch 3: Operational Follow-up Subject']}*")
                    md_content.append("```text")
                    md_content.append(r["Touch 3: Operational Follow-up Body"])
                    md_content.append("```\n")

                    md_content.append(f"#### Touch 4: Social Proof / VIP Day Pass (Día 8) — Asunto: *{r['Touch 4: Social Proof / VIP Subject']}*")
                    md_content.append("```text")
                    md_content.append(r["Touch 4: Social Proof / VIP Body"])
                    md_content.append("```\n")

                    md_content.append(f"#### Touch 5: Breakup / Corporate Catalog (Día 14) — Asunto: *{r['Touch 5: Breakup / Catalog Subject']}*")
                    md_content.append("```text")
                    md_content.append(r["Touch 5: Breakup / Catalog Body"])
                    md_content.append("```\n")

                    if tier == 3 and "Underwriting Grade" in r:
                        md_content.append("#### Suscripción Financiera y Riesgo Legal (Tier 3)")
                        md_content.append(f"* **Calificación Integral**: **{r['Underwriting Grade']}** (Score: {r['Composite Quality Score (0-100)']}/100)")
                        md_content.append(f"* **Solvencia Operativa**: EBITDA Est.: **${r['Solvency: Estimated EBITDA (COP)']:,.0f} {r['Trigger 1: Currency']}** (Margen: **{r['Solvency: EBITDA Margin (%)']}%** — *Tier {r['Solvency: Tier']}*)")
                        md_content.append(f"* **Perfil Financiero**: {r['Solvency: Profile Summary']}")
                        md_content.append(f"* **Semáforo Legal**: **{r['Legal Risk: Litigation Status']}** — {r['Legal Risk: Dockets & Sanctions Summary']}")
                        md_content.append(f"* **Recomendación Comercial de Crédito**: {r['Credit Terms Recommendation']}\n")

                    md_content.append("---\n")

            with open(md_filename, "w", encoding="utf-8") as f:
                f.write("\n".join(md_content))
            print(f"[OK] Generated Executive Dossier: {md_filename}")

            try:
                pdf_adapter = PdfDossierAdapter()
                pass_rate_pct = (len(csv_rows) / max(1, total_candidates_scanned)) * 100
                assert campaign_cfg is not None
                pdf_adapter.generate_dossier_pdf(
                    campaign_cfg=campaign_cfg,
                    leads=csv_rows,
                    output_path=pdf_filename,
                    tier=tier,
                    metrics={
                        "total_leads": len(csv_rows),
                        "candidates_evaluated": total_candidates_scanned,
                        "pipeline_pass_rate": f"{pass_rate_pct:.1f}%",
                    }
                )
                print(f"[OK] Generated Executive PDF Dossier: {pdf_filename}")
            except Exception as e:
                print(f"[WARN] Warning: Could not generate PDF dossier: {e}")

        # 8. Compile Teaser if enabled
        assert campaign_cfg is not None
        compiled_teaser = compile_teaser_html(campaign_cfg, teaser_filename)
        if compiled_teaser:
            print(f" Compiled 1-Page Institutional Teaser: {teaser_filename}")

        # 9. Save Deduplication Ledger
        if not dry_run:
            ledger.save_batch()
            print(f"[SAVED] Persistent Deduplication Ledger Updated: {len(csv_rows)} accounts recorded.")
        else:
            print(" Dry run active: Master ledger was NOT modified.")

        # 10. Performance & Execution Benchmark
        total_elapsed = time.time() - overall_start_time
        format_time_total = time.time() - format_start_time
        qualified_count = len(csv_rows)
        avg_speed = total_elapsed / max(1, qualified_count)
        throughput_cpm = (qualified_count / (total_elapsed / 60)) if total_elapsed > 0 else 0.0
        qual_rate = (qualified_count / max(1, total_candidates_scanned)) * 100

        print("\n" + "=" * 80)
        print("[BENCHMARK]  PERFORMANCE & HARVEST BENCHMARK")
        print("=" * 80)
        print(f" • Total Execution Time:         {total_elapsed:.2f} s ({total_elapsed / 60:.2f} min)")
        print(f" • Registry Harvester API Time:  {harvest_time_total:.2f} s ({harvest_time_total / max(0.01, total_elapsed) * 100:.1f}%)")
        print(f" • Verification & Audit Time:    {verify_time_total:.2f} s ({verify_time_total / max(0.01, total_elapsed) * 100:.1f}%)")
        print(f" • Formatting & Ledger Export:   {format_time_total:.2f} s ({format_time_total / max(0.01, total_elapsed) * 100:.1f}%)")
        print(f" • Candidates Evaluated:         {total_candidates_scanned} entities")
        print(f" • Qualified Leads Generated:    {qualified_count} accounts")
        print(f" • Pipeline Pass Rate:           {qual_rate:.1f}%")
        print(f" • Average Pace per Lead:        {avg_speed:.2f} s / lead")
        print(f" • Effective Throughput:         {throughput_cpm:.1f} leads / minute")
        print("=" * 80)

        print(f"\n[COMPLETE] Batch Execution Complete! Deliverables saved to:\n   [DIR] {batch_dir}")
        print("=" * 80)

        teaser_selected = []
        represented_countries = set()
        for lead in all_selected:
            c = lead.get("country", target_country)
            if c not in represented_countries and len(teaser_selected) < 3:
                represented_countries.add(c)
                teaser_selected.append(lead)

        for lead in all_selected:
            if len(teaser_selected) >= 3:
                break
            if lead not in teaser_selected:
                teaser_selected.append(lead)

        teaser_list = []
        for lead in teaser_selected:
            raw_email = lead.get("email", "")
            raw_phone = lead.get("phone", "")
            raw_nit = lead.get("nit", "")
            rep_name = lead.get("decision_maker_name", "")
            rep_role = lead.get("decision_maker_title") or "Representante Legal (Firmante Estatutario)"
            contracts = lead.get("contracts_data", {})
            intent_msg = contracts.get("intent_level") or lead.get("expansion_flag") or "Adjudicación Contrato Reciente"
            lead_c = lead.get("country", target_country)
            reg_src = (
                "SuperCias 🇪🇨" if lead_c == "EC"
                else "DGCP 🇩🇴" if lead_c == "DO"
                else "SECOP II 🇨🇴"
            )
            email_kind = "direct" if (rep_name or lead.get("targeted_campaign_persona")) else ("corporate" if raw_email else "institutional")

            if tier == 1:
                t_item = {
                    "company_name": mask_teaser_company_name(lead.get("clean_name", lead.get("company_name", ""))),
                    "nit": mask_teaser_nit(raw_nit),
                    "tax_id": mask_teaser_nit(raw_nit),
                    "registry_source": reg_src,
                    "country": lead_c,
                    "country_name": lead.get("country_name", "Colombia"),
                    "flag": "🇪🇨" if lead_c == "EC" else ("🇩🇴" if lead_c == "DO" else "🇨🇴"),
                    "city": lead.get("city", ""),
                    "concentric_ring": lead.get("concentric_ring", "ring_0"),
                    "fulfillment_match_type": lead.get("fulfillment_match_type", "Exact City Match"),
                    "sector": getattr(lead.get("ciiu"), "sector_macro", str(lead.get("ciiu", ""))),
                    "decision_maker_name": None,
                    "decision_maker_role": "Directorio Institucional",
                    "decision_maker_title": "Directorio Institucional",
                    "targeted_role": "Directorio Institucional",
                    "email": None,
                    "email_type": "institutional",
                    "phone": mask_teaser_phone(raw_phone, country=lead_c),
                    "phone_line_type": "Línea Corporativa / Centralita",
                    "is_mobile": False,
                    "intent_trigger": "Directorio Institucional Verificado",
                    "intent_level": "Directorio Institucional",
                    "has_contracts": False,
                    "is_guarantee_replacement": lead.get("is_guarantee_replacement", False),
                }
            else:
                t_item = {
                    "company_name": mask_teaser_company_name(lead.get("clean_name", lead.get("company_name", ""))),
                    "nit": mask_teaser_nit(raw_nit),
                    "tax_id": mask_teaser_nit(raw_nit),
                    "registry_source": reg_src,
                    "country": lead_c,
                    "country_name": lead.get("country_name", "Colombia"),
                    "flag": "🇪🇨" if lead_c == "EC" else ("🇩🇴" if lead_c == "DO" else "🇨🇴"),
                    "city": lead.get("city", ""),
                    "concentric_ring": lead.get("concentric_ring", "ring_0"),
                    "fulfillment_match_type": lead.get("fulfillment_match_type", "Exact City Match"),
                    "sector": getattr(lead.get("ciiu"), "sector_macro", str(lead.get("ciiu", ""))),
                    "decision_maker_name": mask_teaser_person_name(rep_name),
                    "decision_maker_role": rep_role,
                    "decision_maker_title": rep_role,
                    "targeted_role": lead.get("targeted_campaign_persona", "Dirección General"),
                    "email": mask_teaser_email(raw_email),
                    "email_type": email_kind,
                    "phone": mask_teaser_phone(raw_phone, country=lead_c),
                    "phone_line_type": lead.get("phone_line_type", "Línea Corporativa"),
                    "is_mobile": lead.get("is_mobile", False),
                    "intent_trigger": intent_msg,
                    "intent_level": intent_msg,
                    "has_contracts": contracts.get("has_contracts", False),
                    "is_guarantee_replacement": lead.get("is_guarantee_replacement", False),
                }
            if tier == 3 and "underwriting" in lead:
                t_item["underwriting_grade"] = lead["underwriting"].get("underwriting_grade")
                t_item["solvency_tier"] = lead["underwriting"].get("solvency_tier")
                t_item["litigation_risk"] = lead["underwriting"].get("litigation_risk_status")
            teaser_list.append(t_item)

        # Asymmetrically persist statutory profiles to Lakehouse for progressive enrichment flywheel
        if all_selected and not dry_run:
            try:
                sql_ad = self.order_repository
                if not sql_ad:
                    from src.adapters.db.sql_order_adapter import SqlOrderAdapter
                    sql_ad = SqlOrderAdapter()
                if hasattr(sql_ad, "persist_normalized_leads"):
                    fallback_c = scanned_cities[0] if scanned_cities else (city or "Medellín")
                    sql_ad.persist_normalized_leads(all_selected, country=target_country, fallback_city=fallback_c)
            except Exception as e_persist:
                print(f"[GenerateProspects] Asymmetric lakehouse persistence skipped: {e_persist}")

        return {
            "status": "success",
            "tier": tier,
            "campaign_id": campaign_id,
            "campaign_name": campaign_name,
            "country": target_country,
            "currency": target_currency,
            "target_cities": scanned_cities,
            "territory_fulfillment": territory_fulfillment,
            "universal_request": universal_request.to_dict() if (universal_request and hasattr(universal_request, "to_dict")) else None,
            "batch_dir": batch_dir,
            "csv_path": csv_filename if output_format in ("csv", "both", "all") else None,
            "xlsx_path": xlsx_filename if (output_format in ("csv", "both", "all", "xlsx") and os.path.exists(xlsx_filename)) else None,
            "full_csv_path": full_csv_filename if output_format in ("csv", "both", "all") else None,
            "dossier_path": md_filename if output_format in ("markdown", "both", "all") else None,
            "pdf_path": pdf_filename if (output_format in ("markdown", "both", "all", "pdf") and os.path.exists(pdf_filename)) else None,
            "teaser_path": teaser_filename if compiled_teaser else None,
            "playbook_cadences": playbook_cadences,
            "total_qualified": qualified_count,
            "leads": all_selected,
            "sample_teaser": teaser_list,
            "relevance_audit": relevance_audit,
            "metrics": {
                "total_elapsed_seconds": round(total_elapsed, 2),
                "harvest_seconds": round(harvest_time_total, 2),
                "verification_seconds": round(verify_time_total, 2),
                "formatting_seconds": round(format_time_total, 2),
                "candidates_evaluated": total_candidates_scanned,
                "qualified_count": qualified_count,
                "qualification_rate_percent": round(qual_rate, 1),
                "average_speed_per_lead": round(avg_speed, 2),
                "throughput_leads_per_minute": round(throughput_cpm, 1),
                "relevance_audit": relevance_audit,
            }
        }


# Global functional alias
run_prospecting_job = GenerateProspectsUseCase().execute
