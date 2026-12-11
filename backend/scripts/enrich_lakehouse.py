#!/usr/bin/env python3
"""
Michito Lakehouse Enricher CLI (Phase C — Milestone C1).

Runs the $0.00 external API cost enrichment pipeline against active Layer 1
statutory companies in PostgreSQL (`companies`):
  Stage 1: Internal Cross-Registry Tax-ID Join (`leads` -> `companies`)
  Stage 2: Country-Aware DNS Pre-Check + Strict WebsiteAuditor HTML Contact Extraction
  Stage 4: Non-Destructive 3NF Persistence with 90-day Cooldown & Habeas Data Guard

Examples:
  python scripts/enrich_lakehouse.py --country DO --limit 50
  python scripts/enrich_lakehouse.py --country ALL --limit 250 --workers 16
  python scripts/enrich_lakehouse.py --country DO --limit 25 --dry-run
"""

import argparse
import logging
import os
import sys

backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

try:
    import src.config  # noqa: F401
except ImportError:
    pass

from src.application.services.lakehouse_enricher_service import LakehouseEnricherService

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [LakehouseEnricherCLI] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("MichitoEnricherCLI")


def main() -> None:
    parser = argparse.ArgumentParser(description="Demand-driven Lakehouse Enricher ($0.00 core).")
    parser.add_argument(
        "--country",
        default="ALL",
        help="Target ISO country code (CO, DO, EC, or ALL; default: ALL)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Max companies to process in this run (default: runtime setting enricher_max_companies_per_run)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Parallel DNS/HTTP workers (default: runtime setting enricher_dns_workers)",
    )
    parser.add_argument(
        "--cooldown-days",
        type=int,
        default=None,
        help="Cooldown days before re-probing (default: runtime setting enricher_cooldown_days)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Probe DNS/websites and report results without mutating PostgreSQL",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run even if runtime setting enricher_enabled is false",
    )
    parser.add_argument(
        "--reset-unverified-dns",
        action="store_true",
        help="Reset legacy pre-Gate dns_probe rows and purge artifact channels before running",
    )
    args = parser.parse_args()

    service = LakehouseEnricherService()
    if args.reset_unverified_dns and not args.dry_run:
        reset_res = service.sql_adapter.reset_unverified_dns_enrichment(country=args.country)
        logger.info(
            f"[Reset] Cleared {reset_res.get('reset_companies', 0)} legacy dns_probe rows "
            f"and purged {reset_res.get('purged_channels', 0)} artifact channels."
        )
    res = service.run_batch(
        country=args.country,
        limit=args.limit,
        cooldown_days=args.cooldown_days,
        max_workers=args.workers,
        dry_run=args.dry_run,
        respect_runtime_toggle=not args.force,
    )

    logger.info("=" * 80)
    logger.info(f"LAKEHOUSE ENRICHER SUMMARY ({res.get('country')}) | status={res.get('status')} | dry_run={args.dry_run}")
    logger.info(f"  Processed:               {res.get('processed', 0)} (P0 demand: {res.get('p0_demand_count', 0)})")
    logger.info(f"  Enriched (Cross-Join):   {res.get('enriched_cross_registry', 0)}")
    logger.info(f"  Enriched (DNS Verified): {res.get('enriched_dns_probe', 0)}")
    logger.info(f"  Confirmed No-Website:    {res.get('no_website_confirmed', 0)}")
    logger.info(f"  No-Indexed-Presence:     {res.get('exhausted_90d', 0)}")
    logger.info(f"  Unverified Blocked:      {res.get('rejected_unverified_domains', 0)} (AI Judge calls: {res.get('ai_judge_calls', 0)})")
    logger.info(f"  Errors:                  {res.get('errors', 0)}")
    logger.info(f"  Elapsed:                 {res.get('elapsed_seconds', 0)}s")
    samples = res.get("sample_enriched") or []
    if samples:
        logger.info("  Sample Enriched Companies:")
        for s in samples[:5]:
            logger.info(
                f"    - {s['legal_name']} | {s['website_url']} | "
                f"email={s['email'] or '-'} | phone={s['phone'] or '-'} ({s['outcome']})"
            )
    logger.info("=" * 80)


if __name__ == "__main__":
    main()
