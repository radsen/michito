"""
Token-Bucket Rate Limiter and Circuit Breaker for External Government Registries.
Protects upstream APIs (DGCP 🇩🇴, SECOP II 🇨🇴, SERCOP 🇪🇨) from rate-limit exhaustion (HTTP 429),
enforces throughput constraints, and enables graceful local Lakehouse cache fallback.
"""

import time
import threading
from typing import Optional, Callable, Any, Dict
from dataclasses import dataclass


class CircuitBreakerOpenException(Exception):
    """Raised when an external API circuit breaker is tripped (OPEN state)."""
    pass


class TokenBucketRateLimiter:
    """
    Thread-safe Token Bucket Rate Limiter.
    Enforces a strict sustained rate (tokens_per_second) with burst capacity.
    Example: For DGCP (60 req/min limit), rate=0.9 req/sec ensures max 54 req/min.
    """

    def __init__(self, rate: float = 1.0, capacity: float = 5.0):
        self.rate = float(rate)  # Tokens added per second
        self.capacity = float(capacity)  # Max burst tokens
        self.tokens = float(capacity)
        self.last_refill = time.time()
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0, timeout: Optional[float] = 5.0) -> bool:
        """
        Attempts to acquire tokens. Sleeps if necessary up to timeout seconds.
        Returns True if acquired, False if timed out.
        """
        start = time.time()
        with self._lock:
            while True:
                now = time.time()
                elapsed = now - self.last_refill
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                self.last_refill = now

                if self.tokens >= tokens:
                    self.tokens -= tokens
                    return True

                needed = tokens - self.tokens
                wait_time = needed / self.rate
                if timeout is not None and (time.time() - start + wait_time) > timeout:
                    return False

                time.sleep(min(wait_time, 0.2))


class CircuitBreaker:
    """
    Circuit Breaker pattern for external API calls.
    States:
      - CLOSED: Normal operation, calls pass through.
      - OPEN: Failures exceeded threshold, calls are rejected immediately to trigger local cache fallback.
      - HALF_OPEN: Recovery testing window after cooldown period.
    """

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"

    def __init__(
        self,
        name: str = "default",
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.state = self.CLOSED
        self.failure_count = 0
        self.last_failure_time = 0.0
        self._lock = threading.Lock()

    def can_execute(self) -> bool:
        """Returns True if a request can proceed, False if circuit is OPEN."""
        with self._lock:
            if self.state == self.CLOSED:
                return True
            now = time.time()
            if self.state == self.OPEN:
                if (now - self.last_failure_time) >= self.cooldown_seconds:
                    self.state = self.HALF_OPEN
                    return True
                return False
            # HALF_OPEN: allow trial request
            return True

    def record_success(self):
        """Resets the circuit breaker to CLOSED on successful response."""
        with self._lock:
            self.failure_count = 0
            self.state = self.CLOSED

    def record_failure(self, is_rate_limit: bool = False):
        """
        Increments failure count. Tripping is immediate on HTTP 429 (Too Many Requests),
        or when failure_threshold is reached for network timeouts/5xx errors.
        """
        with self._lock:
            self.last_failure_time = time.time()
            if is_rate_limit:
                # Immediate trip on 429 rate limit to avoid IP banning
                self.failure_count = self.failure_threshold
                self.state = self.OPEN
                print(f"[CircuitBreaker:{self.name}] Rate limit (429) hit! Tripping circuit to OPEN for {self.cooldown_seconds}s.")
            else:
                self.failure_count += 1
                if self.failure_count >= self.failure_threshold:
                    self.state = self.OPEN
                    print(f"[CircuitBreaker:{self.name}] Failures exceeded ({self.failure_count}). Tripping circuit to OPEN for {self.cooldown_seconds}s.")


# Global singleton registries for adapters
RATE_LIMITERS: Dict[str, TokenBucketRateLimiter] = {
    "dgcp_dr": TokenBucketRateLimiter(rate=0.9, capacity=3.0),   # 0.9 req/sec <= 54 req/min (under 60 cap)
    "secop_co": TokenBucketRateLimiter(rate=5.0, capacity=10.0), # 5 req/sec
    "supercias_ec": TokenBucketRateLimiter(rate=3.0, capacity=6.0),
}

CIRCUIT_BREAKERS: Dict[str, CircuitBreaker] = {
    "dgcp_dr": CircuitBreaker(name="dgcp_dr", failure_threshold=3, cooldown_seconds=30.0),
    "secop_co": CircuitBreaker(name="secop_co", failure_threshold=3, cooldown_seconds=20.0),
    "supercias_ec": CircuitBreaker(name="supercias_ec", failure_threshold=3, cooldown_seconds=20.0),
}
