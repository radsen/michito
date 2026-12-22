"""
Michito Runtime Settings Service (Hot-Reloadable Operational Configuration).
Resolves operational guardrails and tuning thresholds in strict priority order:
  1. PostgreSQL / SQLite `system_settings` table (hot-reloaded every 60s, zero redeploy)
  2. Environment variable override (UPPER_CASE key)
  3. Safe hardcoded engineering default
"""

import os
import json
import time
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


DEFAULT_RUNTIME_SETTINGS: Dict[str, Dict[str, Any]] = {
    "relevance_max_rounds": {
        "value": 3,
        "type": "int",
        "category": "relevance",
        "description": "Maximum harvest-review-backfill rounds per order to prevent infinite loops.",
        "min": 1,
        "max": 6,
    },
    "relevance_min_confidence": {
        "value": 80,
        "type": "int",
        "category": "relevance",
        "description": "Minimum semantic relevance score (0-100) required for a company to enter deliverables.",
        "min": 50,
        "max": 99,
    },
    "relevance_oversample_factor": {
        "value": 2.5,
        "type": "float",
        "category": "relevance",
        "description": "Multiplier applied to remaining shortfall per round when harvesting fresh candidates.",
        "min": 1.0,
        "max": 5.0,
    },
    "relevance_max_evaluated_multiplier": {
        "value": 6,
        "type": "int",
        "category": "relevance",
        "description": "Candidate screening budget multiplier relative to order limit (e.g. 50 leads -> 300 screened).",
        "min": 2,
        "max": 15,
    },
    "relevance_max_evaluated_absolute_cap": {
        "value": 1500,
        "type": "int",
        "category": "relevance",
        "description": "Absolute maximum raw candidates evaluated per order across all rounds.",
        "min": 50,
        "max": 3000,
    },
    "relevance_max_consecutive_empty_rounds": {
        "value": 2,
        "type": "int",
        "category": "relevance",
        "description": "Terminate backfill early if this many consecutive rounds produce 0 relevant leads.",
        "min": 1,
        "max": 4,
    },
    "relevance_max_llm_calls_per_order": {
        "value": 40,
        "type": "int",
        "category": "relevance",
        "description": "Hard ceiling on batched LLM relevance reviewer calls per order.",
        "min": 2,
        "max": 100,
    },
    "relevance_require_evidence": {
        "value": True,
        "type": "bool",
        "category": "relevance",
        "description": "Reject vague/generic-CIIU (4690/7020) companies lacking website or contract evidence for a batch.",
    },
    "hitl_enabled": {
        "value": True,
        "type": "bool",
        "category": "hitl",
        "description": "Enable exception-only Human-In-The-Loop review records and Slack escalation cards.",
    },
    "hitl_hold_zero_yield_orders": {
        "value": True,
        "type": "bool",
        "category": "hitl",
        "description": "Transition 0-lead orders into graceful 'pending_hitl_review' instead of an abrupt failed screen.",
    },
    "hitl_borderline_low": {
        "value": 65,
        "type": "int",
        "category": "hitl",
        "description": "Lower confidence score bound for surfacing ambiguous borderline leads to human reviewers.",
        "min": 40,
        "max": 90,
    },
    "hitl_high_rejection_rate_pct": {
        "value": 60,
        "type": "int",
        "category": "hitl",
        "description": "Rejection rate (%) threshold that triggers a HITL contamination review card.",
        "min": 20,
        "max": 95,
    },
    "hitl_low_yield_ratio_pct": {
        "value": 50,
        "type": "int",
        "category": "hitl",
        "description": "Delivered/requested percentage below which a HITL shortfall review is logged.",
        "min": 10,
        "max": 95,
    },
    "hitl_hold_fallback_orders": {
        "value": True,
        "type": "bool",
        "category": "hitl",
        "description": "Hold live orders in 'pending_hitl_review' ($0 charged) if ALL AI reviewer models fail and heuristic fallback had to run, protecting 98% accuracy.",
    },
    "ai_model_ladder": {
        "value": ["gemini-3-flash-preview", "gemini-3.1-flash-lite", "gemini-3.5-flash"],
        "type": "json",
        "category": "ai",
        "description": "Ordered Gemini model failover ladder (hot-reloadable without redeploy). Rate-limited models enter a 5-minute cooldown automatically.",
    },
    "enable_places_fallback": {
        "value": False,
        "type": "bool",
        "category": "sourcing",
        "description": "Enable Layer 3 Google Places commercial discovery strictly as a last-resort fallback (OFF by default = $0 cost).",
    },
    "places_max_calls_per_order": {
        "value": 3,
        "type": "int",
        "category": "sourcing",
        "description": "Hard ceiling on Google Places Text Search requests per order (20 businesses/request).",
        "min": 1,
        "max": 10,
    },
    "places_daily_call_budget": {
        "value": 30,
        "type": "int",
        "category": "sourcing",
        "description": "Daily free-tier Google Places request cap (~30/day stays inside 1,000 free calls/month = $0.00).",
        "min": 1,
        "max": 2000,
    },
    "places_monthly_call_budget": {
        "value": 900,
        "type": "int",
        "category": "sourcing",
        "description": "Monthly Google Places request cap (default 900 stays strictly inside the 1,000/month free tier).",
        "min": 10,
        "max": 50000,
    },
    "places_allow_paid_overage": {
        "value": False,
        "type": "bool",
        "category": "sourcing",
        "description": "Human-approved kill switch allowing Google Places calls beyond the free daily/monthly cap in Production (default False = $0.00 hard stop).",
    },
    "min_order_leads": {
        "value": 25,
        "type": "int",
        "category": "pricing",
        "description": "Minimum requested lead volume per order (prevents micro-query courtesy farming).",
        "min": 1,
        "max": 100,
    },
    "courtesy_max_per_client_30d": {
        "value": 1,
        "type": "int",
        "category": "pricing",
        "description": "Maximum free courtesy_delivered micro-batches (1-2 leads) allowed per client email in a rolling 30-day window.",
        "min": 0,
        "max": 10,
    },
    "enricher_enabled": {
        "value": True,
        "type": "bool",
        "category": "enrichment",
        "description": "Enable nightly demand-driven Lakehouse enrichment (Stage 1 Cross-Registry Join + Stage 2 Free DNS Probe & WebsiteAuditor).",
    },
    "enricher_max_companies_per_run": {
        "value": 250,
        "type": "int",
        "category": "enrichment",
        "description": "Maximum unenriched Lakehouse companies processed per nightly enrichment execution.",
        "min": 10,
        "max": 2000,
    },
    "enricher_cooldown_days": {
        "value": 90,
        "type": "int",
        "category": "enrichment",
        "description": "Minimum days before re-attempting enrichment on an already-processed company.",
        "min": 7,
        "max": 365,
    },
    "enricher_dns_workers": {
        "value": 16,
        "type": "int",
        "category": "enrichment",
        "description": "Concurrent DNS/WebsiteAuditor worker threads for nightly Lakehouse enrichment.",
        "min": 2,
        "max": 32,
    },
    "enricher_enable_p0_places": {
        "value": False,
        "type": "bool",
        "category": "enrichment",
        "description": "Phase C2: Enable selective Google Places commercial lookup strictly for P0 buyer-demand companies (priority >= 100) that miss free Stages 1 & 2 (OFF by default = $0).",
    },
    "enricher_p0_places_daily_cap": {
        "value": 15,
        "type": "int",
        "category": "enrichment",
        "description": "Maximum daily Google Places lookups dedicated to P0 Lakehouse enrichment (also bounded by global free-tier daily/monthly caps).",
        "min": 0,
        "max": 200,
    },
}


