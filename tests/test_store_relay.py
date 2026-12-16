"""Tests for MemoryStore against a fake in-memory relay.

Covers opaque d-tags, legacy d-tag migration, publish and query failure
handling, repr, and the NIP-44 size check.
"""

import json

import pytest
from nostrkey import Identity
from nostrkey.crypto import encrypt
from nostrkey.events import UnsignedEvent, sign_event

import sense_memory.store as store_module
from sense_memory import MemoryStore, PersonaMemory
from sense_memory.types import (
    D_TAG_PREFIX,
    KIND_APP_DATA,
    KIND_DELETION,
    OPAQUE_D_TAG_PREFIX,
    opaque_d_tag,
)

RELAY = "wss://relay.example.com"
RELAY_2 = "wss://relay2.example.com"


def _d(event) -> str:
    return next(t[1] for t in event.tags if t[0] == "d")


class FakeRelay:
    """In-memory relay state for one URL."""

    def __init__(self, accept=True, down=False):
        self.accept = accept
        self.down = down
        self.events = {}  # d-tag -> event
        self.published = []
        self.queries = []

    def publish(self, event) -> bool:
        self.published.append(event)
        if not self.accept:
            return False
        if event.kind == KIND_DELETION:
            for tag in event.tags:
                if tag[0] == "a":
                    self.events.pop(tag[1].split(":", 2)[2], None)
        else:
            self.events[_d(event)] = event
        return True

    def query(self, filters: dict) -> list:
        self.queries.append(filters)
        events = [
            e for e in self.events.values()
            if e.kind in filters["kinds"]
            and e.pubkey in filters["authors"]
            and ("#d" not in filters or _d(e) in filters["#d"])
        ]
        return events[: filters.get("limit", len(events))]


@pytest.fixture
def relays(monkeypatch):
    """Replace RelayClient with a client backed by FakeRelay instances."""
    state = {RELAY: FakeRelay()}

    class FakeRelayClient:
        def __init__(self, url):
            self.relay = state[url]

        async def __aenter__(self):
            if self.relay.down:
                raise ConnectionError("relay down")
            return self

        async def __aexit__(self, *exc):
            pass

        async def publish(self, event) -> bool:
            return self.relay.publish(event)

        async def subscribe(self, filters):
            for event in self.relay.query(filters[0]):
                yield event

    monkeypatch.setattr(store_module, "RelayClient", FakeRelayClient)
    return state


@pytest.fixture
def me():
    return Identity.generate()


def _legacy_event(me, key, value, created_at=None):
    """Sign a pre-0.3.4 event: the key is in the d-tag in cleartext."""
    payload = json.dumps({"type": "sense-memory:kv", "key": key, "value": value, "ts": 1.0})
    unsigned = UnsignedEvent(
        kind=KIND_APP_DATA,
        content=encrypt(me.private_key_hex, me.public_key_hex, payload),
        tags=[["d", f"{D_TAG_PREFIX}{key}"]],
    )
    if created_at is not None:
        unsigned.created_at = created_at
    return sign_event(me.private_key_hex, unsigned)


# --- Opaque d-tags ---


def test_opaque_d_tag_is_keyed_and_deterministic(me):
    tag = opaque_d_tag(me.private_key_hex, "kv/user_timezone")
    assert tag.startswith(OPAQUE_D_TAG_PREFIX)
    digest = tag[len(OPAQUE_D_TAG_PREFIX):]
    assert len(digest) == 64 and int(digest, 16) >= 0
    assert tag == opaque_d_tag(me.private_key_hex, "kv/user_timezone")
    assert tag != opaque_d_tag(me.private_key_hex, "kv/other")
    assert tag != opaque_d_tag(Identity.generate().private_key_hex, "kv/user_timezone")


