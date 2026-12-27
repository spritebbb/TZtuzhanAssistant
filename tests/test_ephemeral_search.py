"""Temporary search must leave no process-wide query, result or diagnostic."""
import asyncio
from unittest.mock import Mock

import pytest

from backend.core import search, turn_context_gather as gather
from backend.core.current_user import ephemeral_turn


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(search.config, "search_enabled", True)
    monkeypatch.setattr(search, "_resolve_settings", lambda: {
        "base_url": "https://example.org", "api_mode": "tools", "api_key": "test",
    })
    monkeypatch.setattr(search, "_search_cache", search._search_cache.copy())
    search._search_cache.clear()
    monkeypatch.setattr(search, "web_search_last_error", "previous")
    monkeypatch.setattr(search, "logger", Mock())
    stub = Mock(return_value=([dict(title="ok", snippet="test", url="https://example.org/")], ""))
    monkeypatch.setattr(search, "_search_tools", stub)
    return stub


@pytest.mark.asyncio
async def test_both_outcomes_avoid_shared_state(provider):
    for error in (False, True):
        query = f"synthetic-private-{error}"
        if error:
            provider.return_value = [], query
        result, failure = await gather.gather_search(query, mock=False, needs_search=True, ephemeral=True)
        assert failure is None
        assert bool(result["hits"]) == (not error)
        assert query not in str(result["report"].get("reason"))
        assert search._cache_get(query) is None
        assert search.last_error() == "previous"
        assert not ephemeral_turn.get()
        search.logger.warning.assert_not_called()
    assert provider.call_count == 2


@pytest.mark.asyncio
async def test_cache_bypass_and_context_isolation(provider):
    query = "synthetic-shared"
    initial = search.web_search(query)
    assert initial
    provider.return_value = [], "private-response"
    private, ordinary = await asyncio.gather(
        gather.gather_search(query, mock=False, needs_search=True, ephemeral=True),
        gather.gather_search(query, mock=False, needs_search=True),
    )
    assert not private[0]["hits"] and ordinary[0]["hits"]
    assert provider.call_count == 2
    assert search.web_search(query)[0]["cache_hit"]
    assert search.last_error() == ""


def test_private_early_returns_and_refresh(provider):
    token = ephemeral_turn.set(True)
    try:
        assert not search.web_search(" ")
        assert search.web_search("fresh", force_refresh=True)
        assert not search._cache_get("fresh")
        assert search.last_error() != "previous"
    finally:
        ephemeral_turn.reset(token)
    assert search.last_error() == "previous"
