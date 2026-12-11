"""
Website Content Auditor & Quality Gate
Verifies that a candidate company website is an active, legitimate marketing portal,
detecting and rejecting domain parking pages, cPanel placeholders, webmail login portals,
and unrelated holding/vendor domains.
"""

import re
import ssl
import urllib.parse
import urllib.request
from typing import Tuple, Dict, Any, Optional, List, Set
import concurrent.futures

PARKING_SIGNATURES = [
    r"future home of something",
    r"under construction",
    r"p[aá]gina en construcci[oó]n",
    r"sitio en construcci[oó]n",
    r"este servidor no es el sitio",
    r"no es el sitio que buscas",
    r"cpanel",
    r"webmail login",
    r"default web site page",
    r"domain for sale",
    r"sedoparking",
    r"godaddy",
    r"suspended domain",
    r"account suspended",
    r"site under development",
    r"apache2 ubuntu default page",
    r"welcome to nginx",
    r"casino online",
    r"apuestas deportivas",
    r"free spins",
    r"slot games",
    r"bahis",
]

NON_CORPORATE_DOMAINS = {
    "gmail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "yahoo.es",
    "icloud.com", "msn.com", "protonmail.com", "proton.me", "aol.com", "zoho.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com", "tiktok.com", "youtube.com",
    "linktr.ee", "blogspot.com", "wordpress.com", "wixsite.com", "google.com",
}

HIJACKED_DOMAIN_PATTERNS = re.compile(
    r"(?:casino|poker|slot|gambl|bahis|padisah|bet\d+|apuesta|porn|xxx|escort|viagra|cialis)",
    re.IGNORECASE,
)


