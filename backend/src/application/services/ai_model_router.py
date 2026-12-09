"""
Smart AI Model Router with Hot-Reloadable Ladder & Cooldown Circuit Breaker.

Capabilities:
1. Reads `ai_model_ladder` dynamically from RuntimeSettingsService (zero-redeploy swaps).
2. Places any model that returns HTTP 429, 503, 404, or ReadTimeout into a thread-safe
   in-memory cooldown (default 5 minutes) so subsequent calls route straight to the next
   healthy model instead of burning latency on rate-limited endpoints.
3. Builds provider-safe HTTP headers (`x-goog-api-key`) so API keys are NEVER placed in
   request URL query strings or printed by `httpx` INFO loggers in Cloud Run logs.
"""

import logging
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_MODEL_LADDER: List[str] = [
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
]

DEFAULT_COOLDOWN_SECONDS = 300.0  # 5-minute circuit breaker on 429/503/404


class AIModelRouter:
    """Thread-safe model ladder with automatic failover and per-model cooldown."""

    def __init__(self, cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS):
        self._lock = threading.Lock()
        self._cooldown_until: Dict[str, float] = {}
        self._cooldown_seconds = cooldown_seconds

    def get_configured_ladder(self) -> List[str]:
        """Reads live `ai_model_ladder` from RuntimeSettingsService with safe fallback."""
        try:
            from src.application.services.runtime_settings_service import RuntimeSettingsService
            rt = RuntimeSettingsService.get_instance()
            configured = rt.get("ai_model_ladder", DEFAULT_MODEL_LADDER)
            if isinstance(configured, list):
                cleaned = [str(m).strip() for m in configured if isinstance(m, str) and m.strip()]
                if cleaned:
                    return cleaned
        except Exception:
            pass
        return list(DEFAULT_MODEL_LADDER)

    def get_ordered_models(self, override_ladder: Optional[List[str]] = None) -> List[str]:
        """
        Returns models ordered with healthy (non-cooled-down) models first,
        followed by any cooled-down models as a last-resort emergency tail.
        """
        ladder = list(override_ladder) if override_ladder else self.get_configured_ladder()
        now = time.monotonic()
        healthy: List[str] = []
        cooling: List[str] = []
        with self._lock:
            for model in ladder:
                until = self._cooldown_until.get(model, 0.0)
                if until > now:
                    cooling.append(model)
                else:
                    if model in self._cooldown_until:
                        del self._cooldown_until[model]
                    healthy.append(model)
        return healthy + cooling

    def record_failure(
        self,
        model_name: str,
        status_code: Optional[int] = None,
        reason: str = "",
        cooldown_seconds: Optional[float] = None,
    ) -> None:
        """
        Marks a model as temporarily unhealthy on 429 / 503 / 404 / timeout so
        immediate follow-up calls route straight to the next healthy model.
        """
        if status_code not in (429, 503, 500, 404, None):
            return
        dur = float(cooldown_seconds if cooldown_seconds is not None else self._cooldown_seconds)
        if status_code == 404:
            dur = max(dur, 1800.0)  # Deprecated/missing model: 30-min cooldown
        with self._lock:
            self._cooldown_until[model_name] = time.monotonic() + dur
        logger.warning(
            f"[AIModelFailover] Cooling down `{model_name}` for {int(dur)}s "
            f"(status={status_code or 'timeout'}{f', reason={reason[:80]}' if reason else ''})."
        )

    def record_success(self, model_name: str) -> None:
        """Clears any stale cooldown when a model succeeds."""
        with self._lock:
            self._cooldown_until.pop(model_name, None)

    def reset(self) -> None:
        """Resets all cooldowns (primarily for isolated unit testing)."""
        with self._lock:
            self._cooldown_until.clear()

    @staticmethod
    def build_gemini_request(
        model_name: str,
        api_key: str,
        base_body: Dict[str, Any],
    ) -> tuple[str, Dict[str, str], Dict[str, Any]]:
        """
        Constructs (url_without_key, headers_with_x_goog_api_key, model_body) so
        the Gemini API key NEVER appears in URL query parameters or HTTP client logs.
        """
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        body = dict(base_body)
        gen_cfg = dict(base_body.get("generationConfig") or {})
        if model_name.startswith("gemini-3"):
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        elif model_name.startswith("gemini-2.5"):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        body["generationConfig"] = gen_cfg
        return url, headers, body


GLOBAL_AI_MODEL_ROUTER = AIModelRouter()
