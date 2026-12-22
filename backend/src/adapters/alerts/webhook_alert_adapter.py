"""
Michito Watchdog & Operator Alert Dispatcher.
Dispatches critical operational alerts (Dead-Lettered Orders, SECOP API outages,
Payment reconciliation failures) to #michito-alerts, and business activity
(new orders, lead delivery, approved payments) to #michito-orders-feed.
Supports Discord, Slack, and generic HTTP Webhooks.
"""

import os
import json
import logging
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List
import requests

logger = logging.getLogger(__name__)


class WebhookAlertAdapter:
    """
    Outbound Alert Dispatcher supporting Discord, Slack, and generic webhook endpoints.
    Fails safely without raising exceptions to protect pipeline continuity.
    """

    def __init__(
        self,
        webhook_url: Optional[str] = None,
        feed_webhook_url: Optional[str] = None,
        hitl_webhook_url: Optional[str] = None,
    ):
        self.webhook_url = webhook_url or os.environ.get("ALERT_WEBHOOK_URL", "")
        self.feed_webhook_url = feed_webhook_url or os.environ.get("ORDERS_FEED_WEBHOOK_URL", "")
        self.hitl_webhook_url = hitl_webhook_url or os.environ.get("HITL_REVIEW_WEBHOOK_URL", "")

    def send_alert(
        self,
        title: str,
        message: str,
        level: str = "error",
        details: Optional[Dict[str, Any]] = None,
        target_url: Optional[str] = None,
    ) -> bool:
        """
        Dispatches a high-priority operational alert (defaults to ALERT_WEBHOOK_URL / #michito-alerts).
        Logs to system logger and stdout in all cases.
        """
        dest_url = target_url or self.webhook_url
        now = datetime.now(timezone.utc)
        payload_details = details or {}
        order_id = payload_details.get("order_id", "N/A")
        client_email = payload_details.get("client_email", "N/A")
        error_info = payload_details.get("error", "No additional details")

        # 1. Always log locally for cloud observability (Cloud Logging / stdout)
        log_line = f"[WatchdogAlert] [{level.upper()}] {title} | Order: {order_id} | Client: {client_email} | Message: {message} | Error: {error_info}"
        if level.lower() in ("critical", "error"):
            logger.error(log_line)
        else:
            logger.warning(log_line)

        if not dest_url:
            return False

        # 2. Format payload for destination provider with explicit Environment & Priority classification
        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()
        if raw_env in ("PROD", "PRODUCTION"):
            env_tag = "[PROD • SUPER HIGH PRIORITY]"
            priority_tag = "P0 - CRITICAL" if level.lower() in ("critical", "error") else "P1 - HIGH"
        elif raw_env == "STAGING":
            env_tag = "[STAGING • TEST/QA]"
            priority_tag = "P2 - STAGING"
        else:
            env_tag = "[DEV • LOCAL WORKSTATION]"
            priority_tag = "P3 - DEV TEST"

        try:
            if "discord.com" in dest_url:
                color_code = 15158332 if level.lower() in ("critical", "error") else 16753920
                payload = {
                    "username": "Michito Watchdog",
                    "embeds": [
                        {
                            "title": f"[{raw_env}] [ALERT] {title}",
                            "description": message,
                            "color": color_code,
                            "fields": [
                                {"name": "Environment", "value": raw_env, "inline": True},
                                {"name": "Priority", "value": priority_tag, "inline": True},
                                {"name": "Order ID", "value": str(order_id), "inline": True},
                                {"name": "Client", "value": str(client_email), "inline": True},
                                {"name": "Retries", "value": str(payload_details.get("retry_count", 0)), "inline": True},
                                {"name": "Error Details", "value": str(error_info)[:800], "inline": False},
                            ],
                            "footer": {"text": f"Michito B2B Reliability Engine • {raw_env}"},
                            "timestamp": now.isoformat(),
                        }
                    ],
                }
            elif "slack.com" in dest_url:
                payload = {
                    "text": (
                        f"*{env_tag} [{priority_tag}] {title}*\n"
                        f"*Environment*: `{raw_env}` | *Level*: `{level.upper()}`\n"
                        f"*Order*: `{order_id}` | *Client*: `{client_email}`\n"
                        f"*Summary*: {message}\n"
                        f"```{str(error_info)[:500]}```"
                    )
                }
            else:
                # Generic JSON Webhook (Zapier, Make, Telegram forwarder, custom API)
                payload = {
                    "event": "michito.watchdog.alert",
                    "timestamp": now.isoformat(),
                    "environment": raw_env,
                    "priority": priority_tag,
                    "level": level,
                    "title": title,
                    "message": message,
                    "details": payload_details,
                }

            # 3. Fire HTTP POST with short timeout
            res = requests.post(
                dest_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=3.5,
            )
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[WatchdogAlert] Failed to dispatch webhook alert to {dest_url}: {e}")
            return False

    def send_feed_event(
        self,
        title: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Dispatches commercial order milestone events (New Order, Leads Delivered, Payment Approved)
        to the #michito-orders-feed channel (or fallback to ALERT_WEBHOOK_URL).
        """
        dest_url = self.feed_webhook_url or self.webhook_url
        now = datetime.now(timezone.utc)
        payload_details = details or {}
        order_id = payload_details.get("order_id", "N/A")

        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()
        if raw_env in ("PROD", "PRODUCTION"):
            env_badge = "[PROD]"
            env_label = "Production"
        elif raw_env == "STAGING":
            env_badge = "[STAGING]"
            env_label = "Staging / QA"
        else:
            env_badge = "[DEV]"
            env_label = "Local / Development"

        log_line = f"[OrdersFeed] [{raw_env}] {title} | Order: {order_id} | Message: {message}"
        logger.info(log_line)

        if not dest_url or os.environ.get("ENVIRONMENT") == "test" or os.environ.get("TESTING") == "1":
            return False

        try:
            if "slack.com" in dest_url:
                # Clean, rich Slack formatting for business events
                fields_str = f"• *Environment*: `{raw_env}` ({env_label})\n"
                if payload_details:
                    for k, v in payload_details.items():
                        if k != "raw" and v is not None:
                            k_clean = k.replace("_", " ").title()
                            fields_str += f"• *{k_clean}*: {v}\n"

                body_text = f"*{env_badge} {title}*\n{message}"
                if fields_str:
                    body_text += f"\n{fields_str.strip()}"

                payload = {"text": body_text}
            elif "discord.com" in dest_url:
                color_code = 3066993 if raw_env in ("PROD", "PRODUCTION") else 3447003
                payload = {
                    "username": "Michito Orders Feed",
                    "embeds": [
                        {
                            "title": f"[{raw_env}] {title}",
                            "description": message,
                            "color": color_code,
                            "fields": [
                                {"name": "Environment", "value": f"`{raw_env}`", "inline": True},
                                *[
                                    {"name": k.replace("_", " ").title(), "value": str(v), "inline": True}
                                    for k, v in payload_details.items()
                                    if k != "raw" and v is not None
                                ],
                            ],
                            "footer": {"text": f"Michito Feed • {raw_env}"},
                            "timestamp": now.isoformat(),
                        }
                    ],
                }
            else:
                payload = {
                    "event": "michito.orders.feed",
                    "timestamp": now.isoformat(),
                    "environment": raw_env,
                    "title": f"[{raw_env}] {title}",
                    "message": message,
                    "details": payload_details,
                }

            res = requests.post(
                dest_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=3.5,
            )
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[OrdersFeed] Failed to dispatch feed event to {dest_url}: {e}")
            return False

    def send_financial_alert(
        self,
        order_id: str,
        client_email: str,
        query: str,
        location_display: str,
        status: str,
        gross_revenue_cop: float,
        variable_costs: Dict[str, float],
        yield_count: int,
        audit_rating: str,
        token_counts: Optional[Dict[str, int]] = None,
        currency: str = "COP",
        gross_revenue_local: Optional[float] = None,
    ) -> bool:
        """
        Dispatches unit economics and profitability audit events to #michito-alerts.
        Calculates: Gross Revenue (COP) - Total Variable Cost (COP) = Net Contribution Margin (COP),
        while displaying local billed currency (DOP / USD) alongside the TRM-converted COP value.
        """
        dest_url = self.webhook_url
        now = datetime.now(timezone.utc)
        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()

        curr_upper = (currency or "COP").upper()
        total_variable_cost_cop = sum(variable_costs.values())
        net_margin_cop = gross_revenue_cop - total_variable_cost_cop
        margin_pct = (net_margin_cop / gross_revenue_cop * 100) if gross_revenue_cop > 0 else (0.0 if total_variable_cost_cop == 0 else -100.0)

        if curr_upper == "DOP" and gross_revenue_local is not None:
            revenue_display = f"RD$ {gross_revenue_local:,.2f} DOP (${gross_revenue_cop:,.0f} COP)"
            breakdown_header = "FINANCIAL BREAKDOWN (Normalized to COP | Billed in DOP):"
        elif curr_upper == "USD" and gross_revenue_local is not None:
            revenue_display = f"${gross_revenue_local:,.2f} USD (${gross_revenue_cop:,.0f} COP)"
            breakdown_header = "FINANCIAL BREAKDOWN (Normalized to COP | Billed in USD):"
        else:
            revenue_display = f"${gross_revenue_cop:,.0f} COP"
            breakdown_header = "FINANCIAL BREAKDOWN (COP):"

        # Country flag mapping
        c_flag = "🇨🇴"
        if "republica dominicana" in location_display.lower() or "santo domingo" in location_display.lower() or " DO" in location_display or "(DO)" in location_display:
            c_flag = "🇩🇴"
        elif "ecuador" in location_display.lower() or "quito" in location_display.lower() or "guayaquil" in location_display.lower() or " EC" in location_display or "(EC)" in location_display:
            c_flag = "🇪🇨"

        cost_breakdown_lines = []
        for cost_key, cost_val in variable_costs.items():
            label = cost_key.replace("_cop", "").replace("_", " ").title()
            cost_breakdown_lines.append(f"• {label}: ${cost_val:,.2f} COP")

        cost_breakdown_text = "\n".join(cost_breakdown_lines)

        summary_text = (
            f"[{raw_env}] [FINANCIAL AUDIT] Order `{order_id}` {c_flag}\n"
            f"• Query: \"{query}\"\n"
            f"• Location: {location_display}\n"
            f"• Verified Yield: {yield_count} qualified leads\n"
            f"• Order Status: {status}\n\n"
            f"{breakdown_header}\n"
            f"• Gross Revenue: {revenue_display}\n"
            f"{cost_breakdown_text}\n"
            f"----------------------------------------\n"
            f"• Total Variable Cost: ${total_variable_cost_cop:,.2f} COP\n"
            f"• Net Margin: ${net_margin_cop:,.2f} COP ({margin_pct:.1f}%)\n"
            f"• Audit Rating: {audit_rating}"
        )

        logger.info(f"[FinancialAlert] [{audit_rating}] Order: {order_id} | Revenue: {revenue_display} | Cost: ${total_variable_cost_cop:,.2f} COP | Margin: ${net_margin_cop:,.2f} COP ({margin_pct:.1f}%)")

        if not dest_url or os.environ.get("ENVIRONMENT") == "test" or os.environ.get("TESTING") == "1":
            return False

        try:
            if "discord.com" in dest_url:
                color_code = 3066993 if "PROFITABLE" in audit_rating else (16753920 if "LOW MARGIN" in audit_rating else 15158332)
                payload = {
                    "username": "Michito Financial Watchdog",
                    "embeds": [
                        {
                            "title": f"[{raw_env}] [FINANCIAL AUDIT] {audit_rating} {c_flag}",
                            "description": f"Order `{order_id}` • {client_email}",
                            "color": color_code,
                            "fields": [
                                {"name": "Query", "value": (query)[:250], "inline": False},
                                {"name": "Location / Yield", "value": f"{location_display} ({yield_count} leads)", "inline": True},
                                {"name": "Status", "value": status, "inline": True},
                                {"name": "Gross Revenue", "value": revenue_display, "inline": True},
                                {"name": "Total Variable Cost", "value": f"${total_variable_cost_cop:,.2f} COP", "inline": True},
                                {"name": "Net Contribution Margin", "value": f"${net_margin_cop:,.2f} COP ({margin_pct:.1f}%)", "inline": True},
                                {"name": "Cost Detail", "value": cost_breakdown_text[:1000] if cost_breakdown_text else "None", "inline": False},
                            ],
                            "footer": {"text": f"Michito Unit Economics • {raw_env}"},
                            "timestamp": now.isoformat(),
                        }
                    ],
                }
            elif "slack.com" in dest_url:
                payload = {"text": summary_text}
            else:
                payload = {
                    "event": "michito.financial.audit",
                    "timestamp": now.isoformat(),
                    "environment": raw_env,
                    "order_id": order_id,
                    "client_email": client_email,
                    "query": query,
                    "location": location_display,
                    "yield_count": yield_count,
                    "currency": curr_upper,
                    "gross_revenue_local": gross_revenue_local if gross_revenue_local is not None else gross_revenue_cop,
                    "gross_revenue_cop": gross_revenue_cop,
                    "variable_costs": variable_costs,
                    "total_variable_cost_cop": total_variable_cost_cop,
                    "net_margin_cop": net_margin_cop,
                    "margin_percentage": margin_pct,
                    "audit_rating": audit_rating,
                }

            res = requests.post(
                dest_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=3.5,
            )
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[FinancialAlert] Failed to dispatch financial alert: {e}")
            return False

    def send_hitl_review_card(
        self,
        review_id: str,
        order_id: str,
        triggers: list,
        country: str,
        city: str,
        prompt: str,
        requested_limit: int,
        delivered_count: int,
        evaluated_count: int,
        rejected_count: int,
        summary_payload: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Dispatches ONE aggregated, exception-only Human-In-The-Loop review card
        to #michito-hitl-reviews (HITL_REVIEW_WEBHOOK_URL, fallback ALERT_WEBHOOK_URL).
        """
        dest_url = self.hitl_webhook_url or self.webhook_url
        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()
        payload_data = summary_payload or {}

        c_flag = "🇨🇴" if (country or "").upper() == "CO" else ("🇩🇴" if (country or "").upper() == "DO" else ("🇪🇨" if (country or "").upper() == "EC" else "🌎"))
        triggers_str = ", ".join(triggers or [])
        grouped_reasons = payload_data.get("rejection_reasons_by_sector") or {}
        reasons_lines = [f"• {sec}: {cnt}" for sec, cnt in list(grouped_reasons.items())[:5]]
        borderline = payload_data.get("borderline_candidates") or []
        borderline_lines = [
            f"• {b.get('company_name', 'N/A')} ({b.get('confidence', 0)}/100) — {b.get('reason', '')[:90]}"
            for b in borderline[:5]
        ]
        proposed_negs = payload_data.get("proposed_negative_terms") or []
        proposed_stops = payload_data.get("proposed_stop_words") or []

        logger.warning(
            f"[HITLReview] [{raw_env}] Review `{review_id}` for Order `{order_id}` | "
            f"Triggers: [{triggers_str}] | Yield: {delivered_count}/{requested_limit} "
            f"(Evaluated: {evaluated_count}, Rejected: {rejected_count})"
        )

        if not dest_url or os.environ.get("ENVIRONMENT") == "test" or os.environ.get("TESTING") == "1":
            return False

        card_text = (
            f"*[{raw_env}] [P1 - HITL REVIEW] {c_flag} Order `{order_id}` (`{review_id}`)*\n"
            f"*Triggers*: `{triggers_str}`\n"
            f"*Coverage*: {city} ({country}) | *Yield*: `{delivered_count}/{requested_limit}` "
            f"(Reviewed: `{evaluated_count}`, Rejected: `{rejected_count}`)\n"
            f"*Prompt*: {(prompt or '')[:220]}\n"
        )
        if reasons_lines:
            card_text += "*Top Rejection Buckets*:\n" + "\n".join(reasons_lines) + "\n"
        if borderline_lines:
            card_text += "*Borderline Candidates (Spot-Check)*:\n" + "\n".join(borderline_lines) + "\n"
        if proposed_negs:
            card_text += f"*Proposed Negative Exclusions*: `{', '.join(proposed_negs[:8])}`\n"
        if proposed_stops:
            card_text += f"*Proposed Query Stop-Words*: `{', '.join(proposed_stops[:6])}`\n"
        card_text += f"*Resolve API*: `POST /api/v1/admin/hitl/{review_id}/resolve`"

        try:
            if "slack.com" in dest_url:
                body = {"text": card_text}
            elif "discord.com" in dest_url:
                body = {
                    "username": "Michito HITL Desk",
                    "content": card_text[:1900],
                }
            else:
                body = {
                    "event": "michito.hitl.review",
                    "environment": raw_env,
                    "review_id": review_id,
                    "order_id": order_id,
                    "triggers": triggers,
                    "country": country,
                    "city": city,
                    "prompt": prompt,
                    "requested_limit": requested_limit,
                    "delivered_count": delivered_count,
                    "evaluated_count": evaluated_count,
                    "rejected_count": rejected_count,
                    "summary": payload_data,
                }
            res = requests.post(dest_url, json=body, headers={"Content-Type": "application/json"}, timeout=3.5)
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[HITLReview] Failed to dispatch HITL card: {e}")
            return False

    def send_budget_cap_hitl_alert(
        self,
        service_name: str,
        cap_scope: str,
        daily_used: int,
        daily_cap: int,
        monthly_used: int,
        monthly_cap: int,
        estimated_unit_cost_usd: float = 0.035,
        country: str = "",
        query_preview: str = "",
    ) -> bool:
        """
        Dispatches a deduplicated P1 HITL approval card in Production when a free-tier
        external discovery API cap (e.g., Google Places 30/day or 900/month) is exhausted,
        asking operators whether to authorize paid overage via `/api/v1/admin/settings`.
        """
        dest_url = self.hitl_webhook_url or self.webhook_url
        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()

        logger.warning(
            f"[HITLBudgetGate] [{raw_env}] {service_name} {cap_scope} free-tier cap reached "
            f"(Daily: {daily_used}/{daily_cap}, Monthly: {monthly_used}/{monthly_cap}). "
            f"Layer 3 paused at $0.00 pending human cost approval."
        )

        if not dest_url or os.environ.get("ENVIRONMENT") == "test" or os.environ.get("TESTING") == "1":
            return False

        est_cop = round(estimated_unit_cost_usd * 4150)
        frontend_url = (os.environ.get("FRONTEND_URL") or "https://michito.app").rstrip("/")
        card_text = (
            f"*[{raw_env}] [P1 - COST APPROVAL REQUIRED] {service_name} Free-Tier Cap Reached ({cap_scope})*\n"
            f"*Usage*: Daily `{daily_used}/{daily_cap}` | Monthly `{monthly_used}/{monthly_cap}`\n"
            f"*Current Action*: Paused at `$0.00` (`places_allow_paid_overage=false`).\n"
            f"*Estimated Overage Cost*: ~`${estimated_unit_cost_usd:.3f} USD` (~`${est_cop:,} COP`) per request (up to 20 discovered B2B companies).\n"
        )
        if country or query_preview:
            card_text += f"*Triggered By*: `{country or 'ALL'}` — `{(query_preview or '')[:140]}`\n"
        card_text += (
            f"*Approve in Admin Console*: {frontend_url}/admin -> *Live Controls* (`places_allow_paid_overage`)\n"
            "*Or via API*: `PATCH /api/v1/admin/settings` with "
            "`{\"places_allow_paid_overage\": true, \"places_daily_call_budget\": 100}`\n"
            "*Keep Paused ($0)*: No action required — counter resets automatically next UTC day/month."
        )

        try:
            if "slack.com" in dest_url:
                body = {"text": card_text}
            elif "discord.com" in dest_url:
                body = {"username": "Michito Cost Guard", "content": card_text[:1900]}
            else:
                body = {
                    "event": "michito.hitl.budget_cap",
                    "environment": raw_env,
                    "service": service_name,
                    "cap_scope": cap_scope,
                    "daily_used": daily_used,
                    "daily_cap": daily_cap,
                    "monthly_used": monthly_used,
                    "monthly_cap": monthly_cap,
                }
            res = requests.post(dest_url, json=body, headers={"Content-Type": "application/json"}, timeout=3.5)
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[HITLBudgetGate] Failed to dispatch budget approval alert: {e}")
            return False

    def send_ai_outage_hitl_alert(
        self,
        cooling_models: List[str],
        last_status_code: Optional[int] = None,
        last_reason: str = "",
        cooldown_seconds: int = 300,
    ) -> bool:
        """
        Dispatches a deduplicated P1 HITL escalation card when ALL models in `ai_model_ladder`
        enter circuit-breaker cooldown simultaneously (e.g., Gemini 429/503 outage), directing
        operators to Admin Console -> Live Controls to swap `ai_model_ladder` live without redeploy.
        """
        dest_url = self.hitl_webhook_url or self.webhook_url
        raw_env = (os.environ.get("ENVIRONMENT") or "development").upper()
        frontend_url = (os.environ.get("FRONTEND_URL") or "https://michito.app").rstrip("/")

        logger.error(
            f"[HITLAiOutage] [{raw_env}] ALL Gemini models in ai_model_ladder are cooling down: "
            f"{cooling_models} (status={last_status_code or 'timeout'}, reason={last_reason[:120]})"
        )

        if not dest_url or os.environ.get("ENVIRONMENT") == "test" or os.environ.get("TESTING") == "1":
            return False

        card_text = (
            f"*[{raw_env}] [P1 - AI PROVIDER OUTAGE] Full Gemini Failover Ladder Exhausted*\n"
            f"*Models in Cooldown ({cooldown_seconds}s)*: `{', '.join(cooling_models)}`\n"
            f"*Last Error*: HTTP `{last_status_code or 'timeout'}` — `{(last_reason or 'provider error')[:140]}`\n"
            f"*Accuracy Guard*: Live orders are protected by `hitl_hold_fallback_orders` ($0 charged until human review).\n"
            f"*Hot-Swap Model Ladder*: {frontend_url}/admin -> *Live Controls* (`ai_model_ladder`)"
        )

        try:
            if "slack.com" in dest_url:
                body = {"text": card_text}
            elif "discord.com" in dest_url:
                body = {"username": "Michito AI Watchdog", "content": card_text[:1900]}
            else:
                body = {
                    "event": "michito.hitl.ai_outage",
                    "environment": raw_env,
                    "cooling_models": cooling_models,
                    "last_status_code": last_status_code,
                    "last_reason": last_reason[:200],
                }
            res = requests.post(dest_url, json=body, headers={"Content-Type": "application/json"}, timeout=3.5)
            return res.status_code in (200, 201, 204)
        except Exception as e:
            logger.warning(f"[HITLAiOutage] Failed to dispatch AI outage escalation alert: {e}")
            return False
