#!/usr/bin/env python3
"""
Layer 1 Free Open Data Commercial Registry Ingestion CLI.
Loads official, public, free nationwide commercial & tax registries directly into
Michito's PostgreSQL/SQLite Lakehouse (`companies` table) across LATAM:

  - 🇩🇴 Dominican Republic: DGII Bulk RNC Catalog (`DGII_RNC.zip` -> `DGII_RNC.TXT`)
  - 🇨🇴 Colombia: Confecámaras RUES Open Data (`datos.gov.co` dataset `c82u-588k`)
  - 🇪🇨 Ecuador: SRI Catastro RUC CSV (`sri.gob.ec/datasets` / `datosabiertos.gob.ec`)

Usage:
  python backend/scripts/ingest_open_registries.py --country DO --source dgii-zip --limit 50000
  python backend/scripts/ingest_open_registries.py --country CO --source rues-soda --cities Medellín,Bogotá --limit 2000
  python backend/scripts/ingest_open_registries.py --country EC --source sri-csv --file /path/to/SRI_RUC.csv --limit 50000
"""

import argparse
import csv
import io
import logging
import os
import re
import sys
import time
import urllib.request
import zipfile
from typing import Any, Dict, Iterable, List, Optional

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.registries.colombia.rues_soda_adapter import RuesSodaAdapter

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [OpenRegistryIngest] %(message)s",
)
logger = logging.getLogger(__name__)

DGII_RNC_ZIP_URL = "https://dgii.gov.do/app/WebApps/Consultas/RNC/DGII_RNC.zip"

CORPORATE_SUFFIX_RE = re.compile(
    r"\b(S\.?R\.?L\.?|S\.?A\.?S\.?|S\.?A\.?|E\.?I\.?R\.?L\.?|LTDA\.?|CIA\.?\s*LTDA\.?|INC\.?|CORP\.?|COMERCIAL|DISTRIBUIDORA|IMPORTADORA|INDUSTRIAS|SOLUCIONES|GRUPO|SERVICIOS)\b",
    re.IGNORECASE,
)


