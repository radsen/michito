#!/usr/bin/env python3
"""
Registry Cache Pre-Warming & Delta Sync CLI Tool.
Crawls official statutory procurement and corporate registries (🇨🇴 SECOP II, 🇩🇴 DGCP, 🇪🇨 SuperCias),
enriches digital contact footprints via WebsiteAuditor, and idempotently upserts verified entities
into the Cloud SQL PostgreSQL Lakehouse mirror (CompanyModel 3NF schema).

Usage:
  python scripts/prewarm_registry_cache.py --country CO --cities Medellín,Bogotá --limit 50
  python scripts/prewarm_registry_cache.py --country DO --cities "Santo Domingo,Santiago" --limit 30
  python scripts/prewarm_registry_cache.py --country EC --cities Quito,Guayaquil --limit 30
"""

import sys
import os
import argparse
import time
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

# Ensure backend root is on sys.path
BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

from src.adapters.registries.colombia.secop_harvester_adapter import SecopHarvesterAdapter
from src.adapters.registries.dominican_republic.dgcp_dr_adapter import DgcpDrAdapter
from src.adapters.registries.ecuador.supercias_ecuador_adapter import SuperciasEcuadorAdapter
from src.adapters.verifiers.website_auditor import WebsiteAuditor
from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.application.services.location_taxonomy_service import LocationTaxonomyService


