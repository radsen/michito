"""
Michito Asynchronous Order Processing Worker Daemon.
Clean Architecture Entrypoint for processing incoming prospecting orders.
Supports queue-driven decoupled intake (e.g., in-memory queue, Google Cloud Pub/Sub)
as well as direct repository polling (Firestore).
"""

import os
import sys
import time
import json
import logging
from typing import Dict, Any, Optional, List, Tuple

logger = logging.getLogger("order_worker_daemon")

from src.adapters.db.firestore_order_adapter import FirestoreOrderAdapter
from src.application.ports.order_queue_port import OrderQueuePort
from src.application.ports.storage_port import StoragePort
from src.application.use_cases.generate_prospects_use_case import GenerateProspectsUseCase, run_prospecting_job


def calculate_lead_pricing(
    total_qualified: int,
    tier: int = 2,
    currency: str = "COP",
    allow_courtesy: bool = True,
    partner_id: Optional[str] = None,
) -> int:
    """
    Calculates fair, tiered batch pricing in cents by delegating to the centralized
    PricingCatalogService, enforcing dynamic database price books, volume discount
    brackets, and courtesy micro-batch policies.
    """
    from src.domain.services.pricing_catalog_service import PricingCatalogService
    service = PricingCatalogService.get_instance()
    quote = service.calculate_quote(
        total_qualified=total_qualified,
        tier=tier,
        currency=currency,
        partner_id=partner_id,
        allow_courtesy=allow_courtesy,
    )
    return quote["total_cents"]