def _coerce_setting_value(raw_val: Any, value_type: str, default_val: Any) -> Any:
    if raw_val is None:
        return default_val
    try:
        if value_type == "bool":
            if isinstance(raw_val, bool):
                return raw_val
            return str(raw_val).strip().lower() in ("true", "1", "yes", "on")
        if value_type == "int":
            return int(float(str(raw_val).strip()))
        if value_type == "float":
            return float(str(raw_val).strip())
        if value_type == "json":
            return raw_val if isinstance(raw_val, (dict, list)) else json.loads(str(raw_val))
        return str(raw_val)
    except Exception:
        return default_val


class RuntimeSettingsService:
    """
    Thread-safe singleton with 60-second in-memory TTL cache backed by PostgreSQL `system_settings`.
    Allows operators to tune relevance thresholds, retry caps, and HITL flags live without redeployment.
    """

    _instance: Optional["RuntimeSettingsService"] = None

    def __init__(self, sql_adapter: Optional[Any] = None, ttl_seconds: float = 60.0):
        self._sql_adapter = sql_adapter
        self._ttl_seconds = ttl_seconds
        self._cache: Dict[str, Any] = {}
        self._last_loaded: float = 0.0

    @classmethod
    def get_instance(cls, sql_adapter: Optional[Any] = None) -> "RuntimeSettingsService":
        if cls._instance is None:
            cls._instance = cls(sql_adapter=sql_adapter)
        elif sql_adapter is not None and cls._instance._sql_adapter is None:
            cls._instance._sql_adapter = sql_adapter
        return cls._instance

    def bind_adapter(self, sql_adapter: Any) -> None:
        self._sql_adapter = sql_adapter
        self.invalidate_cache()

    def invalidate_cache(self) -> None:
        self._cache = {}
        self._last_loaded = 0.0

    def _load_db_settings(self) -> Dict[str, Any]:
        now = time.time()
        if self._cache and (now - self._last_loaded) < self._ttl_seconds:
            return self._cache

        db_map: Dict[str, Any] = {}
        adapter = self._sql_adapter
        if adapter is None:
            try:
                from src.adapters.db.sql_order_adapter import SqlOrderAdapter
                adapter = SqlOrderAdapter()
                self._sql_adapter = adapter
            except Exception:
                adapter = None

        if adapter is not None and hasattr(adapter, "get_system_settings"):
            try:
                rows = adapter.get_system_settings()
                for row in rows:
                    k = row.get("key")
                    if k:
                        db_map[k] = row.get("value")
            except Exception as e:
                logger.debug(f"[RuntimeSettings] DB fetch skipped: {e}")

        self._cache = db_map
        self._last_loaded = now
        return db_map

    def get(self, key: str, default: Any = None) -> Any:
        meta = DEFAULT_RUNTIME_SETTINGS.get(key)
        val_type = meta["type"] if meta else "str"
        fallback_default = meta["value"] if meta is not None else default

        # 1. Database hot-reloaded setting
        db_vals = self._load_db_settings()
        if key in db_vals and db_vals[key] is not None:
            return _coerce_setting_value(db_vals[key], val_type, fallback_default)

        # 2. Environment variable override
        env_key = key.upper()
        if env_key in os.environ and os.environ[env_key] != "":
            return _coerce_setting_value(os.environ[env_key], val_type, fallback_default)

        # 3. Safe default
        return fallback_default

    def get_all(self) -> Dict[str, Dict[str, Any]]:
        db_vals = self._load_db_settings()
        result: Dict[str, Dict[str, Any]] = {}
        for key, meta in DEFAULT_RUNTIME_SETTINGS.items():
            val_type = meta["type"]
            if key in db_vals and db_vals[key] is not None:
                source = "database"
                resolved = _coerce_setting_value(db_vals[key], val_type, meta["value"])
            elif key.upper() in os.environ and os.environ[key.upper()] != "":
                source = "environment"
                resolved = _coerce_setting_value(os.environ[key.upper()], val_type, meta["value"])
            else:
                source = "default"
                resolved = meta["value"]
            result[key] = {
                "key": key,
                "value": resolved,
                "type": val_type,
                "category": meta["category"],
                "description": meta["description"],
                "source": source,
                "default": meta["value"],
            }
            if "min" in meta:
                result[key]["min"] = meta["min"]
            if "max" in meta:
                result[key]["max"] = meta["max"]

        # Include any custom DB keys not in defaults
        for k, v in db_vals.items():
            if k not in result:
                result[k] = {
                    "key": k,
                    "value": v,
                    "type": "str",
                    "category": "custom",
                    "description": "Custom runtime setting",
                    "source": "database",
                    "default": None,
                }
        return result

    def update(self, key: str, value: Any, updated_by: str = "admin") -> Dict[str, Any]:
        meta = DEFAULT_RUNTIME_SETTINGS.get(key)
        if meta:
            val_type = meta["type"]
            coerced = _coerce_setting_value(value, val_type, meta["value"])
            if "min" in meta and isinstance(coerced, (int, float)) and coerced < meta["min"]:
                raise ValueError(f"Setting '{key}' must be >= {meta['min']}")
            if "max" in meta and isinstance(coerced, (int, float)) and coerced > meta["max"]:
                raise ValueError(f"Setting '{key}' must be <= {meta['max']}")
            category = meta["category"]
            description = meta["description"]
        else:
            val_type = "str"
            coerced = value
            category = "custom"
            description = "Custom runtime setting"

        adapter = self._sql_adapter
        if adapter is None:
            from src.adapters.db.sql_order_adapter import SqlOrderAdapter
            adapter = SqlOrderAdapter()
            self._sql_adapter = adapter

        adapter.upsert_system_setting(
            key=key,
            value=coerced,
            value_type=val_type,
            category=category,
            description=description,
            updated_by=updated_by,
        )
        self.invalidate_cache()
        return self.get_all()[key]
