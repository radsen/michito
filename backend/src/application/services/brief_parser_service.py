"""
Michito AI Agent Suite — Brief Parser Service.
Translates unstructured natural language business briefs into the Universal Super Query
(UniversalProspectingRequest) with support for directionality (Sales vs Procurement/RFQ),
multi-country geography (CO 🇨🇴, DO 🇩🇴, EC 🇪🇨, LatAm 🌎), dynamic CIIU code resolution,
and seamless fallback between Gemini Flash and the local sub-millisecond BM25 ISIC index.
"""

import os
import re
import json
import time
import logging
from typing import Dict, Any, List, Optional, Set, Tuple

import httpx

from src.domain.taxonomy.isic_index import get_isic_index, IsicEntry

logger = logging.getLogger(__name__)

# Prompt meta-words and Spanish stopwords to purge from search intent
QUERY_STOP_WORDS = {
    # Functional Spanish prepositions & articles
    "para", "con", "por", "que", "los", "las", "una", "uno", "unos", "unas",
    "del", "al", "en", "de", "y", "o", "a", "el", "la", "un", "su", "sus",
    "este", "esta", "estos", "estas", "ese", "esa", "esos", "esas", "como",
    "cual", "cuales", "cuál", "cuáles", "donde", "dónde", "quien", "quién",
    "sobre", "entre", "tras", "hacia", "hasta", "desde", "segun", "según",
    # Imperative / Intent request verbs
    "dame", "dar", "deme", "busca", "buscar", "busco", "buscamos", "consigue",
    "conseguir", "consigan", "necesito", "necesitamos", "quiero", "queremos",
    "deseo", "deseamos", "solicito", "solicitar", "solicitamos", "pasa", "pasar",
    "envia", "enviar", "obten", "obtener", "obtenga", "trae", "traer",
    "recomienda", "generar", "genera", "crear", "arma", "entregar",
    "puede", "pueden", "pueda", "puedan", "estar", "esten", "estén",
    "autorizado", "autorizados", "autorizada", "autorizadas",
    "pais", "país", "cualquier", "parte", "nacional", "productos", "producto",
    # Entity & dataset meta-words
    "empresas", "empresa", "prospectos", "prospecto", "clientes", "cliente",
    "proveedores", "proveedor", "cuentas", "cuenta", "leads", "lead",
    "contactos", "contacto", "datos", "base", "bases", "lista", "listas",
    "listado", "registro", "registros", "informacion", "información",
    "directorio", "directorios", "perfil", "perfiles",
    # Commercial model & generic business modifiers (PURGE to avoid polluting domain query)
    "distribuidora", "distribuidor", "distribuidores", "distribuidoras", "distribucion", "distribución",
    "comercializadora", "comercializador", "comercializadoras", "comercializadores", "comercializacion", "comercialización",
    "mayorista", "mayoristas", "mayor", "al por mayor", "minorista", "minoristas", "al detal", "detal",
    "insumo", "insumos", "suministro", "suministros", "abastecimiento",
    "fabricante", "fabricantes", "fabricacion", "fabricación", "manufactura", "manufacturas",
    "importador", "importadores", "importadora", "importadoras", "importacion", "importación",
    "exportador", "exportadores", "exportadora", "exportadoras", "exportacion", "exportación",
    "taller", "talleres", "industria", "industrias", "industrial", "industriales",
    "sociedad", "sociedades", "compania", "compañia", "compañía", "sas", "s.a.s", "ltda",
    "unas", "unos", "otras", "otros", "algunas", "algunos",
    # Field & channel meta-words
    "telefono", "telefonos", "teléfono", "teléfonos", "correo", "correos",
    "email", "emails", "cargo", "cargos", "directivo", "directivos", "celular",
    "celulares", "direccion", "direcciones", "dirección", "pbx",
    "whatsapp", "nombre", "nombres", "apellido", "apellidos", "nit", "ruc", "rnc",
    # Target contact & search intent meta-words
    "mercado", "mercados", "nicho", "nichos", "rubro", "rubros",
    "persona", "personas", "person", "alguien", "encargado", "encargados", "responsable", "responsables",
    "tipo", "clase", "marca", "marcas", "similar", "similares", "contactarme", "contactar", "contacto",
    "donde", "pueda", "toda", "todo", "todos", "todas", "pais", "país",
    # Geography meta-words
    "colombia", "ecuador", "dominicana", "dominicano", "republica", "república", "republicad",
    "medellin", "medellín", "bogota", "bogotá", "cali", "barranquilla", "quito", "guayaquil",
    "santo", "domingo", "santiago", "ciudad", "ciudades", "pais", "país", "nacional",
    "todo", "toda", "todos", "todas",
    # Transactional / generic action verbs
    "vendan", "venden", "vende", "vender", "vendo", "compren", "compran", "compra", "comprar",
    "ofrezcan", "ofrecen", "ofrece", "hagan", "hacen", "tengan", "tienen", "necesiten",
    "buscan", "puedan", "presten", "suministren", "distribuyan", "comercialicen",
    "fabriquen", "fabrican", "fabrica", "fabricar", "produzcan", "producen", "producir",
    # Generic filler words and polysemic unigrams (purge solitary occurrences to avoid polluting domain query)
    "espacio", "espacios", "servicio", "servicios", "sector", "sectores", "alta", "buena",
    "basico", "básico", "basica", "básica", "tier", "nivel", "equipo", "equipos",
    "desarrollo", "soluciones", "gestion", "gestión", "consultoria", "consultoría",
    "actividades", "integral", "integrales", "asesoria", "asesoría"
}


