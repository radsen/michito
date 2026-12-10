#!/usr/bin/env python3
"""
Michito Cloud Run Job Entrypoint — Nightly Demand-Driven Lakehouse Enricher (Phase C1).
Scheduled via Google Cloud Scheduler at 3:00 AM America/Bogota (after 2:00 AM pre-warmer).

Enriches active Layer 1 corporations across CO, DO, and EC using $0.00 external API cost:
  Stage 1: Internal Cross-Registry Tax-ID Join
  Stage 2: Country-Aware DNS Pre-Check + WebsiteAuditor HTML Contact Extraction
  Stage 4: Non-Destructive 3NF Persistence with 90-day Cooldown

Execution:
  python -m src.entrypoints.workers.enricher_job_runner
  python -m src.entrypoints.workers.enricher_job_runner --countries DO,CO,EC --limit-per-country 100
"""

import argparse
import logging
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

try:
    import src.config  # noqa: F401
except ImportError:
    pass

from src.application.services.lakehouse_enricher_service import LakehouseEnricherService

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [EnricherJobRunner] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("MichitoEnricherRunner")


def run_nightly_enrichment(
    countries: List[str],
    limit_per_country: Optional[int] = None,
    max_workers: Optional[int] = None,
    cooldown_days: Optional[int] = None,
    dry_run: bool = False,
) -> bool:
    """
    Executes sequential country-scoped enrichment runs.
    Returns True if all requested country batches complete without unhandled fatal exceptions.
    """
    t_start = time.time()
    logger.info("=" * 80)
    logger.info("STARTING NIGHTLY DEMAND-DRIVEN LAKEHOUSE ENRICHER JOB (PHASE C1)")
    logger.info(f"Target Countries:   {', '.join(countries)}")
    logger.info(f"Limit per Country:  {limit_per_country or 'runtime_default'}")
    logger.info(f"Workers:            {max_workers or 'runtime_default'}")
    logger.info(f"Dry Run:            {dry_run}")
    logger.info("=" * 80)

    service = LakehouseEnricherService()
    overall: Dict[str, Any] = {}
    ok = True

    for raw_c in countries:
        c_code = raw_c.strip().upper()
        if not c_code:
            continue
        logger.info(f"\n--> Enriching Lakehouse inventory for {c_code}...")
        try:
            res = service.run_batch(
                country=c_code,
                limit=limit_per_country,
                cooldown_days=cooldown_days,
                max_workers=max_workers,
                dry_run=dry_run,
            )
            overall[c_code] = res
            logger.info(
                f"Completed {c_code} ({res.get('status')}) in {res.get('elapsed_seconds', 0)}s | "
                f"processed={res.get('processed', 0)} (P0={res.get('p0_demand_count', 0)}) | "
                f"cross_join={res.get('enriched_cross_registry', 0)} | "
                f"dns_enriched={res.get('enriched_dns_probe', 0)} | "
                f"no_web_confirmed={res.get('no_website_confirmed', 0)} | "
                f"exhausted_90d={res.get('exhausted_90d', 0)} | "
                f"errors={res.get('errors', 0)}"
            )
            for s in (res.get("sample_enriched") or [])[:5]:
                logger.info(
                    f"   + {s['legal_name']} -> {s['website_url']} "
                    f"(email={s['email'] or '-'}, phone={s['phone'] or '-'}) [{s['outcome']}]"
                )
        except Exception as exc:
            logger.error(f"Fatal error enriching {c_code}: {exc}", exc_info=True)
            ok = False

    elapsed = round(time.time() - t_start, 2)
    logger.info("\n" + "=" * 80)
    logger.info(f"NIGHTLY LAKEHOUSE ENRICHER COMPLETED in {elapsed}s")
    for c, r in overall.items():
        enriched_total = r.get("enriched_cross_registry", 0) + r.get("enriched_dns_probe", 0)
        logger.info(
            f" • {c}: {enriched_total} enriched, {r.get('no_website_confirmed', 0)} no-website confirmed, "
            f"{r.get('exhausted_90d', 0)} exhausted (processed={r.get('processed', 0)})"
        )
    logger.info("=" * 80)
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloud Run Job: Nightly Lakehouse Enricher.")
    parser.add_argument(
        "--countries",
        default=os.getenv("ENRICHER_COUNTRIES", "DO:CO:EC"),
        help="Delimiter-separated country codes (default: DO:CO:EC)",
    )
    parser.add_argument(
        "--limit-per-country",
        type=int,
        default=int(os.getenv("ENRICHER_LIMIT_PER_COUNTRY", "100")),
        help="Max companies per country per nightly run (default: 100)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=int(os.getenv("ENRICHER_MAX_WORKERS", "16")),
        help="Parallel DNS/HTTP worker threads (default: 16)",
    )
    parser.add_argument(
        "--cooldown-days",
        type=int,
        default=None,
        help="Optional cooldown override in days",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without committing mutations",
    )
    args = parser.parse_args()

    country_list = [c.strip().upper() for c in re.split(r"[,;:|\s]+", args.countries) if c.strip()]
    ok = run_nightly_enrichment(
        countries=country_list,
        limit_per_country=args.limit_per_country,
        max_workers=args.workers,
        cooldown_days=args.cooldown_days,
        dry_run=args.dry_run,
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
