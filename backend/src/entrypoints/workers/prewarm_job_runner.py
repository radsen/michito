#!/usr/bin/env python3
"""
Michito Cloud Run Job Entrypoint — Autonomous Registry Cache Pre-Warmer.
Scheduled via Google Cloud Scheduler during off-peak non-business hours (e.g. 2:00 AM COT/AST).
Harvests authentic statutory companies across Colombia 🇨🇴, Dominican Republic 🇩🇴, and Ecuador 🇪🇨,
enriches digital contact footprints via WebsiteAuditor, and idempotently updates the Cloud SQL Lakehouse mirror.

Execution:
  python -m src.entrypoints.workers.prewarm_job_runner
  python -m src.entrypoints.workers.prewarm_job_runner --countries CO,DO,EC --limit-per-city 50
"""

import os
import sys
import argparse
import logging
import time
from typing import List, Dict, Any, Optional

# Ensure backend root is on sys.path
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

try:
    import src.config  # Auto-load environment settings
except ImportError:
    pass

from scripts.prewarm_registry_cache import prewarm_cache

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [PrewarmJobRunner] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("MichitoPrewarmRunner")

DEFAULT_CITY_HUBS: Dict[str, List[str]] = {
    "CO": ["Medellín", "Bogotá", "Cali", "Barranquilla", "Bucaramanga"],
    "DO": ["Santo Domingo", "Santiago de los Caballeros"],
    "EC": ["Quito", "Guayaquil", "Cuenca"],
}


def run_nightly_prewarm(
    countries: List[str],
    limit_per_city: int = 50,
    max_audit_workers: int = 8,
    offset: Optional[int] = None,
    start_page: Optional[int] = None,
    rotate_cursor: bool = True,
) -> bool:
    """
    Executes sequential, rate-limited pre-warming across designated countries.
    Returns True if all requested country syncs complete without unhandled exception.
    """
    t_global_start = time.time()
    logger.info("=" * 80)
    logger.info("STARTING NIGHTLY OFF-PEAK REGISTRY CACHE PRE-WARMING JOB")
    logger.info(f"Target Countries: {', '.join(countries)}")
    logger.info(f"Quota per City:   {limit_per_city}")
    logger.info(f"Cursor Rotation:  {rotate_cursor} (offset={offset}, start_page={start_page})")
    logger.info("=" * 80)

    overall_results: Dict[str, Any] = {}
    success = True

    for c_code in countries:
        c_code_clean = c_code.strip().upper()
        if c_code_clean not in DEFAULT_CITY_HUBS:
            logger.warning(f"Skipping unsupported country code: `{c_code_clean}`")
            continue

        target_cities = DEFAULT_CITY_HUBS[c_code_clean]
        logger.info(f"\n--> Initiating sync for {c_code_clean} (Cities: {', '.join(target_cities)})...")

        try:
            res = prewarm_cache(
                country=c_code_clean,
                cities=target_cities,
                limit_per_city=limit_per_city,
                max_audit_workers=max_audit_workers,
                offset=offset,
                start_page=start_page,
                rotate_cursor=rotate_cursor,
            )
            overall_results[c_code_clean] = res
            logger.info(
                f"Completed {c_code_clean}: {res.get('total_persisted', 0)} companies mirrored "
                f"in {res.get('elapsed_seconds', 0)}s "
                f"(offset={res.get('cursor_offset')}, start_page={res.get('cursor_start_page')})."
            )
        except Exception as e:
            logger.error(f"Fatal error pre-warming {c_code_clean}: {e}", exc_info=True)
            success = False

    t_global_elapsed = round(time.time() - t_global_start, 2)
    logger.info("\n" + "=" * 80)
    logger.info(f"NIGHTLY PRE-WARMING RUN COMPLETED in {t_global_elapsed}s")
    for c, res in overall_results.items():
        logger.info(f" • {c}: {res.get('total_persisted', 0)} accounts persisted from {res.get('total_discovered', 0)} candidates")
    logger.info("=" * 80)

    return success


def main():
    parser = argparse.ArgumentParser(description="Autonomous Cloud Run Job Registry Pre-Warmer.")
    parser.add_argument(
        "--countries",
        default=os.getenv("PREWARM_COUNTRIES", "CO,DO"),
        help="Comma-separated country list (default: CO,DO)",
    )
    parser.add_argument(
        "--limit-per-city",
        type=int,
        default=int(os.getenv("PREWARM_LIMIT_PER_CITY", "50")),
        help="Candidate quota per commercial hub (default: 50)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("PREWARM_MAX_WORKERS", "8")),
        help="Parallel website audit concurrency (default: 8)",
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=None,
        help="Optional explicit SODA offset override for CO",
    )
    parser.add_argument(
        "--start-page",
        type=int,
        default=None,
        help="Optional explicit DGCP start page override for DO",
    )
    parser.add_argument(
        "--no-rotate",
        action="store_true",
        help="Disable daily rotating cursor",
    )
    args = parser.parse_args()

    import re
    country_list = [c.strip().upper() for c in re.split(r"[,;:|\s]+", args.countries) if c.strip()]
    ok = run_nightly_prewarm(
        countries=country_list,
        limit_per_city=args.limit_per_city,
        max_audit_workers=args.workers,
        offset=args.offset,
        start_page=args.start_page,
        rotate_cursor=not args.no_rotate,
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