async def test_remember_does_not_leak_key_in_tags(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("user_timezone", "America/Vancouver")

    (event,) = relays[RELAY].published
    assert "user_timezone" not in json.dumps(event.to_dict())
    assert event.tags == [["d", opaque_d_tag(me.private_key_hex, "kv/user_timezone")]]


async def test_remember_recall_roundtrip(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("k", "v1")
    await store.remember("k", "v2")

    assert (await store.recall("k")).value == "v2"
    assert await store.recall("missing") is None


def _sent_to_relay(relay) -> str:
    """Everything the relay saw: query filters and published events."""
    return json.dumps(relay.queries) + json.dumps([e.to_dict() for e in relay.published])


async def test_recall_and_forget_do_not_send_key_name(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("user_timezone", "America/Vancouver")
    assert (await store.recall("user_timezone")).value == "America/Vancouver"
    await store.forget("user_timezone")

    assert "user_timezone" not in _sent_to_relay(relays[RELAY])
    assert await store.recall("user_timezone") is None


async def test_legacy_lookup_stops_once_none_exist(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("k", "v")
    await store.recall("k")
    relays[RELAY].queries.clear()

    await store.recall("k")
    assert all("#d" in q for q in relays[RELAY].queries)


async def test_legacy_entry_found_without_sending_key_name(relays, me):
    legacy = _legacy_event(me, "old_key", "old")
    relays[RELAY].events[_d(legacy)] = legacy
    store = MemoryStore(me, RELAY)

    assert (await store.recall("old_key")).value == "old"
    assert "old_key" not in json.dumps(relays[RELAY].queries)


def test_persona_memory_opaque_d_tag(me):
    m = PersonaMemory(domain="people", facet="facts", key="ada-prefers-tea", value="tea")
    tag = m.opaque_d_tag(me.private_key_hex)
    assert tag == opaque_d_tag(me.private_key_hex, "persona/people/facts/ada-prefers-tea")
    for word in ("people", "facts", "ada"):
        assert word not in tag


# --- Legacy cleartext d-tags ---


async def test_recall_finds_legacy_entry(relays, me):
    relays[RELAY].publish(_legacy_event(me, "old", "legacy value"))
    store = MemoryStore(me, RELAY)

    assert (await store.recall("old")).value == "legacy value"


async def test_recall_newest_wins_across_forms(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("k", "opaque value")
    newer = relays[RELAY].published[0].created_at + 100
    relays[RELAY].publish(_legacy_event(me, "k", "newer legacy", created_at=newer))
    assert (await store.recall("k")).value == "newer legacy"

    older = newer - 200
    relays[RELAY].publish(_legacy_event(me, "k", "older legacy", created_at=older))
    assert (await store.recall("k")).value == "opaque value"


async def test_recall_all_merges_forms_newest_wins(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("a", "new a")
    older = relays[RELAY].published[0].created_at - 100
    relays[RELAY].publish(_legacy_event(me, "a", "old a", created_at=older))
    relays[RELAY].publish(_legacy_event(me, "b", "old b"))

    memories = {m.key: m.value for m in await store.recall_all()}
    assert memories == {"a": "new a", "b": "old b"}
    assert len(await store.recall_all()) == 2


async def test_forget_removes_both_forms(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("k", "v")
    relays[RELAY].publish(_legacy_event(me, "k", "legacy"))
    assert len(relays[RELAY].events) == 2

    await store.forget("k")

    assert relays[RELAY].events == {}
    assert await store.recall("k") is None


async def test_migrate_rewrites_legacy_entries(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("current", "already opaque")
    relays[RELAY].publish(_legacy_event(me, "old1", "one"))
    relays[RELAY].publish(_legacy_event(me, "old2", "two"))

    assert await store.migrate() == 2

    assert all(d.startswith(OPAQUE_D_TAG_PREFIX) for d in relays[RELAY].events)
    memories = {m.key: m.value for m in await store.recall_all()}
    assert memories == {"current": "already opaque", "old1": "one", "old2": "two"}
    assert await store.migrate() == 0


async def test_migrate_keeps_newer_opaque_value(relays, me):
    store = MemoryStore(me, RELAY)
    await store.remember("k", "new")
    older = relays[RELAY].published[0].created_at - 100
    relays[RELAY].publish(_legacy_event(me, "k", "stale", created_at=older))

    assert await store.migrate() == 1

    assert list(relays[RELAY].events) == [opaque_d_tag(me.private_key_hex, "kv/k")]
    assert (await store.recall("k")).value == "new"


# --- Publish results ---


async def test_remember_raises_when_relay_rejects(relays, me):
    relays[RELAY].accept = False
    store = MemoryStore(me, RELAY)

    with pytest.raises(ConnectionError, match="relay.example.com"):
        await store.remember("k", "v")


async def test_remember_succeeds_when_one_relay_accepts(relays, me):
    relays[RELAY].accept = False
    relays[RELAY_2] = FakeRelay()
    store = MemoryStore(me, [RELAY, RELAY_2])

    await store.remember("k", "v")

    assert len(relays[RELAY_2].events) == 1


# --- Query failures ---


async def test_recall_raises_when_all_relays_fail(relays, me):
    relays[RELAY].down = True
    relays[RELAY_2] = FakeRelay(down=True)
    store = MemoryStore(me, [RELAY, RELAY_2])

    with pytest.raises(ConnectionError, match="relay.example.com"):
        await store.recall("k")
    with pytest.raises(ConnectionError):
        await store.recall_all()
    with pytest.raises(ConnectionError):
        await store.recent()


async def test_recall_empty_from_healthy_relay_is_not_found(relays, me):
    relays[RELAY].down = True
    relays[RELAY_2] = FakeRelay()
    store = MemoryStore(me, [RELAY, RELAY_2])

    assert await store.recall("k") is None
    assert await store.recall_all() == []
    assert await store.recent() == []


# --- repr ---


def test_repr_shows_relays_and_no_secrets(me):
    store = MemoryStore(me, [RELAY, RELAY_2])

    text = repr(store)

    assert RELAY in text and RELAY_2 in text
    assert me.private_key_hex not in text
    assert me.nsec not in text
    assert me.public_key_hex not in text


# --- NIP-44 size limit ---


async def test_remember_rejects_value_over_nip44_limit(relays, me):
    store = MemoryStore(me, RELAY)
    value = "€" * 30000  # 30000 chars, 90000 UTF-8 bytes

    with pytest.raises(ValueError, match="NIP-44"):
        await store.remember("k", value)
    assert relays[RELAY].published == []


async def test_journal_rejects_content_over_nip44_limit(relays, me):
    store = MemoryStore(me, RELAY)

    with pytest.raises(ValueError, match="NIP-44"):
        await store.journal("€" * 30000)
    assert relays[RELAY].published == []


async def test_remember_accepts_multibyte_value_within_limit(relays, me):
    store = MemoryStore(me, RELAY)
    value = "€" * 20000  # 60000 UTF-8 bytes

    await store.remember("k", value)

    assert (await store.recall("k")).value == value