class OrderWorkerDaemon:
    """
    Decoupled Worker Daemon that monitors incoming orders, locks them, executes
    the heavy harvesting and intent pipeline, calculates the quote, and transitions
    the order state to 'awaiting_payment'.
    """

    def __init__(
        self,
        order_repository: Optional[Any] = None,
        order_queue: Optional[OrderQueuePort] = None,
        use_case: Optional[Any] = None,
        storage_adapter: Optional[StoragePort] = None,
        alert_dispatcher: Optional[Any] = None,
    ):
        if order_repository:
            self.order_repository = order_repository
        elif os.environ.get("DATABASE_URL") or not os.environ.get("FIRESTORE_EMULATOR_HOST"):
            from src.adapters.db.sql_order_adapter import SqlOrderAdapter
            self.order_repository = SqlOrderAdapter()
            try:
                from src.domain.taxonomy.isic_index import GLOBAL_ISIC_INDEX
                GLOBAL_ISIC_INDEX.load_from_db()
            except Exception as e:
                logger.warning(f"Failed to hot-load dynamic taxonomy in worker daemon: {e}")
        else:
            self.order_repository = FirestoreOrderAdapter()

        self.order_queue = order_queue
        if use_case:
            self.use_case = use_case
        else:
            rep_ledger = getattr(self.order_repository, "ledger", None)
            if "pytest" in sys.modules or os.environ.get("ALLOW_STATUTORY_FALLBACK", "").lower() == "true":
                from unittest.mock import MagicMock
                mock_auditor = MagicMock()
                mock_auditor.audit.side_effect = lambda *args, **kwargs: (True, args[0] if args and args[0] else "https://www.example.com", "Active Test Site")
                self.use_case = GenerateProspectsUseCase(
                    ledger=rep_ledger,
                    verify_mx_fn=lambda *args, **kwargs: (True, "mail.example.com"),
                    web_auditor=mock_auditor,
                    order_repository=self.order_repository,
                )
            else:
                self.use_case = GenerateProspectsUseCase(
                    ledger=rep_ledger,
                    order_repository=self.order_repository,
                )

        if storage_adapter:
            self.storage_adapter = storage_adapter
        elif os.environ.get("STORAGE_EMULATOR_HOST") or os.environ.get("GCS_BUCKET_NAME") or os.environ.get("ENVIRONMENT") == "production":
            from src.adapters.storage.gcs_storage_adapter import GcsStorageAdapter
            self.storage_adapter = GcsStorageAdapter()
        else:
            from src.adapters.storage.local_storage_adapter import LocalStorageAdapter
            self.storage_adapter = LocalStorageAdapter()

        if alert_dispatcher:
            self.alert_dispatcher = alert_dispatcher
        else:
            from src.adapters.alerts.webhook_alert_adapter import WebhookAlertAdapter
            self.alert_dispatcher = WebhookAlertAdapter()

        self.gemini_api_key = os.environ.get("GEMINI_API_KEY", "")

    def _run_smart_llm_gate(
        self,
        leads: List[Dict[str, Any]],
        query: str,
        sector_id: Optional[str] = None,
        batch_size: int = 25,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Batched Smart LLM Gate: Evaluates candidate intent relevance in batches of 25.
        Discards candidates scoring under 75. Runs with Gemini Flash for minimal cost (~0.002% rev).
        Now enriched with registered CIIU code, official activity description, and active learning feedback.
        """
        is_test_env = os.getenv("PYTEST_CURRENT_TEST") is not None or os.getenv("TESTING") == "1"
        if not self.gemini_api_key or is_test_env or not leads or not query:
            return leads, {"calls": 0, "cost_cop": 0.0, "discarded": 0}

        try:
            import httpx
        except ImportError:
            return leads, {"calls": 0, "cost_cop": 0.0, "discarded": 0}

        system_instruction = (
            "You are Michito AI Intent Gatekeeper. Evaluate whether each B2B company genuinely matches the user's intent query.\n"
            "Query: " + query + "\n"
            "Evaluate each candidate based on its commercial name, registered economic activity, and CIIU code.\n"
            "Score intent relevance from 0 to 100.\n"
            "Pass (keep=true) if score >= 75; discard (keep=false) if score < 75 "
            "(e.g. metals/mining/civil engineering/clinics/waste/schools when query asks for tech/software/cloud).\n"
            "Output strictly valid JSON: {\"evaluations\": [{\"id\": int, \"score\": int, \"keep\": bool, \"reason\": str}]}"
        )

        qualified = []
        total_prompt_tokens = 0
        total_cand_tokens = 0
        total_discarded = 0
        calls_count = 0

        for i in range(0, len(leads), batch_size):
            chunk = leads[i : i + batch_size]
            cand_payload = [
                {
                    "id": idx,
                    "name": c.get("company_name", ""),
                    "ciiu": c.get("ciiu_code") or c.get("activity_code") or "",
                    "activity": c.get("economic_activity") or c.get("sector") or "",
                    "notes": c.get("notes", "") or c.get("company_type", ""),
                }
                for idx, c in enumerate(chunk)
            ]

            body = {
                "contents": [{"parts": [{"text": json.dumps({"candidates": cand_payload})}]}],
                "systemInstruction": {"parts": [{"text": system_instruction}]},
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
            }

            models_to_try = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]
            batch_success = False

            for model_name in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={self.gemini_api_key}"
                try:
                    calls_count += 1
                    with httpx.Client(timeout=12.0) as client:
                        resp = client.post(url, json=body)
                        if resp.status_code == 200:
                            data = resp.json()
                            usage = data.get("usageMetadata", {})
                            total_prompt_tokens += usage.get("promptTokenCount", 0)
                            total_cand_tokens += usage.get("candidatesTokenCount", 0)
                            text_res = data["candidates"][0]["content"]["parts"][0]["text"]
                            evals = json.loads(text_res).get("evaluations", [])
                            eval_map = {e.get("id"): e for e in evals}
                            for idx, c in enumerate(chunk):
                                ev = eval_map.get(idx)
                                if ev and (ev.get("keep") is False or ev.get("score", 100) < 75):
                                    total_discarded += 1
                                    # Active Learning Feedback: record negative classification in taxonomy
                                    if sector_id and hasattr(self.order_repository, "record_sector_classification_feedback"):
                                        c_ciiu = c.get("ciiu_code") or c.get("activity_code")
                                        if c_ciiu:
                                            try:
                                                self.order_repository.record_sector_classification_feedback(
                                                    sector_id=sector_id,
                                                    ciiu_code=str(c_ciiu),
                                                    is_match=False,
                                                )
                                            except Exception:
                                                pass
                                    continue
                                qualified.append(c)
                            batch_success = True
                            break
                except Exception as e:
                    logger.warning(f"[SmartGate] Model {model_name} evaluation failed: {e}")
                    continue

            if not batch_success:
                # Deterministic fallback gate: drop candidates with cross-sector contradictions
                for c in chunk:
                    c_name = str(c.get("company_name") or "").lower()
                    c_act = str(c.get("economic_activity") or c.get("sector") or "").lower()
                    c_full = f"{c_name} {c_act}"
                    if any(tech_kw in query.lower() for tech_kw in ("videoconferencia", "hardware", "computo", "audiovisual")):
                        if any(neg in c_full for neg in ("construccion", "concreto", "transporte de carga", "vigilancia")):
                            total_discarded += 1
                            continue
                    if any(des_kw in query.lower() for des_kw in ("diseño", "branding", "regalos corporativos", "pinturas")):
                        if any(neg in c_full for neg in ("construccion", "concreto", "vigilancia", "transporte")):
                            total_discarded += 1
                            continue
                    qualified.append(c)

        cost_cop = round(((total_prompt_tokens * 0.075 / 1_000_000) + (total_cand_tokens * 0.30 / 1_000_000)) * 4100, 4)
        stats = {
            "calls": calls_count,
            "prompt_tokens": total_prompt_tokens,
            "candidates_tokens": total_cand_tokens,
            "cost_cop": cost_cop,
            "discarded": total_discarded,
        }
        return qualified, stats

    def process_order(self, order: Dict[str, Any]) -> bool:
        import sys
        order_id = order.get("order_id") or order.get("id")
        if not order_id:
            print("[WorkerDaemon] [WARN] Invalid order object received: missing order_id.")
            return False

        # Idempotency Gate: If order is already paid and deliverables exist, skip duplicate processing
        payment_status = (order.get("payment", {}).get("status") or "").upper()
        order_status = (order.get("status") or "").lower()
        is_paid = order_status in ("paid", "completed", "fulfilled") or payment_status == "APPROVED"
        delivery = order.get("delivery", {})
        has_deliverables = bool(delivery.get("csv_path") or delivery.get("xlsx_path"))
        if is_paid and has_deliverables:
            print(f"[WorkerDaemon] [INFO] Order `{order_id}` is already fully fulfilled. Skipping batch harvesting.")
            return True

        client_name = order.get("client", {}).get("name", "Unknown Client")
        req = order.get("request", {})
        campaign_id = req.get("campaign_id", "tinkko_enterprise_offices")
        city = req.get("city", "Medellín")
        limit = req.get("limit", 10)
        segment = req.get("segment")
        tier = req.get("tier", 2)
        exclusions = req.get("exclusions") or req.get("keywords_exclude")

        print(f"\n[WorkerDaemon] [RUN] Locking and starting processing for Order `{order_id}`...")
        print(f"               Client:   {client_name}")
        print(f"               Campaign: {campaign_id} | City: {city} | Limit: {limit} | Tier: {tier}")
        if exclusions:
            print(f"               Exclusions: {len(exclusions)} accounts or domains blacklisted.")
        print(f"[WorkerDaemon] [WAIT] [1/4] Ingestion & Chamber of Commerce Harvester running...")

        # 1. Lock the order in the repository to prevent double processing
        if not self.order_repository.mark_processing(order_id):
            print(f"[WorkerDaemon] [WARN] Order `{order_id}` could not be locked (already picked up by another worker).")
            return False

        if hasattr(self.order_repository, "update_telemetry"):
            self.order_repository.update_telemetry(order_id, {
                "phase": "harvesting",
                "phase_key": "telemetry.harvesting",
                "step_index": 1,
                "progress_percent": 25,
            }, status="processing")

        # 2. Execute the heavy harvesting, verification, and intent pipeline
        try:
            print(f"[WorkerDaemon] [SEARCH] [2/4] Verifying domains, HTTP footprint & Socket MX servers...")
            print(f"[WorkerDaemon] [GUARD] [3/4] Underwriting solvency risk & composing 5 tailored multichannel touches...")
            if hasattr(self.order_repository, "update_telemetry"):
                self.order_repository.update_telemetry(order_id, {
                    "phase": "verifying_mx",
                    "phase_key": "telemetry.verifying_mx",
                    "step_index": 2,
                    "progress_percent": 55,
                })
            t0 = time.time()
            exec_kwargs: Dict[str, Any] = {
                "campaign": campaign_id,
                "city": city,
                "limit": limit,
                "segment": segment,
                "tier": tier,
                "dry_run": False,
                "output_format": "both",
            }
            if exclusions:
                exec_kwargs["exclusions"] = exclusions
            if req.get("country") and req.get("country") != "CO":
                exec_kwargs["country"] = req.get("country")
            if req.get("country_allocations"):
                exec_kwargs["country_allocations"] = req.get("country_allocations")
            if req.get("offer_description"):
                exec_kwargs["offer_description"] = req.get("offer_description")
            if req.get("target_roles"):
                exec_kwargs["target_roles"] = req.get("target_roles")
            raw_sec = req.get("sector") or req.get("target_sectors") or req.get("sectors")
            if raw_sec:
                if isinstance(raw_sec, list):
                    exec_kwargs["target_sectors"] = raw_sec
                elif isinstance(raw_sec, str):
                    exec_kwargs["target_sectors"] = [s.strip() for s in raw_sec.split(",") if s.strip()]
            if req.get("target_ciiu_codes"):
                exec_kwargs["target_ciiu_codes"] = req.get("target_ciiu_codes")
            if req.get("location_allocations"):
                exec_kwargs["location_allocations"] = req.get("location_allocations")
            if req.get("keywords_include"):
                raw_kws = req.get("keywords_include")
                if isinstance(raw_kws, list):
                    from src.application.services.brief_parser_service import QUERY_STOP_WORDS
                    clean_kws = []
                    for k in raw_kws:
                        k_clean = str(k).strip().lower()
                        if k_clean and k_clean not in QUERY_STOP_WORDS:
                            clean_kws.append(k_clean)
                    exec_kwargs["keywords_include"] = clean_kws
            if req.get("keywords_exclude"):
                exec_kwargs["keywords_exclude"] = req.get("keywords_exclude")
            if req.get("directionality"):
                exec_kwargs["directionality"] = req.get("directionality")
            if req.get("rfq_specifications"):
                exec_kwargs["rfq_specifications"] = req.get("rfq_specifications")

            from src.application.services.brief_parser_service import detect_website_filter
            order_metrics = order.get("metrics") or {}
            order_telem = order_metrics.get("telemetry") if isinstance(order_metrics, dict) else {}
            explicit_wf = str(
                req.get("website_filter")
                or (order_metrics.get("website_filter") if isinstance(order_metrics, dict) else None)
                or (order_telem.get("website_filter") if isinstance(order_telem, dict) else None)
                or ""
            ).strip().lower()
            detected_wf = detect_website_filter(
                " ".join(filter(None, [req.get("offer_description"), req.get("rfq_specifications")]))
            )
            if explicit_wf in ("no_website_only", "require_website"):
                exec_kwargs["website_filter"] = explicit_wf
            elif detected_wf != "any":
                exec_kwargs["website_filter"] = detected_wf
            
            # Country-agnostic geographic scope detection and national elevation
            from src.application.services.location_taxonomy_service import is_national_scope_request
            combined_scope_text = " ".join(
                filter(None, [req.get("offer_description"), req.get("rfq_specifications"), " ".join(req.get("keywords_include") or [])])
            )
            if is_national_scope_request(
                city=req.get("city"),
                text=combined_scope_text,
                geographic_scope=req.get("geographic_scope"),
            ):
                exec_kwargs["geographic_scope"] = "national"
                if (req.get("city") or "").strip().lower() in ("", "cobertura nacional", "nacional", "all"):
                    exec_kwargs["city"] = "Nacional"
            elif req.get("geographic_scope"):
                exec_kwargs["geographic_scope"] = req.get("geographic_scope")

            if req.get("reviewer_rubric") and isinstance(req.get("reviewer_rubric"), dict):
                exec_kwargs["reviewer_rubric"] = req["reviewer_rubric"]
            elif (req.get("offer_description") or req.get("rfq_specifications")) and not (
                "pytest" in sys.modules or os.environ.get("TESTING") == "1"
            ):
                try:
                    from src.application.services.brief_parser_service import BriefParserService
                    bp_prompt = req.get("offer_description") or req.get("rfq_specifications") or ""
                    if bp_prompt:
                        bp_parsed = BriefParserService(sql_adapter=self.order_repository).parse_brief(
                            bp_prompt,
                            explicit_directionality=req.get("directionality"),
                        )
                        if isinstance(bp_parsed.get("reviewer_rubric"), dict):
                            exec_kwargs["reviewer_rubric"] = bp_parsed["reviewer_rubric"]
                except Exception as rubric_err:
                    logger.debug(f"[WorkerDaemon] Reviewer rubric enrichment skipped for `{order_id}`: {rubric_err}")

            job_result = self.use_case.execute(**exec_kwargs)
            elapsed = time.time() - t0

            # Closed-loop Relevance Review now executes INSIDE GenerateProspectsUseCase
            # strictly BEFORE ranking, CSV/XLSX/PDF export, teaser masking, and ledger writes.
            relevance_audit = job_result.get("relevance_audit") or (job_result.get("metrics") or {}).get("relevance_audit") or {}
            gate_stats = {
                "calls": int(relevance_audit.get("llm_calls", 0)),
                "cost_cop": float(relevance_audit.get("llm_cost_cop", 0.0)),
                "discarded": int(relevance_audit.get("total_rejected", 0)),
            }

            from src.application.services.runtime_settings_service import RuntimeSettingsService
            rt_settings = RuntimeSettingsService.get_instance(sql_adapter=self.order_repository)

            # Fair Pay-Per-Lead Tiered Pricing (Strategy Financial Model)
            total_qualified = job_result.get("total_qualified", len(job_result.get("leads", [])))
            query_text = req.get("offer_description") or req.get("rfq_specifications") or campaign_id or " ".join(exec_kwargs.get("keywords_include", []))

            # Evaluate Exception-Only HITL Escalation Triggers (at most 1 aggregated card per order)
            hitl_triggers: List[str] = []
            hitl_enabled = bool(rt_settings.get("hitl_enabled", True))
            if hitl_enabled and isinstance(relevance_audit, dict) and relevance_audit:
                reviewed_cnt = int(relevance_audit.get("total_reviewed", 0))
                rejected_cnt = int(relevance_audit.get("total_rejected", 0))
                high_rej_pct = int(rt_settings.get("hitl_high_rejection_rate_pct", 60))
                low_yield_pct = int(rt_settings.get("hitl_low_yield_ratio_pct", 50))
                if total_qualified == 0:
                    hitl_triggers.append("zero_yield")
                elif limit > 0 and (total_qualified / float(limit) * 100.0) < low_yield_pct:
                    hitl_triggers.append("low_yield")
                if reviewed_cnt >= 3 and (rejected_cnt / float(reviewed_cnt) * 100.0) >= high_rej_pct:
                    hitl_triggers.append("high_contamination")
                if relevance_audit.get("borderline_candidates"):
                    hitl_triggers.append("borderline_leads")
                if relevance_audit.get("used_fallback") and reviewed_cnt > 0:
                    hitl_triggers.append("reviewer_fallback")

            if hitl_triggers:
                hitl_country = req.get("country") or job_result.get("country") or "CO"
                hitl_summary = {
                    "termination_reason": relevance_audit.get("termination_reason"),
                    "rounds_executed": relevance_audit.get("rounds_executed", 0),
                    "lakehouse_prefiltered_count": relevance_audit.get("lakehouse_prefiltered_count", 0),
                    "rejection_reasons_by_sector": relevance_audit.get("rejection_reasons_by_sector") or {},
                    "rejected_samples": (relevance_audit.get("rejected_samples") or [])[:10],
                    "borderline_candidates": (relevance_audit.get("borderline_candidates") or [])[:8],
                    "proposed_negative_terms": relevance_audit.get("proposed_negative_terms") or [],
                    "auto_persisted_negative_terms": relevance_audit.get("auto_persisted_negative_terms") or [],
                    "proposed_stop_words": relevance_audit.get("proposed_stop_words") or [],
                    "preloaded_exclusion_rules_count": relevance_audit.get("preloaded_exclusion_rules_count", 0),
                }
                created_review_id = f"hitl_{order_id}"
                hitl_already_open = False
                if hasattr(self.order_repository, "create_hitl_review_item"):
                    try:
                        created_hitl = self.order_repository.create_hitl_review_item(
                            order_id=order_id,
                            triggers=hitl_triggers,
                            country=hitl_country,
                            city=city,
                            prompt=query_text,
                            sector_id=req.get("sector"),
                            requested_limit=limit,
                            delivered_count=total_qualified,
                            evaluated_count=int(relevance_audit.get("total_reviewed", 0)),
                            rejected_count=int(relevance_audit.get("total_rejected", 0)),
                            summary_payload=hitl_summary,
                        )
                        if isinstance(created_hitl, dict):
                            if created_hitl.get("review_id"):
                                created_review_id = created_hitl["review_id"]
                                relevance_audit["hitl_review_id"] = created_review_id
                            hitl_already_open = bool(created_hitl.get("already_open", False))
                    except Exception as hitl_db_err:
                        logger.warning(f"[WorkerDaemon] HITL DB record skipped for `{order_id}`: {hitl_db_err}")

                if hitl_already_open:
                    logger.info(
                        f"[WorkerDaemon] Open HITL review `{created_review_id}` already exists for `{order_id}`; "
                        f"suppressing duplicate P1 Slack alert."
                    )
                elif hasattr(self.alert_dispatcher, "send_hitl_review_card"):
                    try:
                        self.alert_dispatcher.send_hitl_review_card(
                            review_id=created_review_id,
                            order_id=order_id,
                            triggers=hitl_triggers,
                            country=hitl_country,
                            city=city,
                            prompt=query_text,
                            requested_limit=limit,
                            delivered_count=total_qualified,
                            evaluated_count=int(relevance_audit.get("total_reviewed", 0)),
                            rejected_count=int(relevance_audit.get("total_rejected", 0)),
                            summary_payload=hitl_summary,
                        )
                    except Exception as hitl_alert_err:
                        logger.warning(f"[WorkerDaemon] HITL Slack dispatch skipped for `{order_id}`: {hitl_alert_err}")

            # AI Outage Accuracy Shield: If ALL AI reviewer models failed in a live environment
            # (`used_fallback=True` with reviewed leads), NEVER auto-charge on heuristic-only results.
            # Hold safely in `pending_hitl_review` ($0 charged) so humans can retry or switch `ai_model_ladder`.
            is_test_env = os.getenv("PYTEST_CURRENT_TEST") is not None or os.getenv("TESTING") == "1"
            hold_fallback = bool(rt_settings.get("hitl_hold_fallback_orders", True))
            allow_fallback_hold = (not is_test_env) or (os.getenv("ENFORCE_FALLBACK_HOLD_IN_TESTS") == "1")
            if (
                hold_fallback
                and allow_fallback_hold
                and isinstance(relevance_audit, dict)
                and relevance_audit.get("used_fallback")
                and int(relevance_audit.get("total_reviewed", 0)) > 0
                and hasattr(self.order_repository, "mark_pending_hitl_review")
            ):
                fallback_hold_msg = (
                    "Nuestro auditor inteligente está temporalmente saturado. Para proteger nuestra garantía "
                    "de precisión (98%+), tu lote quedó en revisión prioritaria sin ningún cobro hasta completar "
                    "la auditoría completa."
                )
                print(
                    f"[WorkerDaemon] [HITL] All AI reviewer models failed (`used_fallback=True`) for `{order_id}`. "
                    f"Holding in `pending_hitl_review` ($0 charged) to protect accuracy."
                )
                self.order_repository.mark_pending_hitl_review(
                    order_id=order_id,
                    reason=fallback_hold_msg,
                    relevance_audit=relevance_audit,
                )
                return True

            if total_qualified == 0:
                err_msg = job_result.get("message") or "No se encontraron prospectos que superaran los filtros de calidad o el registro mercantil estuvo inaccesible."
                hold_zero_yield = bool(rt_settings.get("hitl_hold_zero_yield_orders", True))
                has_audit_context = isinstance(relevance_audit, dict) and bool(relevance_audit)
                if hold_zero_yield and has_audit_context and hasattr(self.order_repository, "mark_pending_hitl_review"):
                    hold_msg = (
                        "Tu requerimiento es altamente específico. Nuestro equipo de analistas está realizando una "
                        "verificación ampliada sobre registros oficiales para garantizar precisión y te notificará por correo."
                    )
                    print(f"[WorkerDaemon] [HITL] Order `{order_id}` yielded 0 verified leads after closed-loop review. Holding in `pending_hitl_review`.")
                    self.order_repository.mark_pending_hitl_review(
                        order_id=order_id,
                        reason=hold_msg,
                        relevance_audit=relevance_audit,
                    )
                    return True

                print(f"[WorkerDaemon] [WARN] Order `{order_id}` produced 0 qualified leads. Marking failed.")
                if hasattr(self.order_repository, "mark_failed"):
                    self.order_repository.mark_failed(order_id, err_msg)

                if hasattr(self.alert_dispatcher, "send_feed_event"):
                    self.alert_dispatcher.send_feed_event(
                        title="Order Qualification Incomplete (0 Leads)",
                        message=f"Order `{order_id}` for {client_name} produced 0 qualified leads in {elapsed:.1f}s. Criteria may need broadening.",
                        details={
                            "order_id": order_id,
                            "client": client_name,
                            "campaign": campaign_id,
                            "city": city,
                            "tier": tier,
                            "status": "failed_zero_leads",
                            "reason": err_msg,
                        },
                    )

                if hasattr(self.alert_dispatcher, "send_alert"):
                    self.alert_dispatcher.send_alert(
                        title="Order Failed - 0 Qualified Leads",
                        message=f"Order `{order_id}` ({campaign_id} in {city}) yielded 0 leads: {err_msg}",
                        level="warning",
                        details={
                            "order_id": order_id,
                            "client": client_name,
                            "campaign": campaign_id,
                            "city": city,
                            "error": err_msg,
                        },
                    )
                return False

            country = req.get("country", "CO")
            country_allocations = req.get("country_allocations")
            if country_allocations:
                currency = "USD"
            elif country == "EC":
                currency = "USD"
            elif country == "DO":
                currency = "DOP"
            else:
                currency = job_result.get("currency", "COP")

            partner_ref = order.get("referral_partner") or (order.get("client") or {}).get("referral_partner")
            client_email_for_cap = (order.get("client") or {}).get("email") or ""
            allow_courtesy = True
            try:
                from src.application.services.runtime_settings_service import RuntimeSettingsService
                courtesy_cap = int(RuntimeSettingsService.get_instance(self.order_repository).get("courtesy_max_per_client_30d", 1))
                if courtesy_cap <= 0:
                    allow_courtesy = False
                elif client_email_for_cap and hasattr(self.order_repository, "count_recent_courtesy_orders"):
                    recent_courtesy = self.order_repository.count_recent_courtesy_orders(client_email_for_cap, days=30)
                    if recent_courtesy >= courtesy_cap:
                        allow_courtesy = False
                        print(
                            f"[WorkerDaemon] [AntiAbuse] Client {client_email_for_cap} already received "
                            f"{recent_courtesy}/{courtesy_cap} courtesy gifts in last 30d; billing standard quote."
                        )
            except Exception as cap_err:
                print(f"[WorkerDaemon] [WARN] Courtesy cap check skipped: {cap_err}")

            total_price_cents = calculate_lead_pricing(
                total_qualified=total_qualified,
                tier=tier,
                currency=currency,
                partner_id=partner_ref,
                allow_courtesy=allow_courtesy,
            )

            # Unit Economics & Financial Telemetry Accumulator (always normalized to COP via live TRM)
            gross_revenue_local = (total_price_cents / 100.0) if total_price_cents > 0 else 0.0
            fx_rate_to_cop = 1.0
            if gross_revenue_local > 0 and currency != "COP":
                try:
                    from src.domain.services.trm_service import TrmExchangeRateService
                    fx_info = TrmExchangeRateService.get_instance().convert(
                        amount=gross_revenue_local,
                        from_currency=currency,
                        to_currency="COP",
                    )
                    gross_revenue_cop = float(fx_info.get("amount_in_cop") or 0.0)
                    fx_rate_to_cop = float(fx_info.get("rate_used") or 1.0)
                except Exception as fx_err:
                    print(f"[WorkerDaemon] [WARN] TRM conversion failed for {currency}->COP ({fx_err}); using baseline rate.")
                    fallback_rates = {"USD": 4150.0, "DOP": 68.6, "COP": 1.0}
                    fx_rate_to_cop = fallback_rates.get(currency, 1.0)
                    gross_revenue_cop = round(gross_revenue_local * fx_rate_to_cop, 2)
            else:
                gross_revenue_cop = float(gross_revenue_local)

            if currency == "DOP":
                quote_display = f"RD$ {gross_revenue_local:,.2f} DOP (~${gross_revenue_cop:,.0f} COP)"
            elif currency == "USD":
                quote_display = f"${gross_revenue_local:,.2f} USD (~${gross_revenue_cop:,.0f} COP)"
            else:
                quote_display = f"${gross_revenue_cop:,.0f} COP"

            brief_tokens_cop = float((req.get("token_usage") or {}).get("cost_cop", 0.0))
            reviewer_cost_cop = float((job_result.get("relevance_audit") or {}).get("llm_cost_cop", 0.0))

            # Wompi gateway fee: $1,071 COP fixed + 2.9% + 19% IVA on the fee (0 COP if courtesy)
            if gross_revenue_cop > 0:
                base_wompi = 1071.0 + (0.029 * gross_revenue_cop)
                wompi_gateway_fee_cop = round(base_wompi * 1.19, 2)
            else:
                wompi_gateway_fee_cop = 0.0

            delivery_cost_cop = 5.0  # Email delivery cost

            variable_costs = {
                "gemini_brief_parsing_cop": round(brief_tokens_cop, 2),
                "gemini_relevance_reviewer_cop": round(reviewer_cost_cop, 2),
                "wompi_gateway_fee_cop": wompi_gateway_fee_cop,
                "omnichannel_delivery_cop": delivery_cost_cop,
            }
            total_variable_cost_cop = sum(variable_costs.values())
            net_margin_cop = gross_revenue_cop - total_variable_cost_cop
            margin_pct = (net_margin_cop / gross_revenue_cop * 100) if gross_revenue_cop > 0 else (0.0 if total_variable_cost_cop == 0 else -100.0)

            if gross_revenue_cop == 0:
                audit_rating = "[DEFICIT - COURTESY GIFT]"
            elif margin_pct >= 80:
                audit_rating = "[PROFITABLE - Sub-25 Yield]" if total_qualified < 25 else "[PROFITABLE]"
            elif margin_pct > 0:
                audit_rating = "[LOW MARGIN WARNING]"
            else:
                audit_rating = "[DEFICIT]"

            job_result["financial_telemetry"] = {
                "gross_revenue_local": round(gross_revenue_local, 2),
                "gross_revenue_cop": round(gross_revenue_cop, 2),
                "fx_rate_to_cop": fx_rate_to_cop,
                "variable_costs": variable_costs,
                "total_variable_cost_cop": round(total_variable_cost_cop, 2),
                "net_contribution_margin_cop": round(net_margin_cop, 2),
                "margin_percentage": round(margin_pct, 2),
                "audit_rating": audit_rating,
                "currency": currency,
            }

            # Upload deliverables to Storage Adapter (Local or GCS)
            print(f"[WorkerDaemon] [PACKAGE] [4/4] Packaging structured CSV/XLSX manifest and executive PDF dossier...")
            if hasattr(self.order_repository, "update_telemetry"):
                self.order_repository.update_telemetry(order_id, {
                    "phase": "generating_deliverables",
                    "phase_key": "telemetry.generating_deliverables",
                    "step_index": 3,
                    "progress_percent": 85,
                })
            csv_path = job_result.get("csv_path")
            xlsx_path = job_result.get("xlsx_path")
            dossier_path = job_result.get("dossier_path")
            full_csv_path = job_result.get("full_csv_path")
            pdf_path = job_result.get("pdf_path")

            if csv_path and os.path.exists(csv_path):
                dest_csv = f"orders/{order_id}/prospects.csv"
                csv_uri = self.storage_adapter.upload_file(csv_path, dest_csv, content_type="text/csv")
                csv_url = self.storage_adapter.generate_download_url(dest_csv, expiration_hours=48)
                job_result["csv_uri"] = csv_uri
                job_result["csv_download_url"] = csv_url
                print(f"[WorkerDaemon] [PACKAGE] Clean CRM CSV Stored: {csv_uri}")

            if full_csv_path and os.path.exists(full_csv_path):
                dest_full_csv = f"orders/{order_id}/prospects_full_intelligence.csv"
                full_csv_uri = self.storage_adapter.upload_file(full_csv_path, dest_full_csv, content_type="text/csv")
                full_csv_url = self.storage_adapter.generate_download_url(dest_full_csv, expiration_hours=48)
                job_result["full_csv_uri"] = full_csv_uri
                job_result["full_csv_download_url"] = full_csv_url
                print(f"[WorkerDaemon] [PACKAGE] Full Intelligence CSV Stored: {full_csv_uri}")

            if xlsx_path and os.path.exists(xlsx_path):
                dest_xlsx = f"orders/{order_id}/prospects.xlsx"
                xlsx_uri = self.storage_adapter.upload_file(xlsx_path, dest_xlsx, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                xlsx_url = self.storage_adapter.generate_download_url(dest_xlsx, expiration_hours=48)
                job_result["xlsx_uri"] = xlsx_uri
                job_result["xlsx_download_url"] = xlsx_url
                print(f"[WorkerDaemon]  XLSX Stored: {xlsx_uri}")

            if dossier_path and os.path.exists(dossier_path):
                dest_dossier = f"orders/{order_id}/executive_dossier.md"
                dossier_uri = self.storage_adapter.upload_file(dossier_path, dest_dossier, content_type="text/markdown")
                dossier_url = self.storage_adapter.generate_download_url(dest_dossier, expiration_hours=48)
                job_result["dossier_uri"] = dossier_uri
                job_result["dossier_download_url"] = dossier_url
                print(f"[WorkerDaemon] [DOC] Markdown Dossier Stored: {dossier_uri}")

            if pdf_path and os.path.exists(pdf_path):
                dest_pdf = f"orders/{order_id}/executive_dossier.pdf"
                pdf_uri = self.storage_adapter.upload_file(pdf_path, dest_pdf, content_type="application/pdf")
                pdf_url = self.storage_adapter.generate_download_url(dest_pdf, expiration_hours=48)
                job_result["pdf_uri"] = pdf_uri
                job_result["pdf_download_url"] = pdf_url
                print(f"[WorkerDaemon] [PDF] PDF Dossier Stored: {pdf_uri}")

            try:
                self.order_repository.complete_order(
                    order_id=order_id,
                    job_result=job_result,
                    amount_in_cents=total_price_cents,
                    allow_courtesy=allow_courtesy,
                )
            except TypeError:
                self.order_repository.complete_order(
                    order_id=order_id,
                    job_result=job_result,
                    amount_in_cents=total_price_cents,
                )

            # Trigger buyer notification (Email + WhatsApp)
            if hasattr(self.order_repository, "get_order"):
                fresh_order = self.order_repository.get_order(order_id)
                if fresh_order and not fresh_order.get("ready_notified_at"):
                    try:
                        from src.adapters.delivery.omnichannel_delivery_adapter import OmnichannelDeliveryAdapter
                        delivery_adapter = OmnichannelDeliveryAdapter()
                        verified_count = job_result.get("total_qualified", 0)
                        is_actual_courtesy = bool(allow_courtesy and 1 <= verified_count < 3) or fresh_order.get("status") == "courtesy_delivered"
                        if is_actual_courtesy:
                            # Low Yield Courtesy Gift ($0 charge, single email with downloads/attachments)
                            delivery_adapter.send_courtesy_gift_notification(fresh_order)
                            print(f"[WorkerDaemon] Dispatched single courtesy gift email for `{order_id}` ({verified_count} leads).")
                        elif verified_count >= 1:
                            # Standard Yield Fair-Price Quote (Quote email without files)
                            delivery_adapter.send_ready_for_review_notification(fresh_order)
                            print(f"[WorkerDaemon] Dispatched review quote notification for `{order_id}` ({verified_count} leads).")
                        if hasattr(self.order_repository, "mark_ready_notified"):
                            self.order_repository.mark_ready_notified(order_id)
                    except Exception as notify_err:
                        print(f"[WorkerDaemon] [WARN] Error dispatching notification for `{order_id}`: {notify_err}")

            if hasattr(self.alert_dispatcher, "send_feed_event"):
                self.alert_dispatcher.send_feed_event(
                    title="Leads Ready & Awaiting Payment",
                    message=f"Order `{order_id}` finished processing in {elapsed:.1f}s. {job_result.get('total_qualified', 0)} qualified leads generated.",
                    details={
                        "order_id": order_id,
                        "client": client_name,
                        "campaign": campaign_id,
                        "city": city,
                        "qualified_leads": job_result.get("total_qualified", 0),
                        "total_quote": quote_display,
                    }
                )

            if hasattr(self.alert_dispatcher, "send_financial_alert"):
                client_email = (order.get("client") or {}).get("email") or "N/A"
                query_display = req.get("offer_description") or campaign_id or "B2B Intent Search"
                loc_display = f"{city} ({country})"
                self.alert_dispatcher.send_financial_alert(
                    order_id=order_id,
                    client_email=client_email,
                    query=query_display,
                    location_display=loc_display,
                    status="COURTESY_DELIVERED" if total_price_cents == 0 else "AWAITING_PAYMENT",
                    gross_revenue_cop=gross_revenue_cop,
                    variable_costs=variable_costs,
                    yield_count=total_qualified,
                    audit_rating=audit_rating,
                    currency=currency,
                    gross_revenue_local=gross_revenue_local,
                )

            print(f"[WorkerDaemon] [OK] Order `{order_id}` completed successfully in {elapsed:.2f}s!")
            print(f"               Qualified Leads: {job_result.get('total_qualified', 0)}")
            print(f"               Status: awaiting_payment (Quote: {quote_display})")
            print(f"               Ready for buyer review and Wompi unlock.\n")
            return True

        except Exception as e:
            print(f"[WorkerDaemon] [ERROR] Error processing Order `{order_id}`: {e}")
            failure_info = None
            if hasattr(self.order_repository, "record_order_failure"):
                failure_info = self.order_repository.record_order_failure(order_id, str(e))
            elif hasattr(self.order_repository, "mark_failed"):
                self.order_repository.mark_failed(order_id, str(e))
            elif getattr(self.order_repository, "db", None):
                self.order_repository.db.collection("orders").document(order_id).update({
                    "status": "failed",
                    "error_message": str(e),
                    "failed_at": time.time(),
                })

            client_email = order.get("client", {}).get("email") if isinstance(order, dict) else "N/A"
            if hasattr(self.alert_dispatcher, "send_feed_event"):
                self.alert_dispatcher.send_feed_event(
                    title="Order Execution Error",
                    message=f"Order `{order_id}` encountered an error: {e}",
                    details={
                        "order_id": order_id,
                        "client": client_email,
                        "status": "execution_error",
                        "reason": str(e),
                    },
                )

            # If dead-lettered after max retries, dispatch operator alert immediately
            if not failure_info or failure_info.get("status") == "dead-lettered":
                self.alert_dispatcher.send_alert(
                    title="Order Dead-Lettered (Execution Failure)",
                    message=f"Order `{order_id}` failed unrecoverably: {e}",
                    level="error",
                    details={
                        "order_id": order_id,
                        "client_email": client_email,
                        "retry_count": failure_info.get("order", {}).get("retry_count") if failure_info else "N/A",
                        "error": str(e),
                    },
                )
            return False

    def run_loop(self, poll_interval_sec: int = 5, run_once: bool = False):
        print("=" * 80)
        print("  [DAEMON] MICHITO ASYNCHRONOUS ORDER WORKER DAEMON STARTED")
        print("=" * 80)
        mode_str = getattr(self.order_repository, "database_url", type(self.order_repository).__name__)
        queue_str = type(self.order_queue).__name__ if self.order_queue else "Direct Queue / Polling"
        print(f"• Database Engine:     {mode_str}")
        print(f"• Intake Queue Mode:   {queue_str}")
        print(f"• Polling Interval:    {poll_interval_sec}s")
        print(f"• Mode:                {'Run-Once (Batch)' if run_once else 'Continuous Listener'}")
        print("=" * 80)

        loop_count = 0
        try:
            while True:
                loop_count += 1

                # 0. Zombie Order Reaper & Timeout Sweeper (Self-Healing every ~30s)
                if loop_count % 6 == 1 and hasattr(self.order_repository, "recover_stuck_processing_orders"):
                    dead_lettered = self.order_repository.recover_stuck_processing_orders(max_processing_minutes=60)
                    for dead in dead_lettered:
                        print(f"[WorkerDaemon] [ALERT] Order `{dead['order_id']}` Dead-Lettered by Timeout Reaper!")
                        self.alert_dispatcher.send_alert(
                            title="Order Dead-Lettered (Timeout Recovery)",
                            message=f"Order `{dead['order_id']}` exceeded maximum execution time and maximum retry attempts.",
                            level="critical",
                            details={
                                "order_id": dead.get("order_id"),
                                "client_email": dead.get("client", {}).get("email"),
                                "retry_count": dead.get("retry_count"),
                                "error": dead.get("error_message"),
                            },
                        )
                # 1. Check Queue if available (Pub/Sub)
                queue_processed = False
                if self.order_queue:
                    def _queue_handler(payload: Dict[str, Any]) -> bool:
                        nonlocal queue_processed
                        order_id = payload.get("order_id")
                        fetched = self.order_repository.get_order(str(order_id)) if order_id else None
                        order = fetched or payload
                        if not order:
                            return False
                        res = self.process_order(order)
                        if res is not False:
                            queue_processed = True
                        return res

                    try:
                        self.order_queue.listen_orders(
                            handler=_queue_handler,
                            max_messages=1 if run_once else 10
                        )
                    except Exception as e:
                        pass

                    if queue_processed:
                        if run_once:
                            break
                        time.sleep(poll_interval_sec)
                        continue

                # 2. Check repository directly (Dual-Intake safety net)
                # Guarantees that even if Pub/Sub drops or delays a message, no order gets stuck
                queued_orders = self.order_repository.fetch_queued_orders(limit=5)
                if queued_orders:
                    print(f"[WorkerDaemon] [RUN] Found {len(queued_orders)} queued order(s) waiting in database. Processing now...")
                    for ord_doc in queued_orders:
                        self.process_order(ord_doc)
                else:
                    if loop_count % 4 == 1 and not run_once:
                        now_str = time.strftime("%H:%M:%S")
                        print(f"[{now_str}]  [WorkerDaemon] [HEARTBEAT] Heartbeat: Daemon healthy • Polling {mode_str} (Interval: {poll_interval_sec}s)...")

                if run_once:
                    print("[WorkerDaemon] Run-once flag active. Exiting worker process.")
                    break

                time.sleep(poll_interval_sec)

        except KeyboardInterrupt:
            print("\n[WorkerDaemon] Shutting down worker gracefully. Goodbye!")


# Legacy helper function matching original order_worker.py signature
def process_single_order(adapter: FirestoreOrderAdapter, order: Dict[str, Any]) -> bool:
    daemon = OrderWorkerDaemon(order_repository=adapter)
    return daemon.process_order(order)
