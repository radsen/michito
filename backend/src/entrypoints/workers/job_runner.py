#!/usr/bin/env python3
"""
Michito Cloud Run Job Entrypoint — Decoupled Batch Intelligence Worker.
Executes deep registry harvesting, DNS/MX validation, financial underwriting,
commercial file generation (CSV, XLSX, PDF), GCS persistence, and email delivery.

Designed to be executed as an ephemeral Cloud Run Job:
  python -m src.entrypoints.workers.job_runner --order-id <order_id>
Or via environment variable:
  ORDER_ID=<order_id> python -m src.entrypoints.workers.job_runner
"""

import os
import sys
import argparse
import logging
from typing import Optional

# Ensure application paths are available
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

try:
    import src.config  # Auto-loads .env / .env.stg / .env.local
except ImportError:
    pass

from src.adapters.db.sql_order_adapter import SqlOrderAdapter
from src.adapters.delivery.omnichannel_delivery_adapter import OmnichannelDeliveryAdapter
from src.application.use_cases.deliver_order_use_case import DeliverOrderUseCase
from src.entrypoints.workers.order_worker_daemon import OrderWorkerDaemon

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [JobRunner] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("MichitoJobRunner")


def run_batch_job(order_id: str) -> bool:
    """
    Executes the decoupled harvesting and delivery pipeline for a single order.
    Returns True on success, False on failure.
    """
    if not order_id:
        logger.error("Missing required order_id. Terminating job.")
        return False

    logger.info("=" * 80)
    logger.info(f"STARTING DECOUPLED CLOUD RUN JOB FOR ORDER `{order_id}`")
    logger.info("=" * 80)

    sql_adapter = SqlOrderAdapter()
    order = sql_adapter.get_order(order_id)
    if not order:
        logger.error(f"Order `{order_id}` was not found in the database. Terminating.")
        return False

    client_data = order.get("client", {})
    client_name = client_data.get("name", "Unknown Buyer")
    client_email = client_data.get("email", "unknown@example.com")
    payment_status = order.get("payment", {}).get("status")
    order_status = order.get("status")

    logger.info(f"Target Client:   {client_name} ({client_email})")
    logger.info(f"Order Status:    {order_status} | Payment: {payment_status}")
    logger.info(f"Requested Limit: {order.get('request', {}).get('limit', 10)} leads")

    # Idempotency check: skip already-completed, in-flight, or HITL-held orders
    delivery = order.get("delivery", {})
    if (
        order_status in ("paid", "completed", "fulfilled")
        and delivery.get("delivered_at")
        and (delivery.get("csv_path") or delivery.get("xlsx_path"))
    ):
        logger.info(f"Order `{order_id}` is already fully fulfilled and delivered. Exiting successfully.")
        return True

    if order_status in ("processing", "pending_hitl_review"):
        logger.info(f"Order `{order_id}` is already in `{order_status}`. Skipping duplicate job execution.")
        return True

    # 1. Update initial telemetry phase WITHOUT pre-setting status='processing' so
    # OrderWorkerDaemon.process_order() acquires the atomic mark_processing() CAS lock cleanly.
    sql_adapter.update_telemetry(
        order_id,
        {
            "phase": "harvesting",
            "phase_key": "telemetry.harvesting",
            "step_index": 1,
            "progress_percent": 25,
        },
    )

    # 2. Execute heavy harvesting, verification, and file packaging via Worker Daemon
    daemon = OrderWorkerDaemon(order_repository=sql_adapter)
    success = daemon.process_order(order)
    if not success:
        # If another worker already held the lock or daemon explicitly held in pending_hitl_review,
        # never overwrite pending_hitl_review or processing with 'failed'.
        current = sql_adapter.get_order(order_id) or {}
        cur_status = (current.get("status") or "").lower()
        if cur_status in ("pending_hitl_review", "processing"):
            logger.info(f"Order `{order_id}` remains in `{cur_status}`; skipping failed override.")
            return True
        logger.error(f"Execution failed in OrderWorkerDaemon for order `{order_id}`.")
        sql_adapter.update_telemetry(
            order_id,
            {
                "phase": "error",
                "phase_key": "telemetry.error",
                "step_index": 4,
                "progress_percent": 100,
            },
            status="failed",
        )
        return False

    # 3. Reload fresh order and determine post-processing action
    fresh_order = sql_adapter.get_order(order_id) or order
    fresh_payment_status = (fresh_order.get("payment", {}).get("status") or "").upper()
    fresh_order_status = (fresh_order.get("status") or "").lower()
    fresh_deliv = fresh_order.get("delivery") or {}
    verified_yield = int(
        fresh_order.get("verified_yield")
        or fresh_deliv.get("verified_yield")
        or fresh_order.get("total_qualified")
        or fresh_deliv.get("total_qualified")
        or 0
    )
    deliverables_ready = bool(
        fresh_order.get("deliverables_ready")
        or fresh_deliv.get("deliverables_ready")
        or fresh_deliv.get("csv_path")
        or fresh_deliv.get("xlsx_path")
        or fresh_deliv.get("pdf_path")
    )
    is_pending_hitl = fresh_order_status == "pending_hitl_review"
    is_order_paid = (fresh_order_status == "paid") and (fresh_payment_status in ("APPROVED", "PAID"))
    is_courtesy = fresh_order_status == "courtesy_delivered"

    if is_pending_hitl or verified_yield <= 0 or not deliverables_ready:
        logger.info(
            f"[JobRunner] Holding order `{order_id}` in `pending_hitl_review` "
            f"(status={fresh_order_status}, verified_yield={verified_yield}, deliverables_ready={deliverables_ready}). "
            f"Will NOT transition to awaiting_payment or send payment quote."
        )
        if not is_pending_hitl and hasattr(sql_adapter, "mark_pending_hitl_review"):
            sql_adapter.mark_pending_hitl_review(
                order_id=order_id,
                reason="Tu requerimiento está en verificación ampliada por nuestro equipo de analistas antes de emitir cualquier cobro.",
            )
    elif is_order_paid:
        # Paid order: Dispatch email with GCS deliverables attached
        sql_adapter.update_telemetry(
            order_id,
            {
                "phase": "delivering_email",
                "phase_key": "telemetry.delivering_email",
                "step_index": 4,
                "progress_percent": 95,
            },
        )
        try:
            delivery_adapter = OmnichannelDeliveryAdapter()
            deliver_use_case = DeliverOrderUseCase(
                delivery_port=delivery_adapter,
                order_repository=sql_adapter,
            )
            delivered = deliver_use_case.execute(order_id)
            if delivered:
                logger.info(f"Omnichannel delivery successfully dispatched for `{order_id}`.")
            else:
                logger.warning(f"Omnichannel delivery returned False for `{order_id}`, but deliverables exist.")
        except Exception as del_err:
            logger.error(f"Error during email delivery for `{order_id}`: {del_err}")

        # Final completion telemetry
        sql_adapter.update_telemetry(
            order_id,
            {
                "phase": "completed",
                "phase_key": "telemetry.completed",
                "step_index": 5,
                "progress_percent": 100,
            },
            status="paid",
        )
    elif is_courtesy:
        logger.info(f"[JobRunner] Order `{order_id}` delivered as courtesy gift (under 3 verified leads). Status: courtesy_delivered.")
        sql_adapter.update_telemetry(
            order_id,
            {
                "phase": "completed",
                "phase_key": "telemetry.completed",
                "step_index": 5,
                "progress_percent": 100,
            },
            status="courtesy_delivered",
        )
    else:
        # Asynchronous Flow: Batch harvesting, verification, and file generation are complete!
        # Deliverables are pre-compiled in GCS and verified yield is permanently locked.
        logger.info(f"[JobRunner] Upfront qualification complete for `{order_id}`. Deliverables cached in GCS. Status set to ready_for_review / awaiting_payment.")
        sql_adapter.update_telemetry(
            order_id,
            {
                "phase": "ready_for_review",
                "phase_key": "telemetry.ready_for_review",
                "step_index": 3,
                "progress_percent": 90,
            },
            status="awaiting_payment",
        )

        fresh_order = sql_adapter.get_order(order_id)
        if fresh_order and not fresh_order.get("ready_notified_at"):
            try:
                delivery_adapter = OmnichannelDeliveryAdapter()
                delivery_adapter.send_ready_for_review_notification(fresh_order)
                sql_adapter.mark_ready_notified(order_id)
                logger.info(f"[JobRunner] Dispatched ready_for_review notification for `{order_id}`.")
            except Exception as notify_err:
                logger.error(f"[JobRunner] Error dispatching ready_for_review notification for `{order_id}`: {notify_err}")

    logger.info("=" * 80)
    logger.info(f"CLOUD RUN JOB COMPLETED SUCCESSFULLY FOR ORDER `{order_id}`")
    logger.info("=" * 80)
    return True


def main():
    parser = argparse.ArgumentParser(description="Michito Decoupled Cloud Run Batch Harvesting Job")
    parser.add_argument(
        "--order-id",
        type=str,
        default=os.environ.get("ORDER_ID"),
        help="Prospecting Order Reference ID (e.g., ord_20261118_f05b2a)",
    )
    args = parser.parse_args()

    order_id = args.order_id
    if not order_id:
        logger.error("No --order-id specified and ORDER_ID environment variable is unset.")
        sys.exit(1)

    ok = run_batch_job(order_id=order_id.strip())
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