def parse_dgii_rnc_lines(
    lines: Iterable[str],
    corporate_only: bool = True,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Parses pipe-delimited lines from official Dominican Republic DGII_RNC.TXT.
    Columns (typical 11 fields):
      0: RNC/Cédula | 1: Razón Social | 2: Nombre Comercial | 3: Actividad Económica |
      4..7: Category/Local Admin/Dates | 8: Fecha Constitución | 9: Estado | 10: Régimen
    """
    records: List[Dict[str, Any]] = []
    seen = set()

    for raw_line in lines:
        line = raw_line.strip()
        if not line or "|" not in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue

        raw_rnc = re.sub(r"\D", "", parts[0])
        if not raw_rnc or raw_rnc in seen:
            continue

        # Identify status token (typically parts[9] or any token matching ACTIVO/SUSPENDIDO/DADO DE BAJA)
        status_tokens = [p.upper() for p in parts[4:] if p]
        if any(s in ("SUSPENDIDO", "CESE TEMPORAL", "DADO DE BAJA", "INACTIVO", "ANULADO") for s in status_tokens):
            continue
        if status_tokens and not any("ACTIVO" in s for s in status_tokens):
            # Keep only confirmed active entries when status columns are present
            continue

        legal_name = parts[1].strip()
        trade_name = parts[2].strip() if len(parts) > 2 else ""
        activity = parts[3].strip() if len(parts) > 3 else ""

        if not legal_name or len(legal_name) < 3:
            continue

        # Corporate entity filter: Dominican company RNCs are 9 digits (11 digits = personal cédula)
        if corporate_only and len(raw_rnc) != 9 and not CORPORATE_SUFFIX_RE.search(f"{legal_name} {trade_name}"):
            continue

        seen.add(raw_rnc)
        records.append(
            {
                "tax_id": raw_rnc,
                "country": "DO",
                "legal_name": legal_name.title(),
                "trade_name": trade_name.title() if trade_name else None,
                "municipality": "Nacional",
                "department": "República Dominicana",
                "macrosector": activity[:120] if activity else "Registro Tributario DGII",
                "business_summary": activity if activity else None,
                "corporate_type": "Persona Jurídica Activa (DGII RNC)",
            }
        )
        if limit and len(records) >= limit:
            break

    return records


def _download_bytes_with_retries(
    url: str,
    attempts: int = 4,
    timeout: int = 120,
    expect_zip: bool = False,
) -> bytes:
    """
    Downloads large official open-data ZIP/CSV archives with automatic HTTP Range resume
    (handles portals like dgii.gov.do that drop single TCP streams around ~8 MB) and
    optional ZIP integrity validation before returning.
    """
    last_err: Optional[Exception] = None
    range_chunk = 4 * 1024 * 1024  # 4 MB chunks stay safely below ~8 MB WAF stream cutoffs

    for attempt in range(1, attempts + 1):
        try:
            buf = bytearray()
            total_size: Optional[int] = None

            # Initial request (try normal stream first to inspect Content-Length)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MichitoB2BIntelligence/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_size = int(cl)
                while True:
                    block = resp.read(256 * 1024)
                    if not block:
                        break
                    buf.extend(block)

            # If server truncated stream early (e.g. 8 MB of 22 MB), resume via HTTP Range chunks
            range_retries = 0
            while total_size is not None and len(buf) < total_size and range_retries < 16:
                range_retries += 1
                start_byte = len(buf)
                end_byte = min(start_byte + range_chunk - 1, total_size - 1)
                logger.info(
                    f"Resuming partial download ({len(buf)/(1024*1024):.1f}/{total_size/(1024*1024):.1f} MB) "
                    f"via Range bytes={start_byte}-{end_byte}..."
                )
                r_req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0 MichitoB2BIntelligence/1.0",
                        "Range": f"bytes={start_byte}-{end_byte}",
                    },
                )
                with urllib.request.urlopen(r_req, timeout=timeout) as r_resp:
                    if getattr(r_resp, "status", 200) != 206:
                        raise RuntimeError(f"Server did not honor HTTP Range resume (status={getattr(r_resp, 'status', None)})")
                    chunk_data = r_resp.read()
                    if not chunk_data:
                        raise RuntimeError("Empty chunk during HTTP Range resume")
                    buf.extend(chunk_data)

            data = bytes(buf)
            if total_size is not None and len(data) < total_size:
                raise RuntimeError(f"Incomplete download: received {len(data)} of {total_size} bytes")
            if expect_zip and not zipfile.is_zipfile(io.BytesIO(data)):
                raise zipfile.BadZipFile(f"Downloaded payload ({len(data)} bytes) is not a valid ZIP archive")
            return data
        except Exception as err:
            last_err = err
            logger.warning(f"Download attempt {attempt}/{attempts} failed ({type(err).__name__}: {err}). Retrying...")
            if attempt < attempts:
                time.sleep(2.0 * attempt)
    raise RuntimeError(f"Failed to download {url} after {attempts} attempts: {last_err}")


def ingest_dgii_rnc_zip(
    db_adapter: SqlOrderAdapter,
    source_path_or_url: str = DGII_RNC_ZIP_URL,
    limit: Optional[int] = 50000,
    batch_size: int = 3000,
) -> Dict[str, Any]:
    """Downloads (or reads locally) official DGII_RNC.zip and bulk-upserts active DR companies into Lakehouse."""
    t0 = time.time()
    if source_path_or_url.startswith(("http://", "https://")):
        logger.info(f"Downloading official DGII RNC catalog from {source_path_or_url}...")
        raw_bytes = _download_bytes_with_retries(source_path_or_url, attempts=4, timeout=120, expect_zip=True)
        logger.info(f"Downloaded verified ZIP ({len(raw_bytes) / (1024 * 1024):.1f} MB) in {round(time.time() - t0, 1)}s.")
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    else:
        zf = zipfile.ZipFile(source_path_or_url, "r")

    txt_members = [m for m in zf.namelist() if m.lower().endswith(".txt")]
    if not txt_members:
        raise ValueError("No .TXT catalog found inside DGII_RNC.zip")

    total_parsed = 0
    total_upserted = 0
    with zf.open(txt_members[0]) as fh:
        text_stream = io.TextIOWrapper(fh, encoding="latin-1", errors="replace")
        parsed = parse_dgii_rnc_lines(text_stream, corporate_only=True, limit=limit)
        total_parsed = len(parsed)
        logger.info(f"[DGII 🇩🇴] Parsed {total_parsed} active corporations. Starting bulk PostgreSQL upsert...")
        for i in range(0, len(parsed), batch_size):
            total_upserted += db_adapter.upsert_registry_companies(parsed[i : i + batch_size], country="DO")
            if total_upserted % 30000 < batch_size or total_upserted == total_parsed:
                logger.info(f"[DGII 🇩🇴] Bulk upsert progress: {total_upserted}/{total_parsed} ({round(time.time() - t0, 1)}s)")

    elapsed = round(time.time() - t0, 2)
    logger.info(f"[DGII 🇩🇴] Parsed {total_parsed} active corporations, upserted {total_upserted} in {elapsed}s.")
    return {"country": "DO", "parsed": total_parsed, "upserted": total_upserted, "elapsed_seconds": elapsed}


def parse_sri_ruc_csv(
    csv_stream: io.TextIOBase,
    corporate_only: bool = True,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Parses official Ecuador SRI Catastro RUC CSV exports (`datosabiertos.gob.ec` / `sri.gob.ec/datasets`).
    Auto-detects `;` vs `,` delimiter and handles standard SRI column names.
    """
    sample = csv_stream.read(4096)
    csv_stream.seek(0)
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.DictReader(csv_stream, delimiter=delimiter)

    records: List[Dict[str, Any]] = []
    seen = set()

    for row in reader:
        norm = {str(k or "").strip().upper(): str(v or "").strip() for k, v in row.items()}
        ruc = re.sub(r"\D", "", norm.get("NUMERO_RUC") or norm.get("RUC") or "")
        if not ruc or len(ruc) < 10 or ruc in seen:
            continue

        estado = (norm.get("ESTADO_CONTRIBUYENTE") or norm.get("ESTADO") or "ACTIVO").upper()
        if "ACTIVO" not in estado:
            continue

        tipo = (norm.get("TIPO_CONTRIBUYENTE") or norm.get("CLASE_CONTRIBUYENTE") or "").upper()
        legal_name = norm.get("RAZON_SOCIAL") or norm.get("NOMBRE_COMERCIAL") or ""
        trade_name = norm.get("NOMBRE_COMERCIAL") or ""
        if not legal_name or len(legal_name) < 3:
            continue

        if corporate_only and "PERSONA NATURAL" in tipo and not CORPORATE_SUFFIX_RE.search(f"{legal_name} {trade_name}"):
            continue

        ciiu = re.sub(r"\D", "", norm.get("CODIGO_CIIU") or norm.get("CIIU") or "")[:4]
        activity = norm.get("ACTIVIDAD_ECONOMICA") or norm.get("DESCRIPCION_ACTIVIDAD") or ""
        canton = (norm.get("DESCRIPCION_CANTON") or norm.get("CANTON") or "Quito").title()
        provincia = (norm.get("DESCRIPCION_PROVINCIA") or norm.get("PROVINCIA") or "Pichincha").title()

        seen.add(ruc)
        records.append(
            {
                "tax_id": ruc,
                "country": "EC",
                "legal_name": legal_name.title(),
                "trade_name": trade_name.title() if trade_name else None,
                "municipality": canton,
                "department": provincia,
                "primary_ciiu": ciiu or None,
                "macrosector": activity[:120] if activity else "Catastro Tributario SRI",
                "business_summary": activity if activity else None,
                "corporate_type": tipo.title() if tipo else "Sociedad Activa (SRI RUC)",
            }
        )
        if limit and len(records) >= limit:
            break

    return records


def ingest_sri_ruc_csv(
    db_adapter: SqlOrderAdapter,
    csv_path: str,
    limit: Optional[int] = 50000,
    batch_size: int = 1000,
) -> Dict[str, Any]:
    """
    Ingests official Ecuador SRI Catastro RUC CSV/ZIP into Lakehouse.
    Supports local paths (.csv or .zip), HTTP/HTTPS URLs, and GCS URIs (gs://bucket/key).
    """
    t0 = time.time()
    raw_bytes: Optional[bytes] = None
    is_zip = csv_path.lower().endswith(".zip")

    if csv_path.startswith(("http://", "https://")):
        logger.info(f"[SRI 🇪🇨] Downloading official SRI RUC dataset from {csv_path}...")
        raw_bytes = _download_bytes_with_retries(csv_path, attempts=3, timeout=180)
    elif csv_path.startswith("gs://"):
        import importlib
        storage = importlib.import_module("google.cloud.storage")
        without_scheme = csv_path[5:]
        bucket_name, blob_path = without_scheme.split("/", 1)
        logger.info(f"[SRI 🇪🇨] Downloading SRI RUC dataset from GCS {csv_path}...")
        client = storage.Client()
        raw_bytes = client.bucket(bucket_name).blob(blob_path).download_as_bytes()
    else:
        with open(csv_path, "rb") as fh:
            raw_bytes = fh.read()

    if is_zip or (raw_bytes and raw_bytes[:2] == b"PK"):
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
        csv_members = [m for m in zf.namelist() if m.lower().endswith((".csv", ".txt"))]
        if not csv_members:
            raise ValueError("No .CSV/.TXT catalog found inside SRI RUC archive")
        with zf.open(csv_members[0]) as zfh:
            text_stream = io.TextIOWrapper(zfh, encoding="latin-1", errors="replace")
            parsed = parse_sri_ruc_csv(text_stream, corporate_only=True, limit=limit)
    else:
        text_stream = io.StringIO(raw_bytes.decode("latin-1", errors="replace"))
        parsed = parse_sri_ruc_csv(text_stream, corporate_only=True, limit=limit)

    total_upserted = 0
    for i in range(0, len(parsed), batch_size):
        total_upserted += db_adapter.upsert_registry_companies(parsed[i : i + batch_size], country="EC")
    elapsed = round(time.time() - t0, 2)
    logger.info(f"[SRI 🇪🇨] Parsed {len(parsed)} active corporations, upserted {total_upserted} in {elapsed}s.")
    return {"country": "EC", "source": "sri_ruc", "parsed": len(parsed), "upserted": total_upserted, "elapsed_seconds": elapsed}


def ingest_ecuador_open_registries(
    db_adapter: SqlOrderAdapter,
    sri_source: Optional[str] = None,
    cities: Optional[List[str]] = None,
    limit: int = 50000,
    limit_per_city: int = 100,
) -> Dict[str, Any]:
    """
    Refreshes Ecuador Lakehouse inventory non-destructively:
      - Uses bulk SRI RUC CSV/ZIP when `sri_source` (or EC_SRI_RUC_URL) is configured.
      - Otherwise refreshes live active corporations via SERCOP + SuperCias across major cities.
    """
    effective_source = (sri_source or os.getenv("EC_SRI_RUC_URL") or "").strip()
    if effective_source:
        return ingest_sri_ruc_csv(db_adapter, csv_path=effective_source, limit=limit)

    t0 = time.time()
    target_cities = cities or ["Quito", "Guayaquil", "Cuenca", "Ambato", "Manta"]
    total_discovered = 0
    total_upserted = 0

    from src.adapters.registries.ecuador.sercop_ecuador_adapter import SercopEcuadorAdapter
    from src.adapters.registries.ecuador.supercias_ecuador_adapter import SuperciasEcuadorAdapter

    sercop = SercopEcuadorAdapter(timeout=20)
    supercias = SuperciasEcuadorAdapter(timeout=15)

    for city in target_cities:
        combined: List[Dict[str, Any]] = []
        for adapter_name, adapter_obj in (("sercop", sercop), ("supercias", supercias)):
            try:
                rows = adapter_obj.fetch_candidates(city=city, limit=limit_per_city)
                for r in rows or []:
                    tid = str(r.get("tax_id") or r.get("ruc") or "").strip()
                    cname = str(r.get("company_name") or r.get("legal_name") or "").strip()
                    if not tid or not cname:
                        continue
                    combined.append(
                        {
                            "tax_id": tid,
                            "country": "EC",
                            "legal_name": cname,
                            "trade_name": r.get("trade_name"),
                            "municipality": r.get("city") or city,
                            "department": r.get("province") or r.get("department"),
                            "address": r.get("address"),
                            "primary_ciiu": r.get("ciiu_code") or None,
                            "macrosector": r.get("sector") or f"Registro {adapter_name.upper()}",
                            "business_summary": r.get("business_summary") or r.get("activity_description"),
                            "corporate_type": r.get("corporate_type") or "Sociedad Activa (EC)",
                        }
                    )
            except Exception as err:
                logger.warning(f"[EC {adapter_name}] City '{city}' refresh skipped: {err}")

        total_discovered += len(combined)
        if combined:
            total_upserted += db_adapter.upsert_registry_companies(combined, country="EC")

    elapsed = round(time.time() - t0, 2)
    logger.info(
        f"[EC 🇪🇨] Refreshed {total_discovered} active corporations via SERCOP/SuperCias, "
        f"upserted {total_upserted} in {elapsed}s."
    )
    return {
        "country": "EC",
        "source": "sercop_supercias",
        "parsed": total_discovered,
        "upserted": total_upserted,
        "elapsed_seconds": elapsed,
    }


def ingest_rues_colombia(
    db_adapter: SqlOrderAdapter,
    cities: Optional[List[str]] = None,
    limit_per_city: int = 500,
    offset: int = 0,
    page_size: int = 500,
) -> Dict[str, Any]:
    """Ingests active Colombian commercial corporations from Confecámaras RUES (`c82u-588k`) into Lakehouse."""
    t0 = time.time()
    target_cities = cities or [
        "Medellín",
        "Bogotá",
        "Cali",
        "Barranquilla",
        "Bucaramanga",
        "Cartagena",
        "Pereira",
        "Manizales",
        "Cúcuta",
        "Ibagué",
    ]
    adapter = RuesSodaAdapter()
    total_discovered = 0
    total_upserted = 0

    for city in target_cities:
        fetched_for_city = 0
        cur_offset = offset
        while fetched_for_city < limit_per_city:
            batch_lim = min(page_size, limit_per_city - fetched_for_city)
            rows = adapter.fetch_candidates(city=city, limit=batch_lim, offset=cur_offset)
            if not rows:
                break
            total_discovered += len(rows)
            fetched_for_city += len(rows)
            normalized = [
                {
                    "tax_id": r["tax_id"],
                    "country": "CO",
                    "legal_name": r["company_name"],
                    "trade_name": r.get("trade_name"),
                    "municipality": r.get("city") or city,
                    "department": r.get("department"),
                    "address": r.get("address"),
                    "primary_ciiu": r.get("ciiu_code") or None,
                    "macrosector": r.get("sector"),
                    "business_summary": r.get("business_summary"),
                    "corporate_type": r.get("corporate_type"),
                }
                for r in rows
            ]
            total_upserted += db_adapter.upsert_registry_companies(normalized, country="CO")
            if len(rows) < batch_lim:
                break
            cur_offset += len(rows)

    elapsed = round(time.time() - t0, 2)
    logger.info(f"[RUES 🇨🇴] Discovered {total_discovered} active corporations, upserted {total_upserted} in {elapsed}s.")
    return {"country": "CO", "source": "rues_soda", "parsed": total_discovered, "upserted": total_upserted, "elapsed_seconds": elapsed}


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest free Layer 1 Open Data registries into Michito Lakehouse.")
    parser.add_argument("--country", required=True, choices=["CO", "DO", "EC"])
    parser.add_argument("--source", required=True, choices=["dgii-zip", "rues-soda", "sri-csv"])
    parser.add_argument("--file", default=None, help="Local path to DGII_RNC.zip or SRI_RUC.csv")
    parser.add_argument("--cities", default=None, help="Comma-separated city list for RUES SODA")
    parser.add_argument("--limit", type=int, default=50000, help="Max corporate records to ingest")
    parser.add_argument("--offset", type=int, default=0, help="Pagination offset for RUES SODA")
    args = parser.parse_args()

    db_adapter = SqlOrderAdapter()
    if args.source == "dgii-zip":
        ingest_dgii_rnc_zip(db_adapter, source_path_or_url=args.file or DGII_RNC_ZIP_URL, limit=args.limit)
    elif args.source == "rues-soda":
        city_list = [c.strip() for c in args.cities.split(",")] if args.cities else None
        ingest_rues_colombia(db_adapter, cities=city_list, limit_per_city=args.limit, offset=args.offset)
    elif args.source == "sri-csv":
        if not args.file:
            logger.error("--file is required for sri-csv ingestion.")
            return 1
        ingest_sri_ruc_csv(db_adapter, csv_path=args.file, limit=args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