# Supported geographic dictionaries
GEO_CITY_REGISTRY = {
    # Colombia 🇨🇴
    "medellin": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "medellín": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "antioquia": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "valle de aburra": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "aburra": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "el poblado": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "poblado": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "laureles": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "belen": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "belén": {"country": "CO", "city": "Medellín", "department": "Antioquia"},
    "envigado": {"country": "CO", "city": "Envigado", "department": "Antioquia"},
    "itagui": {"country": "CO", "city": "Itagüí", "department": "Antioquia"},
    "itagüi": {"country": "CO", "city": "Itagüí", "department": "Antioquia"},
    "bello": {"country": "CO", "city": "Bello", "department": "Antioquia"},
    "rionegro": {"country": "CO", "city": "Rionegro", "department": "Antioquia"},
    "oriente antioqueño": {"country": "CO", "city": "Rionegro", "department": "Antioquia"},
    "bogota": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "bogotá": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "cundinamarca": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "chapinero": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "usaquen": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "usaquén": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "chico": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "chicó": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "suba": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "fontibon": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "fontibón": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "calle 72": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "calle 100": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "calle 26": {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."},
    "santiago de cali": {"country": "CO", "city": "Cali", "department": "Valle del Cauca"},
    "cali": {"country": "CO", "city": "Cali", "department": "Valle del Cauca"},
    "valle del cauca": {"country": "CO", "city": "Cali", "department": "Valle del Cauca"},
    "barranquilla": {"country": "CO", "city": "Barranquilla", "department": "Atlántico"},
    "atlantico": {"country": "CO", "city": "Barranquilla", "department": "Atlántico"},
    "cartagena": {"country": "CO", "city": "Cartagena", "department": "Bolívar"},
    "bolivar": {"country": "CO", "city": "Cartagena", "department": "Bolívar"},
    "bucaramanga": {"country": "CO", "city": "Bucaramanga", "department": "Santander"},
    "santander": {"country": "CO", "city": "Bucaramanga", "department": "Santander"},
    "pereira": {"country": "CO", "city": "Pereira", "department": "Risaralda"},
    "manizales": {"country": "CO", "city": "Manizales", "department": "Caldas"},
    "todo colombia": {"country": "CO", "city": "Colombia", "department": "Nacional"},
    "toda colombia": {"country": "CO", "city": "Colombia", "department": "Nacional"},
    "colombia": {"country": "CO", "city": "Colombia", "department": "Nacional"},

    # Dominican Republic 🇩🇴
    "santo domingo": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "distrito nacional": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "piantini": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "naco": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "bella vista": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "gazcue": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "zona colonial": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "santiago de los caballeros": {"country": "DO", "city": "Santiago", "department": "Santiago"},
    "santiago": {"country": "DO", "city": "Santiago", "department": "Santiago"},
    "punta cana": {"country": "DO", "city": "Punta Cana", "department": "La Altagracia"},
    "en todo republica": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "todo republica": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "toda republica": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "toda la republica": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "toda la república": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "todo republica dominicana": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "toda republica dominicana": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "toda república dominicana": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "republica dominicana": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "república dominicana": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},
    "rd": {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"},

    # Ecuador 🇪🇨
    "quito": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "pichincha": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "cumbaya": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "cumbayá": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "tumbaco": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "la mariscal": {"country": "EC", "city": "Quito", "department": "Pichincha"},
    "guayaquil": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "guayas": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "samborondon": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "samborondón": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "urdesa": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "puerto santa ana": {"country": "EC", "city": "Guayaquil", "department": "Guayas"},
    "cuenca": {"country": "EC", "city": "Cuenca", "department": "Azuay"},
    "azuay": {"country": "EC", "city": "Cuenca", "department": "Azuay"},
    "ambato": {"country": "EC", "city": "Ambato", "department": "Tungurahua"},
    "manta": {"country": "EC", "city": "Manta", "department": "Manabí"},
    "ecuador": {"country": "EC", "city": "Quito", "department": "Pichincha"},
}


def extract_geo_coordinates(text: str) -> Optional[Dict[str, Any]]:
    """
    Extracts decimal GPS coordinates (lat, lon) and reverse-geocodes them
    to the corresponding country, city, and department in CO, DO, or EC.
    """
    coord_match = re.search(r"(-?\d{1,2}\.\d{3,8})\s*,\s*(-?\d{1,3}\.\d{3,8})", text)
    if not coord_match:
        return None
    try:
        lat = float(coord_match.group(1))
        lon = float(coord_match.group(2))
        # Colombia bounds (Lat 0.5 to 13.0 N, Lon -79.0 to -67.0 W)
        if 0.5 <= lat <= 13.0 and -79.0 <= lon <= -67.0:
            if 5.8 <= lat <= 6.6 and -76.0 <= lon <= -75.2:
                return {"country": "CO", "city": "Medellín", "department": "Antioquia"}
            elif 4.2 <= lat <= 5.1 and -74.5 <= lon <= -73.8:
                return {"country": "CO", "city": "Bogotá", "department": "Bogotá D.C."}
            elif 3.1 <= lat <= 3.8 and -76.8 <= lon <= -76.2:
                return {"country": "CO", "city": "Cali", "department": "Valle del Cauca"}
            elif 10.6 <= lat <= 11.3 and -75.2 <= lon <= -74.5:
                return {"country": "CO", "city": "Barranquilla", "department": "Atlántico"}
            return {"country": "CO", "city": "Colombia", "department": "Nacional"}
        # Dominican Republic bounds (Lat 17.5 to 20.2 N, Lon -72.2 to -68.0 W)
        elif 17.5 <= lat <= 20.2 and -72.2 <= lon <= -68.0:
            if 18.2 <= lat <= 18.7 and -70.2 <= lon <= -69.6:
                return {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"}
            elif 19.2 <= lat <= 19.7 and -70.9 <= lon <= -70.4:
                return {"country": "DO", "city": "Santiago", "department": "Santiago"}
            return {"country": "DO", "city": "Santo Domingo", "department": "Distrito Nacional"}
        # Ecuador bounds (Lat -5.2 to 1.6 S/N, Lon -81.5 to -75.0 W)
        elif -5.2 <= lat <= 1.6 and -81.5 <= lon <= -75.0:
            if -0.5 <= lat <= 0.1 and -78.8 <= lon <= -78.2:
                return {"country": "EC", "city": "Quito", "department": "Pichincha"}
            elif -2.5 <= lat <= -1.9 and -80.2 <= lon <= -79.6:
                return {"country": "EC", "city": "Guayaquil", "department": "Guayas"}
            return {"country": "EC", "city": "Quito", "department": "Pichincha"}
    except Exception:
        pass
    return None

BUYER_DIRECTIONALITY_TRIGGERS = [
    "comprar", "compro", "adquirir", "adquisicion", "adquisición",
    "cotizar", "cotizacion", "cotización", "cotizaciones",
    "proveedor", "proveedores", "busco proveedor", "buscamos proveedor",
    "necesito proveedor", "necesitamos proveedor", "reparar", "reparacion", "reparación",
    "mantenimiento", "mantenimiento de", "suministro", "suministro de",
    "licitacion", "licitación", "rfq", "pliego", "contratar", "solicitar cotizacion",
    "solicitar cotización", "quiero comprar", "buscamos quien nos haga",
    "que vendan", "que hagan", "que distribuyan", "que suministren", "que presten",
    "que comercialicen", "donde comprar", "donde adquirir", "donde conseguir",
    "donde pueda contactarme con", "distribuidores de", "fabricantes de", "tiendas de",
]

VENDOR_DIRECTIONALITY_TRIGGERS = [
    "vender", "vendo", "ofrecer", "ofrezco", "ofrecemos", "nuestros servicios",
    "nuestro producto", "prospectar", "prospeccion", "prospección",
    "buscar clientes", "busco clientes", "conseguir clientes", "lead generation",
    "generar leads", "venderle", "venderles", "comercializar", "quiero vender",
]

PROCUREMENT_ROLES = [
    "Gerente Comercial",
    "Director de Ventas",
    "Ejecutivo de Cuenta",
    "Representante Legal",
    "Gerente de Operaciones",
]

NO_WEBSITE_TRIGGERS = (
    "sin pagina web", "sin página web", "sin sitio web", "sin web",
    "no tienen pagina web", "no tienen página web", "no tienen sitio web",
    "no tiene pagina web", "no tiene página web", "no tiene sitio web",
    "no tengan pagina web", "no tengan página web", "no tengan sitio web",
    "sin presencia web", "sin portal web", "sin dominio propio",
    "without a website", "without website", "no website",
    "don't have a website", "do not have a website", "dont have a website",
)

REQUIRE_WEBSITE_TRIGGERS = (
    "con pagina web", "con página web", "con sitio web",
    "with a website", "with website", "tengan pagina web", "tengan página web",
)

WEBSITE_FILTER_META_STOPWORDS = {
    "pagina", "página", "paginas", "páginas", "sitio", "sitios",
    "web", "website", "websites", "portal", "dominio", "internet",
    "tienen", "tengan", "tiene", "tener", "activas", "activos", "activa", "activo",
}

SECTOR_AGNOSTIC_PHRASES = (
    "cualquier sector", "todos los sectores", "sin importar el sector",
    "no importa el sector", "cualquier industria", "cualquier rubro",
    "comerciales, industriales o de servicios", "comerciales industriales o de servicios",
    "comerciales o industriales", "industriales o comerciales",
    "any industry", "any sector", "regardless of industry", "regardless of sector",
)

CONCRETE_INDUSTRY_ANCHORS = (
    "construccion", "construcción", "constructora", "ingenieria", "ingeniería",
    "logitech", "videoconferencia", "locker", "lockers", "casillero",
    "ferreteria", "ferretería", "restaurante", "hotel", "clinica", "clínica",
    "hospital", "farmacia", "alimentos", "textil", "confeccion", "confección",
    "transporte", "logistica", "logística", "software", "metalmecanica", "metalmecánica",
    "inmobiliaria", "abogados", "contabilidad", "colegio", "universidad",
    "agricultura", "ganaderia", "mineria", "energia", "energía", "vehiculos", "vehículos",
    "odontologia", "odontología", "veterinaria", "seguridad", "vigilancia",
)


def is_sector_agnostic_prompt(prompt: str) -> bool:
    """
    Returns True when a buyer explicitly requests active companies across any/broad commercial
    sectors without naming a specific industry (e.g. web-dev agencies targeting any SME without a site).
    """
    if not prompt:
        return False
    low = prompt.lower()
    if any(anchor in low for anchor in CONCRETE_INDUSTRY_ANCHORS):
        return False
    if any(phrase in low for phrase in SECTOR_AGNOSTIC_PHRASES):
        return True
    # Also detect broad generic phrasing when paired with no_website_only
    if detect_website_filter(prompt) == "no_website_only":
        if re.search(r"\bempresas\s+(?:activas|comerciales|industriales|pymes?)\b", low):
            return True
    return False


def detect_website_filter(prompt: str) -> str:
    """
    Country-agnostic detector for digital-presence intent:
      - 'no_website_only': Active companies WITHOUT a corporate website (web-dev / agency lead niche)
      - 'require_website': Only companies WITH an active corporate website
      - 'any': Default (no explicit digital-presence filter)
    """
    if not prompt:
        return "any"
    low = prompt.lower()
    if any(t in low for t in NO_WEBSITE_TRIGGERS):
        return "no_website_only"
    if any(t in low for t in REQUIRE_WEBSITE_TRIGGERS):
        return "require_website"
    return "any"


class BriefParserService:
    """
    Intelligent Brief-to-Criteria compiler.
    Uses Gemini Flash when available, falling back seamlessly to local BM25 indexing.
    """

    def __init__(self, gemini_api_key: Optional[str] = None, sql_adapter: Optional[Any] = None):
        is_test_env = os.getenv("PYTEST_CURRENT_TEST") is not None or os.getenv("TESTING") == "1"
        allow_env_llm = not is_test_env or os.getenv("ALLOW_LLM_IN_TESTS") == "1"
        if gemini_api_key is not None:
            self.api_key = gemini_api_key
        else:
            self.api_key = os.environ.get("GEMINI_API_KEY", "") if allow_env_llm else ""
        self.sql_adapter = sql_adapter
        self.isic_index = get_isic_index()

    def get_effective_stop_words(self) -> Set[str]:
        """
        Returns the union of baseline static Spanish stop-words and any dynamic
        `query_stop_word` rules learned via HITL / taxonomy_exclusion_rules.
        """
        stop_words: Set[str] = set(QUERY_STOP_WORDS)
        if hasattr(self.isic_index, "get_dynamic_stop_words"):
            stop_words.update(self.isic_index.get_dynamic_stop_words())
        if self.sql_adapter and hasattr(self.sql_adapter, "get_taxonomy_exclusion_rules"):
            try:
                db_stops = self.sql_adapter.get_taxonomy_exclusion_rules(rule_type="query_stop_word")
                stop_words.update(db_stops)
            except Exception:
                pass
        return stop_words

    def _get_learned_sector_exclusions(self, sectors: List[str], country: str) -> List[str]:
        """
        Loads cross-order `sector_contradiction` exclusions for the detected sector(s)
        and country so the reviewer rubric automatically benefits from past runs.
        """
        learned: List[str] = []
        primary_sector = sectors[0] if sectors else None
        if not primary_sector:
            return learned
        if hasattr(self.isic_index, "get_sector_contradictions"):
            learned.extend(self.isic_index.get_sector_contradictions(primary_sector, country))
        if self.sql_adapter and hasattr(self.sql_adapter, "get_taxonomy_exclusion_rules"):
            try:
                db_contra = self.sql_adapter.get_taxonomy_exclusion_rules(
                    rule_type="sector_contradiction",
                    target_sector_id=primary_sector,
                    country_code=country,
                )
                for term in db_contra:
                    if term not in learned:
                        learned.append(term)
            except Exception:
                pass
        return learned

    def parse_brief(
        self,
        prompt: str,
        client_id: Optional[str] = None,
        session_id: Optional[str] = None,
        force_fallback: bool = False,
        explicit_directionality: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Translates raw text into a validated Super Query configuration.
        """
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise ValueError("Prompt must not be empty.")

        # Attempt Gemini Flash resolution if API key present and not forced fallback
        if self.api_key and not force_fallback:
            try:
                parsed = self._parse_with_gemini_flash(clean_prompt)
                parsed["source"] = "gemini-flash"
            except Exception as e:
                logger.warning(f"Gemini Flash parsing failed ({e}). Falling back to local BM25 index.")
                parsed = self._parse_with_local_index(clean_prompt, explicit_directionality=explicit_directionality)
                parsed["source"] = "local-bm25-fallback"
        else:
            parsed = self._parse_with_local_index(clean_prompt, explicit_directionality=explicit_directionality)
            parsed["source"] = "local-bm25-fallback"

        if explicit_directionality in ("client_to_vendors", "vendor_to_clients"):
            parsed["directionality"] = explicit_directionality

        # Deterministic digital-presence filter detection (overrides or complements LLM output)
        detected_wf = detect_website_filter(clean_prompt)
        raw_wf = str(parsed.get("website_filter") or "any").strip().lower()
        if detected_wf != "any":
            parsed["website_filter"] = detected_wf
        elif raw_wf in ("any", "no_website_only", "require_website"):
            parsed["website_filter"] = raw_wf
        else:
            parsed["website_filter"] = "any"

        # When filtering for companies WITHOUT a website, strip website-meta tokens from keywords_include
        # so harvesters match the actual target industry rather than companies with 'web' in their name.
        if parsed["website_filter"] == "no_website_only":
            sector_agnostic = is_sector_agnostic_prompt(clean_prompt)
            prompt_low = clean_prompt.lower()
            cleaned_kws = []
            for kw in (parsed.get("keywords_include") or []):
                toks = [t for t in str(kw).lower().split() if t not in WEBSITE_FILTER_META_STOPWORDS]
                joined = " ".join(toks).strip()
                if not joined or len(joined) < 3 or joined in cleaned_kws:
                    continue
                # On sector-agnostic no-website prompts, NEVER keep arbitrary hallucinated narrow
                # keywords (e.g. 'ferreteria') that the buyer never wrote in their prompt!
                if sector_agnostic and joined not in prompt_low:
                    continue
                cleaned_kws.append(joined)
            parsed["keywords_include"] = cleaned_kws
            if sector_agnostic:
                parsed["sectors"] = ["Servicios Empresariales & Comerciales"]
                if not parsed.get("ciiu_codes"):
                    parsed["ciiu_codes"] = ["4690", "4111", "7020", "4321", "4659", "8299"]
            rubric = parsed.get("reviewer_rubric")
            if isinstance(rubric, dict) and isinstance(rubric.get("must_be"), list):
                cleaned_mb = []
                for mb in rubric["must_be"]:
                    mb_low = str(mb).lower()
                    if not any(w in mb_low.split() for w in ("web", "pagina", "página", "website")):
                        cleaned_mb.append(mb)
                if cleaned_mb:
                    rubric["must_be"] = cleaned_mb

        # Cross-validate CIIU codes with official catalog
        validated_codes = []
        for code in parsed.get("ciiu_codes", []):
            clean_code = str(code).strip()
            entry = self.isic_index.get_by_code(clean_code)
            if entry:
                validated_codes.append(entry.code)
        
        # If no valid codes returned, search local index using prompt tokens
        if not validated_codes:
            local_matches = self.isic_index.search(clean_prompt, limit=3)
            validated_codes = [m[0].code for m in local_matches]

        parsed["ciiu_codes"] = validated_codes

        # Top-level spatial shortcuts & boundary attributes
        locs = parsed.get("locations", [])
        if locs:
            parsed["country"] = locs[0].get("country", "CO")
            parsed["city"] = locs[0].get("city", "Bogotá")
        else:
            parsed["country"] = "CO"
            parsed["city"] = "Bogotá"

        # Enforce minimum 25-lead batch floor (anti-courtesy-farming guard)
        from src.application.services.runtime_settings_service import RuntimeSettingsService
        min_leads = int(RuntimeSettingsService.get_instance(self.sql_adapter).get("min_order_leads", 25))
        raw_limit = int(parsed.get("limit") or min_leads)
        clamped_limit = max(min_leads, min(1000, raw_limit))
        parsed["limit"] = clamped_limit
        if isinstance(locs, list) and len(locs) > 0:
            loc_sum = sum(int(l.get("allocated_leads") or 0) for l in locs if isinstance(l, dict))
            if loc_sum < clamped_limit:
                if len(locs) == 1 and isinstance(locs[0], dict):
                    locs[0]["allocated_leads"] = clamped_limit
                else:
                    diff = clamped_limit - loc_sum
                    if isinstance(locs[0], dict):
                        locs[0]["allocated_leads"] = int(locs[0].get("allocated_leads") or 0) + diff

        # Inject cross-order learned sector contradictions into reviewer_rubric.must_not_be
        learned_exclusions = self._get_learned_sector_exclusions(
            parsed.get("sectors") or [],
            parsed["country"],
        )
        if learned_exclusions:
            rubric = parsed.get("reviewer_rubric")
            if not isinstance(rubric, dict):
                rubric = {"must_be": list(parsed.get("keywords_include") or []), "must_not_be": []}
            must_not = list(rubric.get("must_not_be") or [])
            for term in learned_exclusions:
                if term not in must_not:
                    must_not.append(term)
            rubric["must_not_be"] = must_not
            parsed["reviewer_rubric"] = rubric

        if "is_homonym" not in parsed:
            parsed["is_homonym"] = False
        if "homonym_token" not in parsed:
            parsed["homonym_token"] = None
        if "unsupported_jurisdiction" not in parsed:
            parsed["unsupported_jurisdiction"] = None

        # Persist to database if adapter available
        query_id = None
        if self.sql_adapter and hasattr(self.sql_adapter, "log_search_intent_query"):
            try:
                query_id = self.sql_adapter.log_search_intent_query(
                    raw_prompt=clean_prompt,
                    parsed_criteria=parsed,
                    client_id=client_id,
                    discovered_tokens=parsed.get("discovered_tokens", {}),
                    session_id=session_id,
                )
            except Exception as e:
                logger.warning(f"Could not persist search intent query: {e}")

        parsed["query_id"] = query_id or f"qry_{os.urandom(4).hex()}"
        return parsed

    def _parse_with_local_index(self, prompt: str, explicit_directionality: Optional[str] = None) -> Dict[str, Any]:
        """
        Sub-millisecond local BM25 + regex deterministic parser ($0 cost, 100% offline).
        """
        lower = prompt.lower()

        # 1. Directionality
        if explicit_directionality in ("client_to_vendors", "vendor_to_clients"):
            directionality = explicit_directionality
        else:
            buyer_score = sum(1 for kw in BUYER_DIRECTIONALITY_TRIGGERS if kw in lower)
            vendor_score = sum(1 for kw in VENDOR_DIRECTIONALITY_TRIGGERS if kw in lower)

            if buyer_score > vendor_score:
                directionality = "client_to_vendors"
            elif vendor_score > buyer_score:
                directionality = "vendor_to_clients"
            else:
                directionality = "vendor_to_clients"  # Default

        # 2. Geography Detection
        detected_locations = []
        seen_cities = set()
        primary_country = "CO"

        # Check for GPS coordinates first (e.g. 6.2442, -75.5812)
        coord_loc = extract_geo_coordinates(prompt)
        if coord_loc:
            detected_locations.append(coord_loc)
            primary_country = coord_loc["country"]
            seen_cities.add(f"{coord_loc['country']}_{coord_loc['city']}")

        # Search for exact city/country tokens, prioritizing longer multi-word tokens first
        sorted_tokens = sorted(GEO_CITY_REGISTRY.keys(), key=len, reverse=True)
        for token in sorted_tokens:
            geo_info = GEO_CITY_REGISTRY[token]
            if re.search(rf"\b{re.escape(token)}\b", lower):
                city_key = f"{geo_info['country']}_{geo_info['city']}"
                if city_key not in seen_cities:
                    seen_cities.add(city_key)
                    detected_locations.append(geo_info)
                    primary_country = geo_info["country"]

        # Check for unsupported foreign jurisdictions (e.g. Chile, Mexico, Argentina, Spain)
        UNSUPPORTED_COUNTRIES = {
            "santiago de chile": "Chile 🇨🇱",
            "chile": "Chile 🇨🇱",
            "mexico": "México",
            "méxico": "México",
            "cdmx": "México",
            "guadalajara": "México",
            "monterrey": "México",
            "argentina": "Argentina",
            "buenos aires": "Argentina",
            "peru": "Perú",
            "perú": "Perú",
            "lima": "Perú",
            "panama": "Panamá",
            "panamá": "Panamá",
            "españa": "España",
            "madrid": "España",
        }
        unsupported_jurisdiction = None
        for unsupp_token, unsupp_name in UNSUPPORTED_COUNTRIES.items():
            if re.search(rf"\b{re.escape(unsupp_token)}\b", lower):
                unsupported_jurisdiction = {
                    "token": unsupp_token,
                    "name": unsupp_name,
                    "message": f"Actualmente Michito opera exclusivamente con acceso certificado en vivo a los registros oficiales de Colombia 🇨🇴, República Dominicana 🇩🇴 y Ecuador 🇪🇨. Cobertura para {unsupp_name} está en fase de integración.",
                }
                break

        # Check for ambiguous homonyms like solitary 'santiago'
        is_homonym = False
        homonym_token = None
        if re.search(r"\bsantiago\b", lower):
            if "santiago de chile" in lower or "chile" in lower:
                pass  # Covered by unsupported_jurisdiction
            elif "santiago de cali" in lower or any(k in lower for k in ("cali", "valle del cauca", "valle")):
                pass  # Explicitly Cali CO
            elif "santiago de los caballeros" in lower or any(k in lower for k in ("dominicana", "república dominicana", "republica dominicana", "rd")):
                pass  # Explicitly Santiago DO
            else:
                is_homonym = True
                homonym_token = "santiago"

        geographic_ambiguity = False
        suggested_jurisdictions = []
        if unsupported_jurisdiction:
            geographic_ambiguity = True
            suggested_jurisdictions = ["CO", "DO", "EC"]
        elif is_homonym:
            geographic_ambiguity = True
            suggested_jurisdictions = ["DO", "CO"]
        elif not detected_locations:
            geographic_ambiguity = True
            suggested_jurisdictions = ["CO", "DO", "EC"]
        elif any(k in lower for k in ("republica", "la republica", "el pais", "el país")) and len(detected_locations) == 1 and not any(c in lower for c in ("dominicana", "colombia", "ecuador", "bogota", "medellin", "santo domingo", "quito")):
            geographic_ambiguity = True
            suggested_jurisdictions = ["DO", "CO"]

        # Always ensure detected_locations is non-empty
        if not detected_locations:
            detected_locations.append({"country": "CO", "city": "Colombia", "department": "Nacional"})

        # 3. Volume / Limit & Location Allocation
        # Match explicit lead allocations per city (e.g. "Cali unas 50 y Barranquilla 40 y en todo Colombia otras 10")
        explicit_allocations: Dict[str, int] = {}
        for loc in detected_locations:
            loc_name = loc["city"].lower()
            # Match patterns like: "cali (?:unas |unos |otras |otros )?(\d+)" or "(\d+)\s+(?:en\s+)?cali"
            m = re.search(rf"\b{re.escape(loc_name)}\b[^\d\n\.,;]{{0,25}}?(\d+)", lower)
            if not m:
                m = re.search(rf"(\d+)[^\d\n\.,;]{{0,15}}?\b{re.escape(loc_name)}\b", lower)
            if m:
                count = int(m.group(1))
                if 1 <= count <= 10000:
                    explicit_allocations[loc["city"]] = count

        total_limit_match = re.search(r"\b(?:busco|necesito|quiero|solicito|dame|genera|generar|arma|total|de)\s+(\d{1,4})\b", lower)
        numbers = [int(n) for n in re.findall(r"\b\d+\b", lower) if int(n) >= 5]

        if total_limit_match:
            limit = int(total_limit_match.group(1))
        elif explicit_allocations and len(explicit_allocations) == len(detected_locations):
            limit = sum(explicit_allocations.values())
        elif numbers:
            limit = numbers[0]
        else:
            limit = 25  # Standard conversion-optimized batch

        leads_per_loc = max(1, limit // len(detected_locations))
        remainder = limit % len(detected_locations)
        location_allocations = []
        for i, loc in enumerate(detected_locations):
            alloc = explicit_allocations.get(loc["city"]) or (leads_per_loc + (remainder if i == 0 else 0))
            location_allocations.append({
                "country": loc["country"],
                "region": loc.get("department", loc["city"]),
                "city": loc["city"],
                "allocated_leads": alloc,
            })
        if explicit_allocations and len(explicit_allocations) == len(detected_locations):
            limit = sum(l["allocated_leads"] for l in location_allocations)

        # 4. Tier Detection & Cross-Border Cap
        tier = 2
        if any(term in lower for term in ["ebitda", "balance", "financiero", "solvencia", "litigio", "demanda", "deuda", "superintendencia", "debida diligencia"]):
            tier = 3
        elif any(term in lower for term in ["directorio", "masivo", "tier 1", "base basica", "base básica", "basico", "básico", "pbx"]):
            tier = 1

        # Restrict Tier 3 exclusively to 100% Colombian campaigns
        has_non_co = any(loc["country"] != "CO" for loc in location_allocations)
        tier_notice = None
        if tier == 3 and has_non_co:
            tier = 2
            tier_notice = (
                "Tier 3 (Auditoría Financiera NIIF & Litigios) está disponible exclusivamente para entidades registradas en Colombia "
                "debido a la centralización pública de estados contables en la Superintendencia de Sociedades. Para pedidos con "
                "cobertura en Ecuador o República Dominicana, el nivel estándar de prospección comercial es Tier 2 (Contactos Directos Verificados)."
            )

        # 5. Local BM25 CIIU Resolution
        # Purge prompt meta-words (static + DB-learned) so terms like "cargos directivos" don't trigger freight cargo
        effective_stops = self.get_effective_stop_words()
        clean_tokens = [w for w in re.findall(r"\b[a-záéíóúñ]{3,}\b", lower) if w not in effective_stops]
        search_query = " ".join(clean_tokens) if clean_tokens else prompt
        matches = self.isic_index.search(search_query, limit=4)
        ciiu_codes = [m[0].code for m in matches]
        
        # Sector keys
        sectors = []
        for m in matches:
            entry = m[0]
            # Convert sector_macro to slug
            slug = re.sub(r"[^a-z0-9_]+", "_", entry.sector_macro.lower().strip()).strip("_")
            if slug and slug not in sectors:
                sectors.append(slug)
        if not sectors:
            sectors = ["general_commercial"]

        # 6. Roles Resolution
        if directionality == "client_to_vendors":
            roles = list(PROCUREMENT_ROLES)
        else:
            roles = []
            for m in matches:
                entry_roles = m[0].typical_roles.get(primary_country) or m[0].typical_roles.get("ALL") or []
                for r in entry_roles:
                    if r not in roles:
                        roles.append(r)
            if not roles:
                roles = ["Gerente General", "Director de Operaciones", "Director de Compras", "Jefe de Compras"]

        # 7. Keywords Include / Exclude
        # Extract high-intent compound domain phrases first
        compound_patterns = [
            (r"\bdesarrollo\s+(?:de\s+)?software\b", "desarrollo de software"),
            (r"\bdesarrollo\s+(?:de\s+)?sistemas\b", "desarrollo de software"),
            (r"\bdesarrollo\s+web\b", "desarrollo web"),
            (r"\bservicios?\s+cloud\b", "cloud"),
            (r"\binfraestructura\s+ti\b", "infraestructura ti"),
            (r"\b(?:videoconferencia|conferencia|logitech|equipos?\s+de\s+(?:audio|video|c[oó]mputo))\b", "videoconferencia"),
            (r"\baudiovisual(?:es)?\b", "audiovisuales"),
            (r"\btelecomunicaciones\b", "telecomunicaciones"),
            (r"\b(?:dise[ñn]o|dise[ñn]o\s+gr[aá]fico|dise[ñn]o\s+publicitario)\b", "diseño"),
            (r"\b(?:branding|brandid|identidad\s+visual)\b", "branding"),
            (r"\b(?:regalos?\s+corporativos?|material\s+promocional|merchandising|art[ií]culos?\s+promocionales?)\b", "regalos corporativos"),
            (r"\b(?:pinturas?|murales?|recubrimientos?)\b", "pinturas"),
            (r"\b(?:artes?\s+gr[aá]ficas?|litograf[ií]a|tipograf[ií]a|impresi[oó]n)\b", "artes graficas"),
            (r"\b(?:hebi|hebisend|hebisend\.com|env[ií]os?\s+e-?commerce|paqueter[ií]a|fulfillment|mensajer[ií]a\s+e-?commerce)\b", "logistica ecommerce"),
            (r"\b(?:planoteca|planos|georreferencia|cajet[ií]n|dwg|phimap|contech|bim|interferencia\s+drenaje|visor\s+pdf\s+y\s+dwg)\b", "contech software"),
            (r"\b(?:terreno\s+industrial|lote\s+industrial|vender\s+(?:un\s+)?terreno|concesi[oó]n\s+de\s+aguas?|parque\s+industrial|bodegas?\s+log[ií]sticas?)\b", "desarrollo industrial"),
            (r"\bobras?\s+civiles?\b", "obras civiles"),
            (r"\bgestion\s+(?:de\s+)?cartera\b", "gestion de cartera"),
            (r"\bseguridad\s+privada\b", "seguridad privada"),
            (r"\bmantenimiento\s+locativo\b", "mantenimiento"),
            (r"\b(?:lockers?|casilleros?|muebles?\s+met[aá]licos?|estanter[ií]as?\s+met[aá]licas?)\b", "lockers mobiliario"),
        ]
        compound_kws = []
        for pat, canonical in compound_patterns:
            if re.search(pat, lower):
                if canonical not in compound_kws:
                    compound_kws.append(canonical)

        # Domain-driven authoritative CIIU enrichment
        domain_ciius: List[str] = []
        if any(k in compound_kws for k in ("videoconferencia", "audiovisuales", "telecomunicaciones")):
            for c in ("4652", "4651", "2630"):
                if c not in ciiu_codes and c not in domain_ciius:
                    domain_ciius.append(c)
        if any(k in compound_kws for k in ("diseño", "branding", "regalos corporativos", "pinturas", "artes graficas")):
            for c in ("7410", "1811", "7310", "3299", "2022"):
                if c not in ciiu_codes and c not in domain_ciius:
                    domain_ciius.append(c)
        if "logistica ecommerce" in compound_kws:
            for c in ("4791", "4771", "4772", "4641"):
                if c not in ciiu_codes and c not in domain_ciius:
                    domain_ciius.append(c)
            if not explicit_directionality:
                directionality = "vendor_to_clients"
            roles = ["Gerente de E-commerce", "Director de Logística", "Líder de Operaciones", "Gerente General"]
        if "contech software" in compound_kws:
            contech_ciius = ["4111", "4112", "4290", "7110", "6810"]
            domain_ciius = contech_ciius + [c for c in domain_ciius if c not in ("7410", "1811", "7310", "3299", "2022") and c not in contech_ciius]
            if not explicit_directionality:
                directionality = "vendor_to_clients"
            roles = ["Director de Obra", "Gerente de Proyectos", "BIM Manager", "Director de Construcción", "Gerente Técnico", "Ingeniero Residente"]
            sectors = ["construccion_obras_civiles", "arquitectura_ingenieria_consultoria"]
        if "desarrollo industrial" in compound_kws:
            for c in ("4111", "6810", "5210", "6820"):
                if c not in ciiu_codes and c not in domain_ciius:
                    domain_ciius.append(c)
            if not explicit_directionality:
                directionality = "vendor_to_clients"
            roles = ["Director de Nuevos Negocios", "Gerente de Proyectos", "Director de Expansión", "Gerente General"]
        if "lockers mobiliario" in compound_kws:
            lockers_ciius = ["3110", "3100", "2599", "4644"]
            domain_ciius = lockers_ciius + [c for c in domain_ciius if c not in lockers_ciius]
            ciiu_codes = list(domain_ciius)  # Authoritative furniture/lockers CIIUs supersede noisy BM25
            if not explicit_directionality:
                directionality = "client_to_vendors"
            roles = ["Gerente de Ventas", "Director Comercial", "Gerente General", "Ejecutivo de Cuentas"]
            sectors = ["muebles_oficina_lockers", "manufacturing_industrial"]

        if domain_ciius and not ("lockers mobiliario" in compound_kws):
            ciiu_codes = domain_ciius + [c for c in ciiu_codes if c not in domain_ciius]

        # Remove prompt meta-words and static + DB-learned Spanish stopwords
        effective_stops = self.get_effective_stop_words()
        raw_words = [w for w in re.findall(r"\b[a-záéíóúñ]{4,}\b", lower) if w not in effective_stops]
        # Normalize plurals (e.g. coworkings -> coworking)
        words = list(compound_kws)
        for w in raw_words:
            norm_w = w[:-1] if w.endswith("s") and len(w) > 5 and not w.endswith("ss") else w
            if norm_w not in effective_stops and norm_w not in words:
                words.append(norm_w)
        keywords_include = words[:6]

        # Exclusions: Only match explicit negative intent commands, NEVER marketing benefits like "sin construirlo" or "sin instalaciones complejas"
        keywords_exclude = []
        exclude_match = re.search(r"(?:no incluir|excluir|excepto|sin incluir|no quiero|omitir)\s+([a-záéíóúñ\s,]+)", lower)
        if not exclude_match:
            exclude_match = re.search(r"\bsin\s+(intermediarios|terceros|comisionistas|personas\s+naturales|colegios?\s+p[uú]blicos?|entidades?\s+p[uú]blicas?|gobierno)\b", lower)
        if exclude_match:
            ex_terms = [t.strip() for t in exclude_match.group(1).split(",") if len(t.strip()) > 3]
            keywords_exclude.extend(ex_terms[:4])

        # Build structured Intent Contract & Reviewer Rubric (positive vs negative guardrails)
        rubric_must_be: List[str] = list(keywords_include[:5])
        rubric_must_not_be: List[str] = list(keywords_exclude)
        if "lockers mobiliario" in compound_kws:
            rubric_must_be = ["lockers", "casilleros", "muebles metalicos", "mobiliario de oficina", "estanterias"]
            for neg in ("software", "computadores", "servidores", "tecnologia informatica", "telecomunicaciones", "obra civil"):
                if neg not in rubric_must_not_be:
                    rubric_must_not_be.append(neg)
        elif any(k in compound_kws for k in ("videoconferencia", "audiovisuales", "telecomunicaciones")):
            for neg in ("construccion", "obra civil", "alimentos", "limpieza", "vigilancia"):
                if neg not in rubric_must_not_be:
                    rubric_must_not_be.append(neg)
        elif "contech software" in compound_kws:
            for neg in ("alimentos", "restaurante", "ropa", "calzado", "peluqueria"):
                if neg not in rubric_must_not_be:
                    rubric_must_not_be.append(neg)

        # RFQ specifications if buyer mode
        rfq_specifications = None
        if directionality == "client_to_vendors":
            rfq_specifications = prompt.strip()

        is_national = any(
            k in lower for k in ("toda colombia", "todo colombia", "todo el pais", "todo el país", "cobertura nacional", "nivel nacional", "toda republica dominicana", "todo ecuador")
        ) or any(loc.get("city") in ("Colombia", "Nacional", "all") for loc in location_allocations)
        geographic_scope = "national" if is_national else "metro_area"

        concept = "Prospección de clientes B2B" if directionality == "vendor_to_clients" else "Homologación y cotización con proveedores"
        if "contech software" in compound_kws:
            concept = "Software ConTech / Planoteca y Obras. Perfil objetivo: Constructoras de edificaciones, obras civiles y consultoría de ingeniería."
        elif "logistica ecommerce" in compound_kws:
            concept = "Plataforma logística e-commerce. Perfil objetivo: Comercios electrónicos, retail de moda y tiendas online."
        elif "desarrollo industrial" in compound_kws:
            concept = "Desarrollo de predios y parques industriales. Perfil objetivo: Constructoras, promotores y operadores logísticos."
        elif "lockers mobiliario" in compound_kws:
            concept = "Fabricación y suministro de casilleros / lockers metálicos y mobiliario. Perfil objetivo: Fabricantes y distribuidores mayoristas de muebles metálicos."

        return {
            "directionality": directionality,
            "business_understanding": concept,
            "sectors": sectors[:3],
            "ciiu_codes": ciiu_codes,
            "roles": roles[:5],
            "locations": location_allocations,
            "geographic_scope": geographic_scope,
            "geographic_ambiguity": geographic_ambiguity,
            "suggested_jurisdictions": suggested_jurisdictions,
            "is_homonym": is_homonym,
            "homonym_token": homonym_token,
            "unsupported_jurisdiction": unsupported_jurisdiction,
            "limit": limit,
            "tier": tier,
            "tier_notice": tier_notice,
            "rfq_specifications": rfq_specifications,
            "keywords_include": keywords_include,
            "keywords_exclude": keywords_exclude,
            "reviewer_rubric": {
                "must_be": rubric_must_be,
                "must_not_be": rubric_must_not_be,
            },
            "discovered_tokens": {
                "raw_keywords": words[:10],
                "primary_country": primary_country,
                "isic_matches": [
                    {"code": m[0].code, "title": m[0].title, "score": round(m[1], 2)}
                    for m in matches
                ],
            },
            "confidence_score": 0.95 if matches else 0.70,
        }

    def _parse_with_gemini_flash(self, prompt: str) -> Dict[str, Any]:
        """
        Parses complex or unstructured briefs using Gemini Flash via HTTP REST.
        Tries latest production Gemini Flash models with graceful fallback.
        """
        system_instruction = (
            "You are Michito AI, an expert B2B Search Architect and Query Compiler for official corporate registries "
            "in Colombia 🇨🇴, Dominican Republic 🇩🇴, and Ecuador 🇪🇨.\n"
            "Analyze pitches, marketing brochures, complex requests, or unstructured text, and compile an exact B2B Target Specification (ICP).\n"
            "Output a strictly valid JSON object matching this schema:\n"
            "{\n"
            '  "directionality": "vendor_to_clients" (if offering/selling a product, SaaS, service, or pitch) or "client_to_vendors" (if buying/procuring/RFQ),\n'
            '  "business_understanding": "A concise 1-2 sentence Spanish explanation of what is being offered and exactly who the target B2B buyer profile (ICP) is.",\n'
            '  "sectors": ["slug_sector_name"],\n'
            '  "ciiu_codes": ["3 to 6 official 4-digit ISIC/CIIU codes of the TARGET COMPANIES (e.g. if selling ConTech/blueprints: construction companies 4111, 4112, civil works 4290, engineering/architecture firms 7110; if selling e-commerce logistics: online retail stores 4791, 4771)"],\n'
            '  "roles": ["Target executive decision-maker titles (e.g. Director de Obra, Gerente de Proyectos, BIM Manager)"],\n'
            '  "locations": [{"country": "CO"|"DO"|"EC", "region": "Department/State", "city": "City name", "allocated_leads": 15}],\n'
            '  "geographic_ambiguity": true or false,\n'
            '  "suggested_jurisdictions": ["DO", "CO", "EC"],\n'
            '  "limit": integer total volume (default 25),\n'
            '  "tier": 1 (directory) | 2 (decision maker email+phone) | 3 (financial EBITDA / litigation audit, ONLY if all locations are in CO),\n'
            '  "rfq_specifications": "tender requirements or null",\n'
            '  "keywords_include": ["3 to 5 substantive nouns that appear in legal corporate objects in registries (e.g. constructora, obras civiles, edificaciones, ingenieria civil). Never include generic marketing slogans or features like planoteca, visor, offline, conecta."],\n'
            '  "keywords_exclude": ["true negative exclusion filters requested by the user (e.g. intermediarios, agencias). NEVER include benefits or marketing terms (e.g. do NOT exclude construir)."],\n'
            '  "website_filter": "any" | "no_website_only" (if the user specifically wants active companies WITHOUT a website, e.g. to pitch web design) | "require_website",\n'
            '  "reviewer_rubric": {"must_be": ["3-5 concrete product/service offerings a matching company MUST provide"], "must_not_be": ["3-6 unrelated industries/sectors that commonly cause false positives in registries and MUST be rejected (e.g. for furniture/lockers: software, computadores, servidores, telecomunicaciones, obra civil)"]},\n'
            '  "confidence_score": float between 0.85 and 0.99\n'
            "}\n"
            "CRITICAL RULES:\n"
            "1. 'keywords_include' MUST ONLY contain specific industry/product nouns or compound phrases (e.g. 'constructora', 'obras civiles', 'edificaciones', 'alimentos'). NEVER output solitary generic words like 'desarrollo', 'distribuidora', 'empresa', 'proveedor', 'mayorista', 'fabricante', 'soluciones', or 'servicios'.\n"
            "2. If the user allocates specific counts per city (e.g. 'Cali unas 50 y Barranquilla 40 y en todo Colombia 10'), allocate exact numbers in 'allocated_leads' for each location.\n"
            "3. Tier 3 is strictly restricted to orders where 100% of locations are in Colombia ('CO'). If locations include 'DO', 'EC', or are mixed, tier MUST be 2 or 1.\n"
            "4. SPATIAL & REGIONAL DISAMBIGUATION: If the user mentions 'republica', 'en toda republica', 'RD', 'Piantini', 'Naco', 'Santo Domingo', resolve country to 'DO' (Dominican Republic). If the user mentions street addresses or coordinates, reverse-geocode to the corresponding municipality/country. If location is genuinely ambiguous or omitted, set 'geographic_ambiguity': true and list suggested_jurisdictions.\n"
            "5. HARDWARE & BRAND PROCUREMENT CIIUs: When the buyer asks for suppliers/resellers of physical technology, computers, cameras, videoconferencing, audio/visual gear, or branded hardware (e.g. Logitech, Cisco, Poly, HP, Dell), ALWAYS include wholesale equipment CIIU codes '4651' (Computers & Peripherals) and '4652' (Electronic & Telecommunications Equipment) — never rely solely on software/repair codes like 6209 or 9511.\n"
            "6. CLASSIFY THE TARGET SUPPLIER, NEVER THE BUYER'S WORKSPACE: When 'directionality' is 'client_to_vendors', 'ciiu_codes' and 'sectors' MUST classify the SUPPLIER/MANUFACTURER/WHOLESALER industry, NEVER the buyer's environment! Example: if an office/coworking buyer asks for suppliers of lockers, metal cabinets, shelving, or office furniture ('proveedores de lockers para oficinas y coworking'), classify suppliers under furniture/metal manufacturing & wholesale ('3110', '2599', '4649', '4659') and sector 'manufacturing_industrial' — NEVER real estate ('6820') or maritime/warehousing ('5011', '5210')."
        )

        base_body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }

        from src.application.services.ai_model_router import GLOBAL_AI_MODEL_ROUTER

        models_to_try = GLOBAL_AI_MODEL_ROUTER.get_ordered_models()
        last_error = None
        usage_data = {}
        chosen_model = None
        deadline = time.monotonic() + 7.5

        for model_name in models_to_try:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                last_error = last_error or "Gemini parse wall-clock budget (7.5s) exceeded"
                break
            url, headers, body = GLOBAL_AI_MODEL_ROUTER.build_gemini_request(model_name, self.api_key, base_body)
            try:
                with httpx.Client(timeout=min(4.5, remaining)) as client:
                    resp = client.post(url, headers=headers, json=body)
                    resp.raise_for_status()
                    data = resp.json()
                text_response = data["candidates"][0]["content"]["parts"][0]["text"]
                usage_data = data.get("usageMetadata", {})
                chosen_model = model_name
                result = json.loads(text_response)
                GLOBAL_AI_MODEL_ROUTER.record_success(model_name)
                break
            except Exception as e:
                status_code = getattr(getattr(e, "response", None), "status_code", None)
                last_error = re.sub(r"key=[^&\s'\"]+", "key=[REDACTED]", str(e))
                GLOBAL_AI_MODEL_ROUTER.record_failure(model_name, status_code=status_code, reason=last_error)
                continue
        else:
            raise RuntimeError(f"All Gemini Flash models failed. Last error: {last_error}")

        # Basic sanitization
        if "directionality" not in result or result["directionality"] not in ("vendor_to_clients", "client_to_vendors"):
            result["directionality"] = "vendor_to_clients"

        # Sanitize keywords_include: purge any accidental commercial stopwords (static + DB-learned) and lone polysemic unigrams
        effective_stops = self.get_effective_stop_words()
        if "keywords_include" in result and isinstance(result["keywords_include"], list):
            sanitized_kws = []
            for kw in result["keywords_include"]:
                clean_k = str(kw).strip().lower()
                if " " not in clean_k and clean_k in effective_stops:
                    continue
                if clean_k and len(clean_k) >= 3 and clean_k not in sanitized_kws:
                    sanitized_kws.append(clean_k)
            result["keywords_include"] = sanitized_kws

        # Sanitize cross-border Tier 3 restriction
        locs = result.get("locations", [])
        if any(l.get("country") != "CO" for l in locs) and result.get("tier") == 3:
            result["tier"] = 2
            result["tier_notice"] = (
                "Tier 3 (Auditoría Financiera NIIF & Litigios) está disponible exclusivamente para entidades registradas en Colombia "
                "debido a la centralización pública de estados contables en la Superintendencia de Sociedades. Para pedidos con "
                "cobertura en Ecuador o República Dominicana, el nivel estándar de prospección comercial es Tier 2 (Contactos Directos Verificados)."
            )

        # Ambiguity sanitization
        if "geographic_ambiguity" not in result:
            result["geographic_ambiguity"] = False
        if "suggested_jurisdictions" not in result:
            result["suggested_jurisdictions"] = []

        # Financial Observability: Record Token Usage & Incurred Cost
        prompt_tokens = usage_data.get("promptTokenCount", 0)
        candidates_tokens = usage_data.get("candidatesTokenCount", 0)
        total_tokens = usage_data.get("totalTokenCount", prompt_tokens + candidates_tokens)
        cost_cop = round(((prompt_tokens * 0.075 / 1_000_000) + (candidates_tokens * 0.30 / 1_000_000)) * 4100, 4)

        result["token_usage"] = {
            "model": chosen_model,
            "prompt_tokens": prompt_tokens,
            "candidates_tokens": candidates_tokens,
            "total_tokens": total_tokens,
            "cost_cop": cost_cop,
        }

        result["discovered_tokens"] = {
            "gemini_parsed": True,
            "raw_text": prompt,
            "token_usage": result["token_usage"],
        }
        return result

    def batch_classify_ambiguous_companies(
        self,
        companies: List[Dict[str, Any]],
        country_code: str = "CO",
    ) -> List[Dict[str, Any]]:
        """
        Classifies ambiguous companies via local BM25 with batched Gemini 2.5 Flash fallback.
        """
        try:
            from src.application.services.semantic_classification_service import SemanticClassificationService
        except ImportError:
            from backend.src.application.services.semantic_classification_service import SemanticClassificationService
        classifier = SemanticClassificationService(api_key=self.api_key)
        return classifier.batch_classify_ambiguous_companies(companies, country_code=country_code)