def prewarm_cache(
    country: str = "CO",
    cities: Optional[List[str]] = None,
    sectors: Optional[List[str]] = None,
    limit_per_city: int = 50,
    max_audit_workers: int = 8,
    offset: Optional[int] = None,
    start_page: Optional[int] = None,
    rotate_cursor: bool = True,
) -> Dict[str, Any]:
    """
    Idempotent pre-warming function that harvests and stores verified corporate profiles into Lakehouse.
    Rotates pagination cursors daily (day-of-year) by default so nightly runs progressively expand
    Lakehouse coverage instead of re-crawling page 1 forever.
    """
    c_code = country.strip().upper()
    loc_service = LocationTaxonomyService()
    db_adapter = SqlOrderAdapter()
    web_auditor = WebsiteAuditor(timeout=2.0)

    # Resolve default cities if not provided
    if not cities:
        defaults = {
            "CO": ["Medellín", "Bogotá", "Cali", "Barranquilla", "Bucaramanga"],
            "DO": ["Santo Domingo", "Santiago de los Caballeros"],
            "EC": ["Quito", "Guayaquil", "Cuenca"],
        }
        target_cities = defaults.get(c_code, ["Medellín"])
    else:
        target_cities = cities

    # Compute daily rotating cursor (UTC day-of-year) unless explicitly overridden
    day_slot = datetime.now(timezone.utc).timetuple().tm_yday - 1
    if offset is not None:
        effective_offset = max(0, int(offset))
    elif rotate_cursor:
        effective_offset = (day_slot % 20) * limit_per_city
    else:
        effective_offset = 0

    if start_page is not None:
        effective_start_page = max(1, int(start_page))
    elif rotate_cursor:
        effective_start_page = 1 + (day_slot % 15)
    else:
        effective_start_page = 1

    print("=" * 80)
    print(f"[PRE-WARM] REGISTRY CACHE PRE-WARMING ENGINE: {c_code}")
    print(f"Target Cities: {', '.join(target_cities)}")
    print(f"Quota per City: {limit_per_city}")
    if c_code == "DO":
        print(f"Pagination Cursor: start_page={effective_start_page} (rotate={rotate_cursor}, day_slot={day_slot})")
    elif c_code == "CO":
        print(f"Pagination Cursor: offset={effective_offset} (rotate={rotate_cursor}, day_slot={day_slot})")
    print("=" * 80)

    total_discovered = 0
    total_persisted = 0
    t_start = time.time()

    # Instantiate matching statutory harvester
    if c_code == "DO":
        harvester = DgcpDrAdapter(timeout=15)
    elif c_code == "EC":
        harvester = SuperciasEcuadorAdapter(timeout=15)
    else:
        harvester = SecopHarvesterAdapter(timeout=15)

    for city_idx, city in enumerate(target_cities):
        city_start = time.time()
        print(f"\n[Harvester] Crawling statutory corporate registry for {city} ({c_code})...")

        # 1. Harvest candidates with rotating cursor per registry
        try:
            if c_code == "DO":
                city_page = effective_start_page + city_idx
                candidates = harvester.fetch_candidates(
                    city=city,
                    limit=limit_per_city,
                    sectors=sectors,
                    start_page=city_page,
                )
            elif c_code == "CO":
                candidates = harvester.fetch_candidates(
                    city=city,
                    limit=limit_per_city,
                    sectors=sectors,
                    offset=effective_offset,
                )
            else:
                candidates = harvester.fetch_candidates(
                    city=city,
                    limit=limit_per_city,
                    sectors=sectors,
                )
        except Exception as e_harv:
            print(f"   [Error] Harvester probe failed for {city}: {e_harv}")
            candidates = []

        print(f"   Discovered {len(candidates)} active corporate candidates.")
        total_discovered += len(candidates)

        if not candidates:
            continue

        # 2. Enrich website contacts & business evidence concurrently
        print(f"   Auditing websites and extracting direct contacts (workers={max_audit_workers})...")
        try:
            audit_map = web_auditor.batch_audit_and_extract(candidates, max_workers=max_audit_workers)
            for cand in candidates:
                raw_u = cand.get("website") or cand.get("website_url") or ""
                if not raw_u and cand.get("email") and "@" in cand["email"]:
                    dom = cand["email"].split("@")[1].strip().lower()
                    if not any(pub in dom for pub in ("gmail.com", "hotmail.com", "yahoo.com", "outlook.com")):
                        raw_u = f"https://www.{dom}"
                if raw_u and raw_u in audit_map:
                    is_ok, final_u, _note, ext_contacts = audit_map[raw_u]
                    if is_ok and final_u:
                        cand["website_url"] = final_u
                        cand["website_audit_status"] = "ONLINE_ACTIVE_HTTP200"
                    ev = (ext_contacts or {}).get("business_evidence") or {}
                    if ev.get("business_summary") and not cand.get("business_summary"):
                        cand["business_summary"] = ev["business_summary"]
        except Exception as e_audit:
            print(f"   [Warning] Batch website audit note: {e_audit}")

        # 3. Asymmetric Ingestion into Lakehouse
        try:
            persisted_count = db_adapter.persist_normalized_leads(
                candidates,
                country=c_code,
                fallback_city=city,
            )
            total_persisted += persisted_count
            print(f"   Successfully mirrored {persisted_count} companies into Cloud SQL Lakehouse.")
        except Exception as e_db:
            print(f"   [Error] Lakehouse persistence failed: {e_db}")

        city_elapsed = time.time() - city_start
        print(f"   Completed {city} in {city_elapsed:.2f}s.")

    total_time = time.time() - t_start
    print("\n" + "=" * 80)
    print(f"[SUMMARY] Pre-Warming Completed in {total_time:.2f}s")
    print(f" • Total Discovered: {total_discovered} entities")
    print(f" • Total Mirrored:   {total_persisted} corporate accounts")
    print("=" * 80)

    return {
        "country": c_code,
        "cities": target_cities,
        "total_discovered": total_discovered,
        "total_persisted": total_persisted,
        "elapsed_seconds": round(total_time, 2),
        "cursor_offset": effective_offset if c_code == "CO" else None,
        "cursor_start_page": effective_start_page if c_code == "DO" else None,
    }


def main():
    parser = argparse.ArgumentParser(description="Pre-warm Cloud SQL Lakehouse registry cache.")
    parser.add_argument("--country", default="CO", choices=["CO", "DO", "EC"], help="Country code")
    parser.add_argument("--cities", default=None, help="Comma-separated city list (e.g. 'Medellín,Bogotá')")
    parser.add_argument("--sectors", default=None, help="Comma-separated sector list")
    parser.add_argument("--limit", type=int, default=50, help="Candidate limit per city")
    parser.add_argument("--offset", type=int, default=None, help="Explicit SODA offset override (CO)")
    parser.add_argument("--start-page", type=int, default=None, help="Explicit DGCP start page override (DO)")
    parser.add_argument("--no-rotate", action="store_true", help="Disable daily cursor rotation")
    args = parser.parse_args()

    city_list = [c.strip() for c in args.cities.split(",")] if args.cities else None
    sector_list = [s.strip() for s in args.sectors.split(",")] if args.sectors else None

    prewarm_cache(
        country=args.country,
        cities=city_list,
        sectors=sector_list,
        limit_per_city=args.limit,
        offset=args.offset,
        start_page=args.start_page,
        rotate_cursor=not args.no_rotate,
    )


if __name__ == "__main__":
    main()
