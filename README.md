# sense-memory

**Give your AI agent a memory.**

Sovereign persistence for OpenClaw agents: encrypted memories stored on Nostr relays using the agent's own keypair. Nobody else can read them.

## Why?

AI agents forget everything between conversations. Every tool that fixes this puts your agent's memories on someone else's server, behind someone else's API key.

sense-memory takes a different approach: your agent already has a cryptographic identity (via [NostrKey](https://pypi.org/project/nostrkey/)). That identity can sign and encrypt Nostr events. So instead of storing memories in a database you manage, the agent writes encrypted notes to itself on a Nostr relay, the same way it would send a DM to another agent, except the recipient is itself.

The result: **persistent memory that only the agent can read, stored on infrastructure that already exists, using a protocol that's open and sovereign.**

## How It Fits Together

sense-memory is part of the [NSE](https://nse.dev) sovereign identity ecosystem:

- **[NostrKey](https://pypi.org/project/nostrkey/)** gives the agent its identity: a Nostr keypair it owns
- **sense-memory** uses that identity to encrypt and store memories on any relay
- **[NostrCalendar](https://pypi.org/project/nostrcalendar/)** uses the same identity for scheduling
- **[NostrSocial](https://pypi.org/project/nostrsocial/)** uses it for the social graph
- **[NSE Orchestrator](https://pypi.org/project/nse-orchestrator/)** wires all five pillars into a coherent whole

The agent's keypair is the thread that runs through everything. One identity, many capabilities. And now, persistent memory.

## Install

```bash
pip install sense-memory
```

> **v0.2.1: part of the coordinated 2026-07 correctness release** (staged, pending PyPI publish). The whole Nostr library family was audited together and every package is now verified against a shared spine of known-answer test vectors (NIP-44 v2, NIP-49, NIP-19 TLV, BIP-340) so encode/decode bugs can't hide inside self-round-trip tests. This release fixes `recent()` ordering and journal starvation so "newest first" is guaranteed regardless of relay stream order. See [`CHANGELOG.md`](./CHANGELOG.md).

## Quick Start

```python
import asyncio, os
from nostrkey import Identity
from sense_memory import MemoryStore

async def main():
    identity = Identity.from_nsec(os.environ["NOSTR_NSEC"])
    store = MemoryStore(identity, "wss://nos.lol")

    # Remember something
    await store.remember("user_timezone", "America/Vancouver")

    # Recall it later
    memory = await store.recall("user_timezone")
    print(memory.value)  # "America/Vancouver"

    # Write a journal entry
    await store.journal("Had a great conversation about scheduling today")

    # Read recent journal
    entries = await store.recent(limit=5)
    for entry in entries:
        print(entry.content)

    # Forget a memory
    await store.forget("user_timezone")

asyncio.run(main())
```

## How It Works

| Mode | Nostr Kind | Behavior | Use Case |
|------|-----------|----------|----------|
| Key-value | 30078 (NIP-78) | Replaceable by key | Preferences, state, facts |
| Journal | 30078 (NIP-78, unique d-tag per entry) | Append-only | Conversation logs, observations |

Both modes encrypt content with NIP-44 v2 (ChaCha20 with HMAC-SHA256). Only the agent's keypair can decrypt. Any Nostr relay that stores kind 30078 events will work. No custom infrastructure needed.

### What the relay can see

The relay cannot read memory content or key names. It still sees the author pubkey, the event kind, when each event was written and how large it is, and it can tell journal entries from key-value memories.

- **Key names are hidden.** The d-tag of a key-value memory is `sense-memory/v1/` plus a hex HMAC-SHA256 of the key name, under a secret derived from the agent's private key. The real key lives only inside the ciphertext.
- **Journal d-tags** are `sense-journal/{timestamp}`: no content, but they mark the event as a journal entry.
- **Size limit.** An entry must fit the NIP-44 limit of 65535 UTF-8 bytes once encoded. `remember()` and `journal()` raise `ValueError` up front if it does not.

### Migrating from 0.3.3 or earlier

Before 0.3.4 the d-tag was `sense-memory/{key}`, so the relay could read key names. `recall()`, `recall_all()` and `forget()` handle both forms (newest wins; forget deletes both). To rewrite old entries under opaque d-tags and delete the legacy events:

```python
migrated = await store.migrate()
```

A relay that ignores deletion requests keeps the old events, and key names already sent to a relay may have been logged.

### Errors

`remember()`, `journal()` and `forget()` raise `ConnectionError` if no relay accepted the write (a rejection counts as a failure). Reads raise `ConnectionError` if every relay failed; an empty answer from a working relay means "not found".

## API

| Function | Returns | Description |
|----------|---------|-------------|
| `remember(key, value)` | `str` | Store or overwrite a memory. Returns event ID. |
| `recall(key)` | `Memory \| None` | Retrieve a memory by key. |
| `recall_all()` | `list[Memory]` | Retrieve all stored memories. |
| `forget(key)` | `str` | Delete a memory (NIP-09). Returns event ID. |
| `journal(content)` | `str` | Write an append-only journal entry. Returns event ID. |
| `recent(limit=20)` | `list[JournalEntry]` | Retrieve recent journal entries. |
| `migrate()` | `int` | Rewrite legacy cleartext d-tag entries. Returns how many were removed. |

## NIPs Used

| NIP | Purpose |
|-----|---------|
| NIP-01 | Basic event structure and relay protocol |
| NIP-09 | Event deletion (forget) |
| NIP-44 | Encryption for all stored content (v2) |
| NIP-78 | App-specific replaceable data (key-value memories and journal entries) |

## OpenClaw Skill

sense-memory is published on [ClawHub](https://clawhub.ai) as the `sense-memory` skill. It's part of the [huje.tools](https://huje.tools) collection, open-source tools for the agentic age.

## License

MIT. Humanjava Enterprises Inc.

---

## Support

☕ If this project saved you time or taught you something, you can [buy me a coffee](https://buymeacoffee.com/vveerrgg). Built and shared freely by [@vveerrgg](https://github.com/vveerrgg).
