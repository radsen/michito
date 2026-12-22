#!/usr/bin/env python3
"""
Michito Cloud Run Job Entrypoint — Automated Layer 1 Open-Registry Refresher.
Scheduled via Google Cloud Scheduler monthly (1st of each month at 1:00 AM America/Bogota,
ahead of the 2:00 AM pre-warmer and 3:00 AM Lakehouse enricher).

Non-destructively refreshes bulk official commercial & tax registries into `companies`:
  - 🇩🇴 DO: DGII Bulk RNC Catalog (`DGII_RNC.zip`)
  - 🇨🇴 CO: Confecámaras RUES Open Data (`datos.gov.co` dataset `c82u-588k`)
  - 🇪🇨 EC: SRI Catastro RUC CSV/ZIP (`EC_SRI_RUC_URL`) or live SERCOP/SuperCias fallback

Strictly preserves existing 3NF `contact_channels`, `enrichment_priority`, `business_summary`,
verified websites, `no_website_confirmed` QA decisions, and `suppressed_opt_out` Habeas Data flags.

Execution:
  python -m src.entrypoints.workers.open_registry_refresher_job_runner
  python -m src.entrypoints.workers.open_registry_refresher_job_runner --countries DO:CO:EC --do-limit 5000 --co-limit-per-city 200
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

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from scripts.ingest_open_registries import (
    DGII_RNC_ZIP_URL,
    ingest_dgii_rnc_zip,
    ingest_rues_colombia,
    ingest_ecuador_open_registries,
)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [OpenRegistryRefresher] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("MichitoOpenRegistryRefresher")


def _notify_slack_failure(failures: Dict[str, str], summary: Dict[str, Any]) -> None:
    if os.getenv("TESTING") == "1":
        return
    try:
        from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
        WebhookAlertAdapter().send_alert(
            title="Scheduled Layer 1 Open-Registry Refresh Partial/Full Failure",
            message=(
                f"Failed countries: {', '.join(failures.keys())}. "
                f"Succeeded: {', '.join(summary.keys()) or 'none'}."
            ),
            level="warning",
            details={"error": "; ".join(f"{k}: {v}" for k, v in failures.items())},
        )
    except Exception as exc:
        logger.debug(f"Slack alert skipped: {exc}")


def run_open_registry_refresh(
    countries: List[str],
    do_limit: int = 350000,
    co_limit_per_city: int = 1000,
    co_cities: Optional[List[str]] = None,
    ec_limit: int = 50000,
    ec_limit_per_city: int = 100,
    ec_sri_source: Optional[str] = None,
    do_source: Optional[str] = None,
    dry_run: bool = False,
    db_adapter: Optional[SqlOrderAdapter] = None,
) -> Dict[str, Any]:
    """
    Runs non-destructive Layer 1 registry refresh sequentially per country with fault isolation.
    Returns structured summary dict including `ok`, `results`, `failures`, and `elapsed_seconds`.
    """
    t_start = time.time()
    logger.info("=" * 80)
    logger.info("STARTING SCHEDULED LAYER 1 OPEN-REGISTRY REFRESH JOB")
    logger.info(f"Target Countries:     {', '.join(countries)}")
    logger.info(f"DO Limit (DGII ZIP):  {do_limit}")
    logger.info(f"CO Limit / City:      {co_limit_per_city}")
    logger.info(f"EC Limit:             {ec_limit} (source={ec_sri_source or os.getenv('EC_SRI_RUC_URL') or 'SERCOP/SuperCias'})")
    logger.info(f"Dry Run:              {dry_run}")
    logger.info("=" * 80)

    if dry_run:
        logger.info("[Dry Run] Skipping network downloads and database upserts.")
        return {
            "ok": True,
            "dry_run": True,
            "countries": countries,
            "results": {},
            "failures": {},
            "elapsed_seconds": round(time.time() - t_start, 2),
        }

    adapter = db_adapter or SqlOrderAdapter()
    results: Dict[str, Dict[str, Any]] = {}
    failures: Dict[str, str] = {}

    for raw_c in countries:
        c_code = raw_c.strip().upper()
        if not c_code:
            continue
        logger.info(f"\n--> Refreshing Layer 1 Open Registry for {c_code}...")
        try:
            if c_code == "DO":
                res = ingest_dgii_rnc_zip(
                    adapter,
                    source_path_or_url=do_source or DGII_RNC_ZIP_URL,
                    limit=do_limit,
                )
            elif c_code == "CO":
                res = ingest_rues_colombia(
                    adapter,
                    cities=co_cities,
                    limit_per_city=co_limit_per_city,
                )
            elif c_code == "EC":
                res = ingest_ecuador_open_registries(
                    adapter,
                    sri_source=ec_sri_source,
                    limit=ec_limit,
                    limit_per_city=ec_limit_per_city,
                )
            else:
                logger.warning(f"Unsupported country code '{c_code}'; skipping.")
                continue

            results[c_code] = res
            logger.info(
                f"Completed {c_code} in {res.get('elapsed_seconds', 0)}s | "
                f"parsed={res.get('parsed', 0)} | upserted={res.get('upserted', 0)}"
            )
        except Exception as exc:
            logger.error(f"Error refreshing Layer 1 registry for {c_code}: {exc}", exc_info=True)
            failures[c_code] = str(exc)

    elapsed = round(time.time() - t_start, 2)
    logger.info("\n" + "=" * 80)
    logger.info(f"OPEN-REGISTRY REFRESH COMPLETED in {elapsed}s")
    for c, r in results.items():
        logger.info(f" • {c}: upserted={r.get('upserted', 0)} (parsed={r.get('parsed', 0)}) [{r.get('source', 'registry')}]")
    for c, err in failures.items():
        logger.error(f" • {c}: FAILED ({err})")
    logger.info("=" * 80)

    if failures:
        _notify_slack_failure(failures, results)

    return {
        "ok": len(failures) == 0,
        "dry_run": False,
        "countries": countries,
        "results": results,
        "failures": failures,
        "elapsed_seconds": elapsed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloud Run Job: Scheduled Layer 1 Open-Registry Refresher.")
    parser.add_argument(
        "--countries",
        default=os.getenv("REFRESHER_COUNTRIES", "DO:CO:EC"),
        help="Delimiter-separated country codes (default: DO:CO:EC)",
    )
    parser.add_argument(
        "--do-limit",
        type=int,
        default=int(os.getenv("REFRESHER_DO_LIMIT", "350000")),
        help="Max active DR corporations from DGII_RNC.zip (default: 350000)",
    )
    parser.add_argument(
        "--co-limit-per-city",
        type=int,
        default=int(os.getenv("REFRESHER_CO_LIMIT_PER_CITY", "1000")),
        help="Max active CO corporations per city from Confecámaras RUES (default: 1000)",
    )
    parser.add_argument(
        "--co-cities",
        default=os.getenv("REFRESHER_CO_CITIES", ""),
        help="Optional delimiter-separated override list of Colombian cities",
    )
    parser.add_argument(
        "--ec-limit",
        type=int,
        default=int(os.getenv("REFRESHER_EC_LIMIT", "50000")),
        help="Max active EC corporations from SRI RUC CSV/ZIP (default: 50000)",
    )
    parser.add_argument(
        "--ec-limit-per-city",
        type=int,
        default=int(os.getenv("REFRESHER_EC_LIMIT_PER_CITY", "100")),
        help="Max active EC corporations per city when using SERCOP/SuperCias fallback (default: 100)",
    )
    parser.add_argument(
        "--ec-sri-source",
        default=os.getenv("EC_SRI_RUC_URL", ""),
        help="Optional URL/gs:// URI/local path for Ecuador SRI Catastro RUC CSV/ZIP",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration without downloading or mutating the database",
    )
    args = parser.parse_args()

    country_list = [c.strip().upper() for c in re.split(r"[,;:|\s]+", args.countries) if c.strip()]
    co_city_list = [c.strip() for c in re.split(r"[,;:|]+", args.co_cities) if c.strip()] or None

    summary = run_open_registry_refresh(
        countries=country_list,
        do_limit=args.do_limit,
        co_limit_per_city=args.co_limit_per_city,
        co_cities=co_city_list,
        ec_limit=args.ec_limit,
        ec_limit_per_city=args.ec_limit_per_city,
        ec_sri_source=args.ec_sri_source or None,
        dry_run=args.dry_run,
    )
    sys.exit(0 if summary["ok"] else 1)


if __name__ == "__main__":
    main()
