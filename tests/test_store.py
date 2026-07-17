"""Tests for MemoryStore — validation and construction (no relay needed)."""

import json
from dataclasses import dataclass, field

import pytest

from sense_memory.store import MemoryStore
from sense_memory.types import D_TAG_PREFIX, JOURNAL_D_TAG_PREFIX, MAX_QUERY_RESULTS


class FakeIdentity:
    """Minimal identity stub for testing store construction."""
    public_key_hex = "a" * 64
    private_key_hex = "b" * 64


def test_store_creation():
    store = MemoryStore(FakeIdentity(), "wss://relay.example.com")
    assert store.pubkey == "a" * 64
    assert store.relay_url == "wss://relay.example.com"


def test_store_multi_relay():
    store = MemoryStore(FakeIdentity(), [
        "wss://relay1.example.com",
        "wss://relay2.example.com",
    ])
    assert store.relay_url == "wss://relay1.example.com"
    assert len(store.relay_urls) == 2


def test_store_rejects_empty_relay():
    with pytest.raises(ValueError, match="wss://"):
        MemoryStore(FakeIdentity(), "")


def test_store_rejects_insecure_relay():
    with pytest.raises(ValueError, match="wss://"):
        MemoryStore(FakeIdentity(), "ws://relay.example.com")


def test_store_rejects_http_relay():
    with pytest.raises(ValueError, match="wss://"):
        MemoryStore(FakeIdentity(), "http://relay.example.com")


def test_store_rejects_empty_list():
    with pytest.raises(ValueError, match="non-empty"):
        MemoryStore(FakeIdentity(), [])


def test_d_tag_prefix():
    assert D_TAG_PREFIX == "sense-memory/"
    assert f"{D_TAG_PREFIX}user_tz" == "sense-memory/user_tz"


def test_journal_d_tag_prefix():
    assert JOURNAL_D_TAG_PREFIX == "sense-journal/"


# --- recent() ordering and journal-starvation regression tests ---
#
# recent() used to over-fetch by a fixed +50 and rely on relay stream
# order. Because KV memories share kind 30078 with journal entries, a
# burst of KV writes could consume the whole fetch window (returning no
# journal entries), and a relay streaming oldest-first would return the
# OLDEST entries instead of the newest. These tests pin the fixed
# behavior: full-window fetch, client-side filter, local sort.


@dataclass
class FakeEvent:
    """Minimal stand-in for a relay event."""
    content: str
    created_at: int
    tags: list = field(default_factory=list)


def _journal_event(ts: int) -> FakeEvent:
    payload = json.dumps({
        "type": "sense-memory:journal",
        "content": f"journal entry at {ts}",
        "ts": ts,
    })
    return FakeEvent(
        content=payload,
        created_at=ts,
        tags=[["d", f"{JOURNAL_D_TAG_PREFIX}{ts}"]],
    )


def _kv_event(ts: int, key: str = "some_key") -> FakeEvent:
    payload = json.dumps({
        "type": "sense-memory:kv",
        "key": key,
        "value": f"value at {ts}",
        "ts": ts,
    })
    return FakeEvent(
        content=payload,
        created_at=ts,
        tags=[["d", f"{D_TAG_PREFIX}{key}"]],
    )


def _make_store_with_events(events, captured_filters=None):
    """Build a store whose relay query returns the given events verbatim.

    Content is plaintext JSON, so decryption is bypassed to test
    recent()'s filtering/ordering logic in isolation.
    """
    store = MemoryStore(FakeIdentity(), "wss://relay.example.com")

    async def fake_query(filters):
        if captured_filters is not None:
            captured_filters.append(filters)
        return list(events)

    store._query = fake_query
    store._decrypt_content = json.loads
    return store


async def test_recent_returns_journal_despite_many_newer_kv_events():
    # 70 KV memories, all NEWER than the journal entries. With the old
    # limit+50 over-fetch, a relay's newest-first window would contain
    # only KV events and recent() returned [] despite entries existing.
    journal_ts = [1000, 1001, 1002]
    events = [_kv_event(2000 + i, key=f"k{i}") for i in range(70)]
    events += [_journal_event(ts) for ts in journal_ts]

    # Relay streams newest-first: KV events precede the journal entries.
    events.sort(key=lambda e: e.created_at, reverse=True)

    store = _make_store_with_events(events)
    entries = await store.recent(limit=20)

    assert len(entries) == 3
    assert [e.created_at for e in entries] == [1002, 1001, 1000]


async def test_recent_sorts_newest_first_when_relay_streams_oldest_first():
    # Relay streams oldest-first (NIP-01 guarantees no intra-response
    # ordering). recent() must still return newest-first.
    mixed = [
        _journal_event(100),
        _kv_event(150),
        _journal_event(200),
        _kv_event(250),
        _journal_event(300),
        _journal_event(400),
    ]  # already oldest-first

    store = _make_store_with_events(mixed)
    entries = await store.recent(limit=20)

    assert [e.created_at for e in entries] == [400, 300, 200, 100]
    assert entries[0].content == "journal entry at 400"


async def test_recent_truncates_to_limit_keeping_newest():
    # With more journal entries than limit, the NEWEST ones must be
    # kept — under the old code an oldest-first stream kept the oldest.
    events = [_journal_event(ts) for ts in range(1, 11)]  # oldest-first
    store = _make_store_with_events(events)

    entries = await store.recent(limit=3)

    assert [e.created_at for e in entries] == [10, 9, 8]


async def test_recent_queries_full_window_not_small_overfetch():
    captured = []
    store = _make_store_with_events([_journal_event(1)], captured_filters=captured)

    await store.recent(limit=20)

    assert len(captured) == 1
    assert captured[0]["limit"] == MAX_QUERY_RESULTS


async def test_recent_ignores_malformed_and_foreign_events():
    events = [
        _journal_event(500),
        # journal d-tag but garbage content — must be skipped, not fatal
        FakeEvent(content="not json", created_at=600,
                  tags=[["d", f"{JOURNAL_D_TAG_PREFIX}600"]]),
        # no d-tag at all
        FakeEvent(content="{}", created_at=700, tags=[]),
        _journal_event(800),
    ]
    store = _make_store_with_events(events)

    entries = await store.recent(limit=20)

    assert [e.created_at for e in entries] == [800, 500]
