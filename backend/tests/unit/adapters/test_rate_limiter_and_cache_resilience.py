"""
Unit Tests for Rate Limiter, Circuit Breaker, and Cache Pre-Warming Resilience.
Verifies:
1. TokenBucketRateLimiter capacity, consumption, and timeout.
2. CircuitBreaker failure threshold, immediate 429 trip, cooldown, and recovery.
3. DgcpDrAdapter and SecopHarvesterAdapter live protection when circuit is OPEN.
4. Pre-warming CLI engine idempotent execution.
"""

import time
from unittest.mock import MagicMock, patch
import pytest

from src.adapters.harvesters.rate_limiter import (
    TokenBucketRateLimiter,
    CircuitBreaker,
    CIRCUIT_BREAKERS,
    RATE_LIMITERS,
)
from src.adapters.registries.dominican_republic.dgcp_dr_adapter import DgcpDrAdapter
from src.adapters.registries.colombia.secop_harvester_adapter import SecopHarvesterAdapter


def test_token_bucket_rate_limiter():
    # 2 tokens capacity, 10 tokens/sec refill
    limiter = TokenBucketRateLimiter(rate=10.0, capacity=2.0)

    # 1. Acquire initial capacity
    assert limiter.acquire(1.0, timeout=0.1) is True
    assert limiter.acquire(1.0, timeout=0.1) is True

    # 2. Bucket is now empty, immediate acquire with timeout=0 should fail
    assert limiter.acquire(1.0, timeout=0.01) is False

    # 3. Wait 0.15s, should refill ~1.5 tokens
    time.sleep(0.15)
    assert limiter.acquire(1.0, timeout=0.1) is True


def test_circuit_breaker_transitions():
    cb = CircuitBreaker(name="test_cb", failure_threshold=3, cooldown_seconds=0.2)

    # Initial state: CLOSED
    assert cb.can_execute() is True
    assert cb.state == CircuitBreaker.CLOSED

    # Failure 1 and 2
    cb.record_failure(is_rate_limit=False)
    assert cb.state == CircuitBreaker.CLOSED
    cb.record_failure(is_rate_limit=False)
    assert cb.state == CircuitBreaker.CLOSED

    # Failure 3 -> Trips to OPEN
    cb.record_failure(is_rate_limit=False)
    assert cb.state == CircuitBreaker.OPEN
    assert cb.can_execute() is False

    # Wait for cooldown (0.2s)
    time.sleep(0.25)

    # In HALF_OPEN, trial request allowed
    assert cb.can_execute() is True
    assert cb.state == CircuitBreaker.HALF_OPEN

    # On success -> resets to CLOSED
    cb.record_success()
    assert cb.state == CircuitBreaker.CLOSED
    assert cb.failure_count == 0


def test_circuit_breaker_immediate_429_trip():
    cb = CircuitBreaker(name="test_429_cb", failure_threshold=5, cooldown_seconds=1.0)
    assert cb.can_execute() is True

    # Single HTTP 429 should immediately trip circuit
    cb.record_failure(is_rate_limit=True)
    assert cb.state == CircuitBreaker.OPEN
    assert cb.can_execute() is False


def test_dgcp_adapter_circuit_breaker_protection():
    adapter = DgcpDrAdapter(timeout=5)
    cb = CIRCUIT_BREAKERS["dgcp_dr"]

    # Force trip circuit breaker
    cb.record_failure(is_rate_limit=True)
    assert cb.can_execute() is False

    # Live call should be intercepted without network attempt
    with patch("urllib.request.urlopen") as mock_urlopen:
        res = adapter._query_api("contratos", {"page": "1"})
        assert res == {}
        # urlopen was never called
        mock_urlopen.assert_not_called()

    # Reset circuit breaker
    cb.record_success()


def test_secop_adapter_circuit_breaker_protection():
    adapter = SecopHarvesterAdapter(timeout=5)
    cb = CIRCUIT_BREAKERS["secop_co"]

    # Force trip circuit breaker
    cb.record_failure(is_rate_limit=True)
    assert cb.can_execute() is False

    # Live call should be intercepted without network attempt
    with patch("urllib.request.urlopen") as mock_urlopen:
        res = adapter._execute_soda_request({"$limit": "10"})
        assert res == []
        mock_urlopen.assert_not_called()

    # Reset circuit breaker
    cb.record_success()


def test_prewarm_cache_execution():
    from scripts.prewarm_registry_cache import prewarm_cache

    mock_harvester = MagicMock()
    mock_harvester.fetch_candidates.return_value = [
        {
            "company_name": "Prewarmed Tech SAS",
            "nit": "900999888-1",
            "city": "Medellín",
            "department": "Antioquia",
            "email": "ventas@prewarmed.co",
            "phone": "+57 311 999 8888",
            "website": "https://prewarmed.co",
            "ciiu_code": "6201",
            "decision_maker_name": "Andres Prewarm",
            "decision_maker_title": "Gerente General",
        }
    ]

    with patch("scripts.prewarm_registry_cache.SecopHarvesterAdapter", return_value=mock_harvester):
        res = prewarm_cache(
            country="CO",
            cities=["Medellín"],
            limit_per_city=5,
            max_audit_workers=2,
            offset=150,
        )

        assert res["country"] == "CO"
        assert res["total_discovered"] == 1
        assert res["total_persisted"] >= 1
        assert res["cursor_offset"] == 150
        _, call_kwargs = mock_harvester.fetch_candidates.call_args
        assert call_kwargs["offset"] == 150


def test_prewarm_cache_do_rotates_start_page_across_cities():
    from scripts.prewarm_registry_cache import prewarm_cache

    mock_harvester = MagicMock()
    mock_harvester.fetch_candidates.return_value = []

    with patch("scripts.prewarm_registry_cache.DgcpDrAdapter", return_value=mock_harvester):
        res = prewarm_cache(
            country="DO",
            cities=["Santo Domingo", "Santiago de los Caballeros"],
            limit_per_city=10,
            max_audit_workers=2,
            start_page=4,
        )

        assert res["country"] == "DO"
        assert res["cursor_start_page"] == 4
        assert mock_harvester.fetch_candidates.call_count == 2
        pages = [call.kwargs["start_page"] for call in mock_harvester.fetch_candidates.call_args_list]
        assert pages == [4, 5]


def test_secondary_registry_adapters_never_leak_offline_catalog_without_fallback_flag(monkeypatch):
    from src.adapters.registries.ecuador.supercias_ecuador_adapter import SuperciasEcuadorAdapter
    from src.adapters.registries.dominican_republic.dgii_rnc_adapter import DgiiRncAdapter
    from src.adapters.registries.colombia.supersociedades_soda_adapter import SupersociedadesSodaAdapter

    monkeypatch.setenv("ALLOW_STATUTORY_FALLBACK", "false")

    ec = SuperciasEcuadorAdapter(use_live_api=False)
    do = DgiiRncAdapter(use_live_api=False)
    co = SupersociedadesSodaAdapter(use_live_api=False)

    assert ec.fetch_candidates(city="Quito", limit=10) == []
    assert do.fetch_candidates(city="Santo Domingo", limit=10) == []
    assert co.fetch_candidates(city="Medellín", limit=10) == []