class WebsiteAuditor:
    """
    Audits candidate URLs to ensure high data fidelity for B2B intelligence dossiers.
    """

    def __init__(self, timeout: float = 4.5):
        self.timeout = timeout
        self.ssl_context = ssl.create_default_context()
        self.ssl_context.check_hostname = False
        self.ssl_context.verify_mode = ssl.CERT_NONE
        self._cache: dict = {}
        self._contacts_cache: dict = {}
        self._evidence_cache: dict = {}
        self.last_extracted_contacts: Dict[str, Any] = {}
        self.last_extracted_evidence: Dict[str, str] = {}

    @staticmethod
    def extract_business_evidence_from_html(raw_html: str) -> Dict[str, str]:
        """
        Extracts clean business evidence (<title>, <meta description>, <h1> headings,
        and a ~400-char visible body snippet) from already-downloaded HTML at zero extra HTTP cost.
        """
        evidence = {
            "site_title": "",
            "meta_description": "",
            "h1_headings": "",
            "business_snippet": "",
            "business_summary": "",
            "footer_snippet": "",
            "verification_text": "",
        }
        if not raw_html:
            return evidence

        import html as html_lib

        # 1. Title
        m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.IGNORECASE | re.DOTALL)
        if m_title:
            evidence["site_title"] = re.sub(r"\s+", " ", html_lib.unescape(m_title.group(1))).strip()[:140]

        # 2. Meta description / og:description
        m_meta = re.search(
            r'<meta[^>]+(?:name=["\']description["\']|property=["\']og:description["\'])[^>]+content=["\'](.*?)["\']',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not m_meta:
            m_meta = re.search(
                r'<meta[^>]+content=["\'](.*?)["\'][^>]+(?:name=["\']description["\']|property=["\']og:description["\'])',
                raw_html,
                flags=re.IGNORECASE | re.DOTALL,
            )
        if m_meta:
            evidence["meta_description"] = re.sub(r"\s+", " ", html_lib.unescape(m_meta.group(1))).strip()[:260]

        # 3. H1 headings (up to 3)
        h1s = re.findall(r"<h1[^>]*>(.*?)</h1>", raw_html, flags=re.IGNORECASE | re.DOTALL)
        clean_h1s = []
        for h in h1s[:3]:
            txt = re.sub(r"<[^>]+>", " ", h)
            txt = re.sub(r"\s+", " ", html_lib.unescape(txt)).strip()
            if txt and len(txt) >= 3:
                clean_h1s.append(txt[:100])
        evidence["h1_headings"] = " | ".join(clean_h1s)[:220]

        # 3b. Footer text (highest signal for NIT/RNC/RUC, city, country, and legal entity name)
        m_footer = re.search(r"<footer[^>]*>(.*?)</footer>", raw_html, flags=re.IGNORECASE | re.DOTALL)
        footer_text = ""
        if m_footer:
            f_raw = re.sub(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", " ", m_footer.group(1), flags=re.IGNORECASE | re.DOTALL)
            f_raw = re.sub(r"<[^>]+>", " ", f_raw)
            footer_text = re.sub(r"\s+", " ", html_lib.unescape(f_raw)).strip()[:500]

        # 4. Visible body text snippet (strip scripts, styles, noscript, svg, iframe)
        cleaned = re.sub(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", html_lib.unescape(cleaned)).strip()
        evidence["business_snippet"] = cleaned[:400]
        evidence["footer_snippet"] = footer_text or (cleaned[-500:] if len(cleaned) > 500 else cleaned)
        evidence["verification_text"] = (
            f"{cleaned[:3500]} {cleaned[-2500:]}" if len(cleaned) > 6000 else cleaned
        )

        parts = [p for p in (evidence["site_title"], evidence["meta_description"], evidence["h1_headings"]) if p]
        evidence["business_summary"] = " — ".join(parts)[:420] if parts else evidence["business_snippet"][:300]
        return evidence

    @staticmethod
    def is_placeholder_or_foreign_phone(raw_phone: str, country_hint: str = "CO") -> bool:
        """
        Returns True if a scraped phone/tel: value is a template placeholder (e.g. +15552346789,
        1234567, 0000000, 1111111, 9999999) or an explicit foreign country code mismatched
        with `country_hint`.
        """
        if not raw_phone:
            return True
        s = raw_phone.strip()
        digits = re.sub(r"\D", "", s)
        if len(digits) < 7 or len(digits) > 15:
            return True

        # Fictional North American 555 exchanges (e.g. +15552346789, 555-0199)
        if digits.startswith("1555") or digits.startswith("555") or re.match(r"^1\d{3}555\d{4}$", digits):
            return True

        # Repeating-digit or trivial alternating dummies (0000000, 1111111, 9999999, 0101010)
        if len(set(digits[-7:])) <= 2:
            return True

        # Obvious sequential or WordPress/Wix template phone numbers
        dummy_sequences = (
            "1234567", "2345678", "3456789", "0123456",
            "7654321", "9876543", "5551234", "5550100", "5550199",
        )
        if any(seq in digits for seq in dummy_sequences):
            return True

        # Country-prefix validation for explicit international prefixes or mismatched NANP/LATAM numbers
        c = (country_hint or "").strip().upper()
        has_plus = s.startswith("+")
        if c == "CO":
            if has_plus and not digits.startswith("57"):
                return True
            if not has_plus and len(digits) == 11 and digits.startswith("1"):
                return True
        elif c == "DO":
            if has_plus:
                if not (digits.startswith("1809") or digits.startswith("1829") or digits.startswith("1849")):
                    return True
            else:
                if digits.startswith(("57", "593", "52", "34")) and len(digits) >= 11:
                    return True
                if len(digits) == 11 and digits.startswith("1") and not digits.startswith(("1809", "1829", "1849")):
                    return True
        elif c == "EC":
            if has_plus and not digits.startswith("593"):
                return True
            if not has_plus and digits.startswith(("57", "52", "34")) and len(digits) >= 11:
                return True
        elif c == "MX":
            if has_plus and not digits.startswith("52"):
                return True
        elif c == "PE":
            if has_plus and not digits.startswith("51"):
                return True
        elif c == "CL":
            if has_plus and not digits.startswith("56"):
                return True

        return False

    @staticmethod
    def extract_contacts_from_html(html: str, target_domain: str = "", country_hint: str = "CO") -> Dict[str, Any]:
        """
        Extracts corporate emails, WhatsApp links, and direct telephone numbers from raw HTML.
        Categorizes inboxes by commercial intent (sales, procurement, executive, general)
        and normalizes multi-country phone numbers across Colombia 🇨🇴, Dominican Republic 🇩🇴, and Ecuador 🇪🇨.
        Filters out static asset files, third-party libraries, and boilerplate placeholders.
        """
        contacts: Dict[str, Any] = {
            "emails": [],
            "phones": [],
            "whatsapp": "",
            "primary_email": None,
            "primary_phone": None,
            "sales_emails": [],
            "procurement_emails": [],
            "executive_emails": [],
            "general_emails": [],
            "additional_emails": [],
            "additional_phones": [],
            "mobile_phones": [],
            "landline_phones": [],
        }
        if not html:
            return contacts

        # Auto-infer country_hint from ccTLD when target_domain clearly belongs to DO/EC/MX/PE/CL
        eff_country = (country_hint or "CO").strip().upper()
        t_dom_check = (target_domain or "").strip().lower()
        if t_dom_check.endswith((".com.do", ".do")):
            eff_country = "DO"
        elif t_dom_check.endswith((".com.ec", ".ec")):
            eff_country = "EC"
        elif t_dom_check.endswith((".com.mx", ".mx")):
            eff_country = "MX"
        elif t_dom_check.endswith((".com.pe", ".pe")):
            eff_country = "PE"
        elif t_dom_check.endswith(".cl"):
            eff_country = "CL"
        country_hint = eff_country

        # 1. WhatsApp extraction (highest intent)
        wa_patterns = [
            r"(?:wa\.me/|api\.whatsapp\.com/send\?(?:[^\"'>]*&)?phone=|\+?whatsapp[^\d]{0,5})([0-9]{10,14})",
            r'href=["\'](?:https?://)?wa\.me/([0-9]+)',
            r'href=["\'](?:https?://)?api\.whatsapp\.com/send\?(?:[^"\'>]*&)?phone=([0-9]+)',
            r'data-phone=["\'](\+?[0-9]{10,14})["\']',
            r'data-whatsapp=["\'](\+?[0-9]{10,14})["\']',
        ]
        wa_num = None
        for pat in wa_patterns:
            m = re.search(pat, html, flags=re.IGNORECASE)
            if m:
                raw_cand = m.group(1).strip().lstrip("+")
                if len(raw_cand) >= 10:
                    wa_num = raw_cand
                    break

        if wa_num:
            formatted_wa = f"+{wa_num}"
            if not WebsiteAuditor.is_placeholder_or_foreign_phone(formatted_wa, country_hint=country_hint):
                contacts["whatsapp"] = formatted_wa
                if formatted_wa not in contacts["phones"]:
                    contacts["phones"].append(formatted_wa)
                if formatted_wa not in contacts["mobile_phones"]:
                    contacts["mobile_phones"].append(formatted_wa)
                contacts["primary_phone"] = formatted_wa

        # 2. Email extraction & Intent classification
        raw_emails = re.findall(r"\b[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\b", html)
        invalid_email_tokens = (
            "example.com", "domain.com", "email.com", "yourname", "test.com", "ejemplo.com",
            "yoursite.com", "tudominio.com", "empresa.com",
            ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js",
            "wixpress", "sentry", "cloudflare", "bootstrap", "schema.org", "w3.org",
            "wordpress", "shopify", "elementor", "google", "apple", "facebook",
            "twimg", "gravatar", "github", "hubspot"
        )
        seen_emails: Set[str] = set()
        for em in raw_emails:
            em_clean = em.lower().strip().rstrip(".")
            if any(inv in em_clean for inv in invalid_email_tokens):
                continue
            if em_clean.startswith(("u00", "xxx", "user@", "name@", "info@domain", "email@", "example@", "test@", "demo@", "placeholder@", "correo@empresa", "tu@")):
                continue
            # Reject npm/semver tokens (e.g. intl-segmenter@11.7.10) by requiring alphabetic TLD
            tld = em_clean.rsplit(".", 1)[-1] if "." in em_clean else ""
            if not re.match(r"^[a-z]{2,10}$", tld):
                continue
            if em_clean not in seen_emails:
                seen_emails.add(em_clean)
                contacts["emails"].append(em_clean)

                # Intent classification
                if any(em_clean.startswith(p) for p in ("ventas@", "comercial@", "cotizacion@", "cotizaciones@", "pedidos@", "sales@")):
                    contacts["sales_emails"].append(em_clean)
                elif any(em_clean.startswith(p) for p in ("compras@", "proveedores@", "licitaciones@", "adquisiciones@", "procurement@")):
                    contacts["procurement_emails"].append(em_clean)
                elif any(em_clean.startswith(p) for p in ("gerencia@", "direccion@", "director@", "presidencia@", "ceo@")):
                    contacts["executive_emails"].append(em_clean)
                else:
                    contacts["general_emails"].append(em_clean)

        # Prioritize matching domain emails if available
        domain_matched = []
        if target_domain:
            t_dom = target_domain.lower().replace("www.", "")
            domain_matched = [e for e in contacts["emails"] if t_dom in e]

        # Select primary email: preferred sales -> general -> domain matched -> first discovered
        candidates_for_primary = contacts["sales_emails"] or contacts["general_emails"] or domain_matched or contacts["emails"]
        if candidates_for_primary:
            # If domain match exists among candidates, prioritize it
            dom_matches = [e for e in candidates_for_primary if target_domain and target_domain.replace("www.", "") in e]
            contacts["primary_email"] = dom_matches[0] if dom_matches else candidates_for_primary[0]

        # Additional emails (distinct secondary emails)
        contacts["additional_emails"] = [e for e in contacts["emails"] if e != contacts["primary_email"]]

        # 3. Direct Phone Extraction (Multi-Country: CO 🇨🇴, DO 🇩🇴, EC 🇪🇨)
        # Strip inline <script>/<style> blocks so JS timestamps & CSS IDs never masquerade as phone numbers
        phone_html = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html, flags=re.IGNORECASE | re.DOTALL)
        tel_links = re.findall(r'href=["\']tel:([+0-9\s.-]+)["\']', phone_html, flags=re.IGNORECASE)
        for t in tel_links:
            clean_t = re.sub(r"[^\d+]", "", t)
            if (
                len(clean_t) >= 7
                and not WebsiteAuditor.is_placeholder_or_foreign_phone(clean_t, country_hint=country_hint)
                and clean_t not in contacts["phones"]
            ):
                contacts["phones"].append(clean_t)

        # 3.1 Colombia 🇨🇴: Mobiles (+57 3xx xxx xxxx) and PBX (+57 60x xxx xxxx)
        # Require explicit +57 prefix on non-CO sites so 10-digit numbers in DO/EC pages never match as CO phones
        co_mobile_pattern = (
            r"(?:^|[^\d])(?:\+?57[\s.-]?)?(3[0-2]\d[\s.-]?\d{3}[\s.-]?\d{4})(?:[^\d]|$)"
            if country_hint == "CO"
            else r"(?:^|[^\d])\+57[\s.-]?(3[0-2]\d[\s.-]?\d{3}[\s.-]?\d{4})(?:[^\d]|$)"
        )
        co_mobiles = re.findall(co_mobile_pattern, phone_html)
        for m in co_mobiles:
            digits = re.sub(r"\D", "", m)
            if len(digits) == 10 and digits.startswith("3"):
                formatted = f"+57 {digits}"
                if WebsiteAuditor.is_placeholder_or_foreign_phone(formatted, country_hint=country_hint):
                    continue
                if formatted not in contacts["phones"]:
                    contacts["phones"].append(formatted)
                if formatted not in contacts["mobile_phones"]:
                    contacts["mobile_phones"].append(formatted)

        co_landline_pattern = (
            r"(?:^|[^\d])(?:\+?57[\s.-]?)?(60[1-8][\s.-]?\d{7})(?:[^\d]|$)"
            if country_hint == "CO"
            else r"(?:^|[^\d])\+57[\s.-]?(60[1-8][\s.-]?\d{7})(?:[^\d]|$)"
        )
        co_landlines = re.findall(co_landline_pattern, phone_html)
        for l in co_landlines:
            digits = re.sub(r"\D", "", l)
            if len(digits) == 10 and digits.startswith("60"):
                formatted = f"+57 {digits}"
                if WebsiteAuditor.is_placeholder_or_foreign_phone(formatted, country_hint=country_hint):
                    continue
                if formatted not in contacts["phones"]:
                    contacts["phones"].append(formatted)
                if formatted not in contacts["landline_phones"]:
                    contacts["landline_phones"].append(formatted)

        # 3.2 Dominican Republic 🇩🇴: (809, 829, 849)
        dr_phones = re.findall(r"(?:^|[^\d])(?:\+?1[\s.-]?)?\(?(8[024]9)\)?[\s.-]?(\d{3})[\s.-]?(\d{4})(?:[^\d]|$)", phone_html)
        for p1, p2, p3 in dr_phones:
            formatted = f"+1 {p1} {p2} {p3}"
            if WebsiteAuditor.is_placeholder_or_foreign_phone(formatted, country_hint=country_hint):
                continue
            if formatted not in contacts["phones"]:
                contacts["phones"].append(formatted)
            if formatted not in contacts["mobile_phones"]:
                contacts["mobile_phones"].append(formatted)

        # 3.3 Ecuador 🇪🇨: Mobile (+593 9xx xxx xxx) and PBX (+593 2/4 xxx xxxx)
        ec_mobiles = re.findall(r"(?:^|[^\d])(?:\+?593[\s.-]?|0)(9\d)[\s.-]?(\d{3})[\s.-]?(\d{4})(?:[^\d]|$)", phone_html)
        for p1, p2, p3 in ec_mobiles:
            formatted = f"+593 {p1} {p2} {p3}"
            if WebsiteAuditor.is_placeholder_or_foreign_phone(formatted, country_hint=country_hint):
                continue
            if formatted not in contacts["phones"]:
                contacts["phones"].append(formatted)
            if formatted not in contacts["mobile_phones"]:
                contacts["mobile_phones"].append(formatted)

        # Require explicit +593 prefix (or 0[2-7] + separator when country_hint == 'EC') so 8-digit dates like 20250809 never match
        ec_landline_pattern = (
            r"(?:^|[^\d])(?:\+?593[\s.-]?|0)\(?([2-7])\)?[\s.-](\d{3})[\s.-]?(\d{4})(?:[^\d]|$)"
            if country_hint == "EC"
            else r"(?:^|[^\d])\+593[\s.-]?\(?([2-7])\)?[\s.-]?(\d{3})[\s.-]?(\d{4})(?:[^\d]|$)"
        )
        ec_landlines = re.findall(ec_landline_pattern, phone_html)
        for p1, p2, p3 in ec_landlines:
            formatted = f"+593 {p1} {p2} {p3}"
            if WebsiteAuditor.is_placeholder_or_foreign_phone(formatted, country_hint=country_hint):
                continue
            if formatted not in contacts["phones"]:
                contacts["phones"].append(formatted)
            if formatted not in contacts["landline_phones"]:
                contacts["landline_phones"].append(formatted)

        # Select primary phone: WhatsApp -> Mobile -> Landline -> First phone
        if not contacts["primary_phone"]:
            if contacts["whatsapp"]:
                contacts["primary_phone"] = contacts["whatsapp"]
            elif contacts["mobile_phones"]:
                contacts["primary_phone"] = contacts["mobile_phones"][0]
            elif contacts["phones"]:
                contacts["primary_phone"] = contacts["phones"][0]

        # Additional phones (distinct secondary numbers)
        contacts["additional_phones"] = [p for p in contacts["phones"] if p != contacts["primary_phone"]]

        return contacts

    @staticmethod
    def _extract_registrable_label(domain: str) -> Tuple[str, str]:
        """
        Extracts (root_domain, registrable_sld_label) safely handling subdomains like
        `m.padisahbet124.com` and multi-part country TLDs like `empresa.com.co`.
        """
        host = (domain or "").split(":")[0].strip().lower().lstrip(".")
        parts = [p for p in host.split(".") if p]
        if len(parts) < 2:
            return host, host
        two_part_tlds = {"com.co", "org.co", "net.co", "gov.co", "edu.co", "com.do", "org.do", "gob.do", "com.ec", "org.ec", "gob.ec", "com.mx", "com.pe", "com.br", "co.uk"}
        if len(parts) >= 3 and f"{parts[-2]}.{parts[-1]}" in two_part_tlds:
            return ".".join(parts[-3:]), parts[-3]
        return ".".join(parts[-2:]), parts[-2]

    @classmethod
    def is_disallowed_domain(cls, domain: str) -> Optional[str]:
        """Returns rejection reason if domain is a free webmail, social, or hijacked spam/betting host."""
        root_domain, sld = cls._extract_registrable_label(domain)
        if not root_domain:
            return "Dominio inválido"
        if root_domain in NON_CORPORATE_DOMAINS:
            return f"Dominio no corporativo ({root_domain})"
        if HIJACKED_DOMAIN_PATTERNS.search(root_domain) or HIJACKED_DOMAIN_PATTERNS.search(sld):
            return f"Dominio comprometido o sospechoso ({root_domain})"
        return None

    def check_domain_alignment(self, domain: str, company_name: str) -> bool:
        """
        Heuristic check: ensures the domain name isn't a free webmail host, hijacked gambling
        redirect (e.g. m.padisahbet124.com), or an obviously unrelated third party.
        """
        if self.is_disallowed_domain(domain):
            return False

        _, sld = self._extract_registrable_label(domain)
        clean_company = re.sub(r"[^a-zA-Z0-9]", "", company_name.lower())
        clean_domain = re.sub(r"[^a-zA-Z0-9]", "", sld.lower())
        if len(clean_domain) < 3:
            return False

        # Common company name abbreviations & words
        words = [w for w in re.split(r"\W+", company_name.lower()) if len(w) >= 3 and w not in ("sas", "ltda", "colombia", "internacional", "grupo")]
        
        # If any significant word (or 5-char root stem for plurals like 'micros'->'microcore') is in domain
        if any(w in clean_domain or (len(w) >= 6 and w[:5] in clean_domain) for w in words):
            return True
        if len(clean_domain) >= 4 and clean_domain in clean_company:
            return True
        # If domain acronym matches
        acronym = "".join(w[0] for w in words if w)
        if len(acronym) >= 3 and acronym in clean_domain:
            return True

        return False

    def audit(
        self,
        raw_url: str,
        company_name: str,
        trust_verified_url: bool = False,
        country_hint: str = "CO",
    ) -> Tuple[bool, str, str]:
        """
        Returns (is_active_marketing_site, display_url, status_notes)
        """
        if not raw_url or raw_url.strip() in ("No Provisto", "Por verificar", "0", ""):
            return False, "Presencia en LinkedIn Corporativo", "Sin portal web registrado"

        cache_key = f"{raw_url.strip().lower()}:{company_name.lower().strip()}:{int(trust_verified_url)}:{country_hint.upper()}"
        if cache_key in self._cache:
            self.last_extracted_contacts = self._contacts_cache.get(cache_key, {})
            self.last_extracted_evidence = self._evidence_cache.get(cache_key, {})
            return self._cache[cache_key]

        # Clear transient per-call caches so a failed/timed-out domain never leaks the previous company's contacts
        self.last_extracted_contacts = {}
        self.last_extracted_evidence = {}

        url = raw_url.strip()
        if not url.startswith("http"):
            url = f"https://{url}"

        parsed = urllib.parse.urlparse(url)
        domain = parsed.netloc.replace("www.", "")

        # Always reject free webmail, social profiles, and hijacked gambling/spam domains
        disallowed = self.is_disallowed_domain(domain)
        if disallowed:
            res = (False, "Presencia en LinkedIn Corporativo", disallowed)
            self._cache[cache_key] = res
            return res

        # Check domain alignment with company name (bypassed only for authoritative Google Places URLs)
        if not trust_verified_url and not self.check_domain_alignment(domain, company_name):
            # Domain does not match company (e.g. outsourced accountant or holding email)
            res = (False, "Presencia en LinkedIn Corporativo", f"Dominio ({domain}) no alineado con la razón social")
            self._cache[cache_key] = res
            return res

        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
        }

        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=self.timeout) as resp:
                final_url = resp.geturl()
                final_parsed = urllib.parse.urlparse(final_url)
                final_domain = final_parsed.netloc.replace("www.", "")

                final_disallowed = self.is_disallowed_domain(final_domain)
                if final_disallowed:
                    res = (False, "Presencia en LinkedIn Corporativo", f"Redirige a {final_disallowed}")
                    self._cache[cache_key] = res
                    return res

                # If redirected to a third party or different company domain
                if not trust_verified_url and not self.check_domain_alignment(final_domain, company_name):
                    res = (False, "Presencia en LinkedIn Corporativo", f"Redirige a dominio no alineado ({final_domain})")
                    self._cache[cache_key] = res
                    return res

                html_bytes = resp.read(180000)
                raw_html = html_bytes.decode("utf-8", errors="ignore")
                html = raw_html.lower()

                # Extract corporate contacts & semantic business evidence from HTML stream (0 extra HTTP calls)
                contacts = self.extract_contacts_from_html(html, target_domain=final_domain, country_hint=country_hint)
                evidence = self.extract_business_evidence_from_html(raw_html)
                contacts["business_evidence"] = evidence
                self.last_extracted_contacts = contacts
                self.last_extracted_evidence = evidence
                self._contacts_cache[cache_key] = contacts
                self._evidence_cache[cache_key] = evidence

                # Check redirect to login/webmail portal
                if any(p in final_url.lower() for p in ("/login", "/webmail", ":2096", ":2083", "/cpanel")):
                    res = (False, "Presencia en LinkedIn Corporativo", "Redirige a portal de login/intranet privada")
                    self._cache[cache_key] = res
                    return res

                # Check title and body for parking signatures
                for sig in PARKING_SIGNATURES:
                    if re.search(sig, html):
                        res = (False, "Presencia en LinkedIn Corporativo", f"Dominio en construcción o parqueado ({sig})")
                        self._cache[cache_key] = res
                        return res

                # Extract title for audit confirmation
                title_match = re.search(r"<title>(.*?)</title>", html)
                title = title_match.group(1).strip() if title_match else "Portal Web Activo"
                title_clean = re.sub(r"\s+", " ", title)[:45]

                # Deep subpath crawling if root lacked emails or phones
                if not contacts.get("emails") or not contacts.get("phones"):
                    contacts = self._deep_crawl_subpaths(final_url, final_domain, contacts, country_hint=country_hint)
                    self.last_extracted_contacts = contacts
                    self._contacts_cache[cache_key] = contacts

                res = (True, final_url, f"Portal Activo Verificado ({title_clean})")
                self._cache[cache_key] = res
                return res

        except Exception as e:
            # Strict policy: If connection fails or domain does not resolve, mark as inaccessible.
            # NEVER mark dead, fake, or unreachable domains as verified.
            res = (False, "Presencia en LinkedIn Corporativo", f"Portal inaccesible ({str(e)[:35]})")
            self._cache[cache_key] = res
            return res

    def _deep_crawl_subpaths(
        self,
        base_url: str,
        domain: str,
        existing_contacts: Dict[str, Any],
        country_hint: str = "CO",
    ) -> Dict[str, Any]:
        """
        Deep-probes high-intent corporate subpaths (/contacto, /contactenos, /nosotros)
        when the landing page lacks direct commercial or phone contacts.
        Limits probes to at most 2 subpaths with short timeouts (1.2s).
        """
        subpaths = ["/contacto", "/contactenos", "/contact", "/contact-us", "/nosotros", "/quienes-somos"]
        parsed_base = urllib.parse.urlparse(base_url)
        root = f"{parsed_base.scheme}://{parsed_base.netloc}"

        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
        }

        attempts = 0
        probed = 0
        for path in subpaths:
            if probed >= 2 or attempts >= 3:
                break
            attempts += 1
            target_sub = f"{root}{path}"
            try:
                req = urllib.request.Request(target_sub, headers=headers)
                with urllib.request.urlopen(req, context=self.ssl_context, timeout=min(self.timeout, 2.0)) as resp:
                    if resp.status == 200:
                        sub_bytes = resp.read(120000)
                        sub_html = sub_bytes.decode("utf-8", errors="ignore").lower()
                        sub_contacts = self.extract_contacts_from_html(sub_html, target_domain=domain, country_hint=country_hint)
                        existing_contacts = self.merge_contact_dicts(existing_contacts, sub_contacts)
                        probed += 1
                        # If we successfully found both direct phone and email, terminate probe early
                        if existing_contacts.get("emails") and existing_contacts.get("phones"):
                            break
            except Exception:
                pass
        return existing_contacts

    @staticmethod
    def merge_contact_dicts(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
        """
        Merges two contact extraction dicts, preserving distinct entries and prioritizing direct channels.
        """
        merged = dict(base)
        # Emails
        for em in extra.get("emails", []):
            if em not in merged["emails"]:
                merged["emails"].append(em)
        for em in extra.get("sales_emails", []):
            if em not in merged.get("sales_emails", []):
                merged.setdefault("sales_emails", []).append(em)
        for em in extra.get("procurement_emails", []):
            if em not in merged.get("procurement_emails", []):
                merged.setdefault("procurement_emails", []).append(em)
        for em in extra.get("executive_emails", []):
            if em not in merged.get("executive_emails", []):
                merged.setdefault("executive_emails", []).append(em)
        for em in extra.get("general_emails", []):
            if em not in merged.get("general_emails", []):
                merged.setdefault("general_emails", []).append(em)

        if not merged.get("primary_email"):
            merged["primary_email"] = extra.get("primary_email") or (merged["emails"][0] if merged["emails"] else None)

        merged["additional_emails"] = [e for e in merged["emails"] if e != merged["primary_email"]]

        # WhatsApp
        if not merged.get("whatsapp") and extra.get("whatsapp"):
            merged["whatsapp"] = extra["whatsapp"]

        # Phones
        for ph in extra.get("phones", []):
            if ph not in merged["phones"]:
                merged["phones"].append(ph)
        for ph in extra.get("mobile_phones", []):
            if ph not in merged.get("mobile_phones", []):
                merged.setdefault("mobile_phones", []).append(ph)
        for ph in extra.get("landline_phones", []):
            if ph not in merged.get("landline_phones", []):
                merged.setdefault("landline_phones", []).append(ph)

        if not merged.get("primary_phone"):
            merged["primary_phone"] = extra.get("primary_phone") or (merged["phones"][0] if merged["phones"] else None)

        merged["additional_phones"] = [p for p in merged["phones"] if p != merged["primary_phone"]]
        return merged

    def audit_and_extract(
        self,
        raw_url: str,
        company_name: str,
        trust_verified_url: bool = False,
        country_hint: str = "CO",
    ) -> Tuple[bool, str, str, Dict[str, Any]]:
        """
        Audits candidate website and returns validation state along with extracted contacts (emails, WhatsApp, phones).
        """
        is_ok, url, note = self.audit(raw_url, company_name, trust_verified_url=trust_verified_url, country_hint=country_hint)
        empty_contacts: Dict[str, Any] = {
            "emails": [], "phones": [], "whatsapp": "", "primary_email": None, "primary_phone": None,
            "sales_emails": [], "procurement_emails": [], "executive_emails": [], "general_emails": [],
            "additional_emails": [], "additional_phones": [], "mobile_phones": [], "landline_phones": []
        }
        if not is_ok:
            return is_ok, url, note, empty_contacts
        cache_key = f"{(raw_url or '').strip().lower()}:{(company_name or '').lower().strip()}:{int(trust_verified_url)}:{country_hint.upper()}"
        contacts = self._contacts_cache.get(cache_key) or self.last_extracted_contacts or empty_contacts
        return is_ok, url, note, contacts

    def batch_audit_and_extract(
        self,
        candidate_items: List[Dict[str, Any]],
        max_workers: int = 16,
    ) -> Dict[str, Tuple[bool, str, str, Dict[str, Any]]]:
        """
        Concurrently audits and extracts contacts from a batch of candidate entities.
        Returns mapping: raw_url -> (is_ok, final_url, note, contacts)
        """
        results: Dict[str, Tuple[bool, str, str, Dict[str, Any]]] = {}
        if not candidate_items:
            return results

        def _worker(item: Dict[str, Any]):
            raw_url = item.get("website") or item.get("website_url") or ""
            company_name = item.get("company_name") or item.get("razon_social") or ""
            is_places_url = str(item.get("data_source") or "").startswith("GOOGLE_PLACES_")
            if not raw_url and item.get("email") and "@" in item["email"]:
                dom = item["email"].split("@")[1].strip().lower()
                if not any(pub in dom for pub in ("gmail.com", "hotmail.com", "yahoo.com", "outlook.com")):
                    raw_url = f"https://www.{dom}"
            if not raw_url:
                return None, (False, "Presencia en LinkedIn Corporativo", "Sin portal web registrado", {})
            country_hint = str(item.get("country") or "CO").strip().upper()
            res = self.audit_and_extract(raw_url, company_name, trust_verified_url=is_places_url, country_hint=country_hint)
            return raw_url, res

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_worker, item) for item in candidate_items]
            for f in concurrent.futures.as_completed(futures):
                try:
                    url_key, audit_result = f.result()
                    if url_key:
                        results[url_key] = audit_result
                except Exception:
                    pass
        return results

