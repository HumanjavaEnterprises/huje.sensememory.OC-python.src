# Changelog

## [0.3.5] - 2026-12-16

### Fixed

- Docstrings in `types.py` and `store.py` now match the code: `PersonaMemory` is a type only and is not stored by `MemoryStore` yet, the connection boost multiplies relevance rather than extending the halflife, key rules list backslashes and "..", `recent()` clamps `limit`, and the read and write methods list the `ConnectionError` and `ValueError` they raise.

### Changed

- Docs and package metadata describe the library for AI agents in general. Homepage and Documentation point to https://nse.dev.

## [0.3.4] - 2026-12-16

### Security

- **Memory key names no longer reach the relay.** The d-tag of a key-value memory was `sense-memory/{key}` in cleartext. New writes use `sense-memory/v1/` plus a hex HMAC-SHA256 of the logical name, under a secret derived from the private key (`SHA-256("sense-memory/d-tag/v1" || private key)`). The key lives only inside the ciphertext. `PersonaMemory.d_tag` is replaced by `opaque_d_tag(private_key_hex)`, so domain and facet are hidden too; the old value is available as `legacy_d_tag`. `recall()` and `forget()` never put the key name in a query filter or a deletion tag: a legacy entry is found by listing the agent's own events and matching locally, and that listing stops once it shows no legacy entries.
- Docs corrected on what the relay can see: not content or key names, but still the author pubkey, the event kind, timing and sizes, and whether an event is a journal entry.
- `remember()`, `journal()` and `forget()` now check the relay's answer. A rejected write counts as a failure for that relay, and `ConnectionError` is raised if no relay accepted it. Before, a rejected write was reported as success.
- Reads raise `ConnectionError` when every relay fails, instead of returning an empty result that looked like "not found". An empty answer from a working relay is still "not found".
- Requires `nostrkey>=0.3.8`, which verifies the id and signature of every event a relay returns and matches the publish answer to the event id.

### Added

- `MemoryStore.migrate()`: rewrites entries that still use the legacy cleartext d-tag and deletes the old events. `recall()`, `recall_all()` and `forget()` handle both forms without it (newest wins; forget deletes both). A relay that ignores deletion requests keeps the old events.
- `opaque_d_tag(private_key_hex, name)` in `sense_memory.types`.

### Fixed

- `MemoryStore.__repr__` raised `AttributeError`. It now shows a truncated pubkey and the relay URLs, never secrets.
- `remember()` and `journal()` reject content over the NIP-44 limit (65535 UTF-8 bytes once encoded) with a clear `ValueError` before anything is sent. Payloads are now encoded as UTF-8 rather than ASCII escapes, so non-ASCII text is not inflated.
- Docs said the journal was a kind 4 DM to self and that NIP-44 used ChaCha20-Poly1305. The code uses kind 30078 for the journal and NIP-44 v2 (ChaCha20 with HMAC-SHA256); README, SKILL and DESIGN-V2 now say so.

## [0.3.3] - 2026-12-16

### Changed

- Adopted the shared open source repo standard: SECURITY.md with private GitHub reporting, CONTRIBUTING.md, CODE_OF_CONDUCT.md, issue and pull request templates, and a Support section in the README. All contact goes through GitHub.
- Punctuation cleanup across docs, comments and messages. No behavior change.

## [0.3.2] - 2026-12-16

### Fixed

- Replaced the retired NostrKeep relay default with `wss://nos.lol` (alternative: `wss://relay.damus.io`) in the README, examples, SKILL docs and ClawHub metadata. Memories use kind 30078 plus kind 5 deletions, which belong on a public relay for stored data. Added a test that fails if a shipped file names the retired relay.

## [0.3.1] - 2026-07-21

### Security

- **Transitive `cryptography` CVE fix.** `cryptography` reaches this package
  only via `nostrkey`, which previously capped `cryptography<45.0` and shipped
  the vulnerable 44.0.3 (four advisories: PYSEC-2026-35, PYSEC-2026-2141,
  GHSA-537c-gmf6-5ccf, and a related OpenSSL fix). The `nostrkey` floor is
  raised to `>=0.3.5`, whose lifted ceiling resolves `cryptography` 49.0.0.

### Changed

- Dependency floor raised from `nostrkey>=0.3.4` to `nostrkey>=0.3.5`.
  Verified against the local nostrkey 0.3.5 build: full suite and `pip-audit`
  green on `cryptography` 49.

## [0.3.0] - 2026-07-19

### Added

- `PersonaMemory` type: a domain/facet/insight structure with knowledge
  half-life, relevance decay, and lifecycle states
  (`STATE_ACTIVE`/`STATE_FADING`/`STATE_FORGOTTEN`/`STATE_DISSOLVED`),
  plus `IntrospectionReport` and the `DEFAULT_DOMAINS` / `DEFAULT_FACETS`
  constants. Exported from the package top level.
- Taxonomy rename: wing→domain, hall→facet, room→insight.
- `MemoryStore.__repr__` redaction: never exposes identity secrets.
- sense-memory v2 design spec (`DESIGN-V2.md`) and Operator Guidance in
  `clawhub/SKILL.md`.

### Changed

- Dependency bumped to `nostrkey>=0.3.0`.

### Carried forward from 0.2.1

- The `MemoryStore.recent()` journal-starvation and ordering fix (see below)
  is included in this release.

## [0.2.1] - 2026-07-17

### Fixed

- `MemoryStore.recent()` could return an empty list or wrong-order results
  despite journal entries existing on the relay (release-audit finding,
  severity: high).
  - Journal entries share kind 30078 with key-value memories, and the old
    `limit + 50` over-fetch relied on the relay's newest-first window: a
    burst of recent KV writes could fill the entire window and starve
    journal entries out of the result. `recent()` now fetches up to the
    `MAX_QUERY_RESULTS` safety cap so all candidate events for the author
    are considered before filtering.
  - Results were never sorted, so "newest first" depended on relay stream
    order (which NIP-01 does not guarantee); an oldest-first stream
    returned the OLDEST entries. `recent()` now sorts entries by
    `created_at` descending locally and truncates to `limit`.
- Added regression tests covering journal starvation by newer KV events,
  oldest-first relay stream order, limit truncation keeping the newest
  entries, and malformed-event tolerance.

## 0.2.0

- Multi-relay support, journal entries, NIP-09 forget, prior releases.
