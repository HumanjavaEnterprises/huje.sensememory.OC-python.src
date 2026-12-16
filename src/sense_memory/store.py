"""MemoryStore: read and write sovereign memories on Nostr relays.

An agent writes encrypted notes to itself on one or more relays.
Key-value memories use NIP-78 replaceable events (write the same key = overwrite).
Journal entries also use NIP-78 with unique d-tags (append-only stream).

All content is NIP-44 encrypted: only the agent's own keypair can read them.
Key-value d-tags are opaque (see types.opaque_d_tag), so the relay does not
see memory key names. It still sees the author pubkey, the event kind, timing
and sizes. Entries written before 0.3.4 used a cleartext d-tag; they are
still read and deleted, and migrate() rewrites them.

Multi-relay support: pass a list of relay URLs. Writes go to all relays
(best-effort fanout). Reads use the first relay that responds.
"""

import asyncio
import json

from nostrkey import Identity
from nostrkey.relay import RelayClient
from nostrkey.crypto import encrypt, decrypt

from .types import (
    Memory,
    JournalEntry,
    KIND_APP_DATA,
    KIND_DELETION,
    D_TAG_PREFIX,
    OPAQUE_D_TAG_PREFIX,
    JOURNAL_D_TAG_PREFIX,
    MAX_PAYLOAD_BYTES,
    MAX_QUERY_RESULTS,
    RELAY_TIMEOUT,
    _validate_key,
    _validate_relay_url,
    opaque_d_tag,
)


class MemoryStore:
    """Sovereign persistence for an AI agent.

    Stores encrypted memories on Nostr relays using the agent's
    own identity. Nobody else can read them.

    Supports multi-relay: pass a list of relay URLs for redundancy.
    Writes fan out to all relays. Reads use the first to respond.
    """

    def __init__(
        self,
        identity: Identity,
        relay_url: str | list[str],
    ) -> None:
        if isinstance(relay_url, str):
            _validate_relay_url(relay_url)
            self._relay_urls = [relay_url]
        elif isinstance(relay_url, list) and len(relay_url) > 0:
            for url in relay_url:
                _validate_relay_url(url)
            self._relay_urls = list(relay_url)
        else:
            raise ValueError("relay_url must be a non-empty string or list of strings")

        self._identity = identity
        # Set once a full listing shows no legacy cleartext d-tags exist.
        self._no_legacy = False

    def __repr__(self) -> str:
        """Redacted repr: never expose identity secrets."""
        return (
            f"MemoryStore(pubkey={self._identity.public_key_hex[:8]}..., "
            f"relay_urls={self._relay_urls!r})"
        )

    @property
    def pubkey(self) -> str:
        """The agent's public key (hex)."""
        return self._identity.public_key_hex

    @property
    def relay_url(self) -> str:
        """The primary relay URL (first in list)."""
        return self._relay_urls[0]

    @property
    def relay_urls(self) -> list[str]:
        """All relay URLs."""
        return list(self._relay_urls)

    # --- Key-value memories (replaceable) ---

    async def remember(self, key: str, value: str) -> str:
        """Store a key-value memory. Overwrites if the key already exists.

        Args:
            key: Memory key (max 256 chars, no slashes, backslashes, null
                bytes or "..").
            value: Memory value (max 65000 chars, and the encoded entry
                must fit the NIP-44 limit of 65535 UTF-8 bytes).

        Returns:
            The event ID of the stored memory.

        Raises:
            ValueError: If the key or value is invalid or too large.
            ConnectionError: If no relay accepted the write.
        """
        memory = Memory(key=key, value=value)
        return await self._publish_kv({
            "type": "sense-memory:kv",
            "key": memory.key,
            "value": memory.value,
            "ts": memory.created_at,
        })

    async def _publish_kv(self, data: dict) -> str:
        """Encrypt a key-value payload and publish it under its opaque d-tag."""
        signed = self._identity.sign_event(
            kind=KIND_APP_DATA,
            content=self._encrypt_content(data),
            tags=[["d", self._kv_d_tag(data["key"])]],
        )
        await self._publish_to_all(signed)
        return signed.id

    async def recall(self, key: str) -> Memory | None:
        """Recall a memory by key.

        Args:
            key: The memory key to look up.

        Returns:
            The Memory if found, None otherwise.

        Raises:
            ConnectionError: If every relay failed to answer.
        """
        _validate_key(key)

        # The opaque entry plus any legacy cleartext one; newest wins.
        events = await self._query({
            "kinds": [KIND_APP_DATA],
            "authors": [self._identity.public_key_hex],
            "#d": [self._kv_d_tag(key)],
        })
        events += await self._legacy_events(key)

        if not events:
            return None

        event = max(events, key=self._newest)
        data = self._decrypt_content(event.content)

        # Verify the decrypted key matches what was queried
        decrypted_key = data.get("key", "")
        if decrypted_key != key:
            raise ValueError(
                f"Decrypted key {decrypted_key!r} does not match queried key {key!r}. "
                f"Event may be corrupted or tampered with."
            )

        return Memory(
            key=data["key"],
            value=data["value"],
            created_at=data.get("ts", event.created_at),
        )

    async def recall_all(self) -> list[Memory]:
        """Recall all stored memories.

        Reads at most 1000 events (MAX_QUERY_RESULTS) from the first relay
        that answers. When a key has both an opaque and a legacy entry, the
        newest wins. Malformed events are skipped.

        Returns:
            List of all Memory objects.

        Raises:
            ConnectionError: If every relay failed to answer.
        """
        return [
            Memory(key=key, value=data["value"], created_at=data.get("ts", event.created_at))
            for key, (event, data) in self._kv_entries(await self._query_all()).items()
        ]

    async def migrate(self) -> int:
        """Rewrite entries that still use the legacy cleartext d-tag.

        Before 0.3.4 the memory key was visible to the relay in the d-tag.
        For each such entry this republishes the newest value under the
        opaque d-tag (unless a newer opaque entry already exists), then
        deletes the legacy event (NIP-09). Safe to run more than once.

        A relay that ignores deletion requests keeps the old event, and a
        relay may have logged the old key names already.

        Returns:
            The number of legacy entries removed.

        Raises:
            ConnectionError: If every relay failed to answer the listing,
                or no relay accepted a write.
        """
        events = await self._query_all()
        current = self._kv_entries(events)
        legacy = self._kv_entries(events, legacy_only=True)

        for key, (event, data) in legacy.items():
            if current[key][0] is event:
                await self._publish_kv(data)
            await self._publish_deletion([f"{D_TAG_PREFIX}{key}"])

        return len(legacy)

    async def _query_all(self) -> list:
        """Fetch all of this agent's kind 30078 events."""
        return await self._query({
            "kinds": [KIND_APP_DATA],
            "authors": [self._identity.public_key_hex],
        })

    async def _legacy_events(self, key: str) -> list:
        """Events stored under the legacy cleartext d-tag for `key`.

        Found by listing this agent's events and matching locally, so the
        key name is never sent to the relay in a query filter. Skipped once
        a full listing has shown that no legacy entries exist.
        """
        if self._no_legacy:
            return []
        events = await self._query_all()
        legacy = [e for e in events if self._is_legacy(e)]
        if not legacy and len(events) < MAX_QUERY_RESULTS:
            self._no_legacy = True
        return [e for e in legacy if self._d_tag(e) == f"{D_TAG_PREFIX}{key}"]

    @staticmethod
    def _is_legacy(event) -> bool:
        """True if the event's d-tag is in the legacy cleartext form."""
        d_tag = MemoryStore._d_tag(event)
        return d_tag.startswith(D_TAG_PREFIX) and not d_tag.startswith(OPAQUE_D_TAG_PREFIX)

    def _kv_entries(self, events: list, legacy_only: bool = False) -> dict[str, tuple]:
        """Map each memory key to its newest (event, decrypted data).

        Covers opaque and legacy d-tags; with legacy_only, legacy ones only.
        """
        entries: dict[str, tuple] = {}
        for event in sorted(events, key=self._newest):
            if not self._d_tag(event).startswith(D_TAG_PREFIX):
                continue
            if legacy_only and not self._is_legacy(event):
                continue

            try:
                data = self._decrypt_content(event.content)
                if data.get("type") == "sense-memory:kv":
                    Memory(key=data["key"], value=data["value"])
                    entries[data["key"]] = (event, data)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # Skip malformed events

        return entries

    async def forget(self, key: str) -> str:
        """Delete a memory by key (NIP-09 deletion event).

        Args:
            key: The memory key to delete.

        Returns:
            The event ID of the deletion event.

        Raises:
            ValueError: If the key is invalid.
            ConnectionError: If no relay accepted the deletion, or the
                lookup for a legacy entry found no relay to answer.
        """
        _validate_key(key)
        # Delete the opaque entry and any legacy cleartext one. The legacy
        # d-tag is named only if such an event exists, so forgetting a key
        # does not tell the relay its name.
        d_tags = [self._kv_d_tag(key)]
        if await self._legacy_events(key):
            d_tags.append(f"{D_TAG_PREFIX}{key}")
        return await self._publish_deletion(d_tags)

    async def _publish_deletion(self, d_tags: list[str]) -> str:
        """Publish one NIP-09 deletion covering the given d-tags."""
        signed = self._identity.sign_event(
            kind=KIND_DELETION,
            content="Forgotten",
            tags=[
                ["a", f"{KIND_APP_DATA}:{self._identity.public_key_hex}:{d_tag}"]
                for d_tag in d_tags
            ],
        )

        await self._publish_to_all(signed)
        return signed.id

    # --- Journal entries (append-only, NIP-78 with unique d-tags) ---

    async def journal(self, content: str) -> str:
        """Write a journal entry. Append-only: cannot be overwritten.

        Uses NIP-78 (kind 30078) with a unique d-tag per entry,
        so each journal entry is its own replaceable event that
        won't collide with other entries.

        Args:
            content: The journal entry text (max 65000 chars).

        Returns:
            The event ID of the journal entry.

        Raises:
            ValueError: If the content is empty or too large.
            ConnectionError: If no relay accepted the write.
        """
        entry = JournalEntry(content=content)

        encrypted = self._encrypt_content({
            "type": "sense-memory:journal",
            "content": entry.content,
            "ts": entry.created_at,
        })

        # Unique d-tag per entry ensures append-only (no overwrite)
        d_tag = f"{JOURNAL_D_TAG_PREFIX}{entry.created_at}"
        signed = self._identity.sign_event(
            kind=KIND_APP_DATA,
            content=encrypted,
            tags=[["d", d_tag]],
        )

        await self._publish_to_all(signed)
        return signed.id

    async def recent(self, limit: int = 20) -> list[JournalEntry]:
        """Recall recent journal entries.

        Args:
            limit: Maximum number of entries to return (default 20). Values
                below 1 are raised to 1 and values above 100 lowered to 100.

        Returns:
            List of JournalEntry objects, newest first.

        Raises:
            ConnectionError: If every relay failed to answer.
        """
        if limit < 1:
            limit = 1
        if limit > 100:
            limit = 100

        # Journal entries share kind 30078 with key-value memories, and a
        # relay only returns the newest N events matching the filter: a
        # small over-fetch can be consumed entirely by KV writes, starving
        # journal entries. Fetch up to the safety cap so all candidate
        # events for this author are considered, then filter client-side.
        events = await self._query({
            "kinds": [KIND_APP_DATA],
            "authors": [self._identity.public_key_hex],
            "limit": MAX_QUERY_RESULTS,
        })

        entries = []
        for event in events:
            # Only include journal events
            if not self._d_tag(event).startswith(JOURNAL_D_TAG_PREFIX):
                continue

            try:
                data = self._decrypt_content(event.content)
                if data.get("type") == "sense-memory:journal":
                    entries.append(JournalEntry(
                        content=data["content"],
                        created_at=data.get("ts", event.created_at),
                    ))
            except (ValueError, KeyError, json.JSONDecodeError):
                continue

        # NIP-01 does not guarantee intra-response ordering: sort locally
        # so "newest first" holds regardless of relay stream order.
        entries.sort(key=lambda e: e.created_at, reverse=True)
        return entries[:limit]

    # --- Relay health check ---

    async def check(self) -> dict[str, bool]:
        """Check connectivity to all configured relays.

        Returns:
            Dict mapping relay URL to reachable (True/False).
        """
        results = {}
        for url in self._relay_urls:
            try:
                async def _ping():
                    async with RelayClient(url) as relay:
                        # Simple subscribe with impossible filter to test connectivity
                        async for _ in relay.subscribe([{
                            "kinds": [KIND_APP_DATA],
                            "authors": ["0" * 64],
                            "limit": 1,
                        }]):
                            break
                await asyncio.wait_for(_ping(), timeout=5)
                results[url] = True
            except Exception:
                results[url] = False
        return results

    # --- Internal helpers ---

    async def _publish_to_all(self, signed) -> None:
        """Fan out a signed event to all configured relays.

        Best-effort: continues even if some relays fail. A relay that
        answers the write with a rejection counts as failed.

        Raises:
            ConnectionError: If no relay accepted the event.
        """
        failed = []
        for url in self._relay_urls:
            try:
                async def _pub():
                    async with RelayClient(url) as relay:
                        return await relay.publish(signed)
                if not await asyncio.wait_for(_pub(), timeout=RELAY_TIMEOUT):
                    failed.append(url)
            except Exception:
                failed.append(url)

        if len(failed) == len(self._relay_urls):
            raise ConnectionError(
                f"Failed to publish to all relays: {', '.join(failed)}"
            )

    async def _query(self, filters: dict) -> list:
        """Query relays with a safety cap on results.

        Tries each relay in order, returns results from the first
        that responds successfully. An empty list means that relay has
        no matching events.

        Raises:
            ConnectionError: If every relay failed to answer.
        """
        for url in self._relay_urls:
            try:
                events = []

                async def _fetch():
                    async with RelayClient(url) as relay:
                        async for event in relay.subscribe([filters]):
                            events.append(event)
                            if len(events) >= MAX_QUERY_RESULTS:
                                break

                await asyncio.wait_for(_fetch(), timeout=RELAY_TIMEOUT)
                return events
            except Exception:
                continue  # Try next relay

        raise ConnectionError(
            f"Failed to query all relays: {', '.join(self._relay_urls)}"
        )

    def _kv_d_tag(self, key: str) -> str:
        """The opaque d-tag for a key-value memory."""
        return opaque_d_tag(self._identity.private_key_hex, f"kv/{key}")

    @staticmethod
    def _d_tag(event) -> str:
        """The event's d-tag, or "" if it has none."""
        return next((t[1] for t in event.tags if len(t) >= 2 and t[0] == "d"), "")

    @staticmethod
    def _newest(event) -> tuple:
        """Sort key: newest event last; on a tie the opaque form wins."""
        return (event.created_at, MemoryStore._d_tag(event).startswith(OPAQUE_D_TAG_PREFIX))

    def _encrypt_content(self, data: dict) -> str:
        """Serialize and encrypt event content, enforcing the NIP-44 size limit."""
        payload = json.dumps(data, ensure_ascii=False)
        size = len(payload.encode("utf-8"))
        if size > MAX_PAYLOAD_BYTES:
            raise ValueError(
                f"Content too large for NIP-44 ({size} UTF-8 bytes once encoded). "
                f"Maximum is {MAX_PAYLOAD_BYTES}."
            )
        return encrypt(
            self._identity.private_key_hex,
            self._identity.public_key_hex,
            payload,
        )

    def _decrypt_content(self, encrypted_content: str) -> dict:
        """Decrypt and parse event content."""
        decrypted = decrypt(
            self._identity.private_key_hex,
            self._identity.public_key_hex,
            encrypted_content,
        )
        return json.loads(decrypted)
