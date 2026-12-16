# sense-memory

Sovereign persistence for AI agents. Part of NSE (Nostr Secure Enclave), see https://nse.dev.

## Build & Test

```bash
pip install -e ".[dev]"
pytest -v
```

## Structure

- `src/sense_memory/`: package source
  - `types.py`: Memory, JournalEntry, PersonaMemory, IntrospectionReport, `opaque_d_tag`, constants, key validation
  - `store.py`: MemoryStore (main entry point: remember, recall, recall_all, forget, journal, recent, migrate, check)
- `tests/`: pytest suite
- `clawhub/`: ClawHub skill bundle
- `examples/`: runnable examples

## Publish

```bash
# PyPI (needs API token + OTP)
python3 -m build
python3 -m twine upload dist/sense_memory-X.Y.Z*

# ClawHub
npx clawhub publish ./clawhub --slug sense-memory --name "sense-memory" --version X.Y.Z --tags latest --changelog "..."
```

Version must be bumped in 4 places: `pyproject.toml`, `__init__.py`, `clawhub/metadata.json`, `clawhub/SKILL.md` (`tests/test_doc_versions.py` checks the skill file)

## Conventions

- Python 3.10+, hatchling build, ruff linter (100 char line length)
- Dependency: `nostrkey>=0.3.8` only
- Import matches package name: `pip install sense-memory` → `from sense_memory import MemoryStore`
- Key-value memories use NIP-78 (kind 30078) replaceable events with an opaque d-tag (`types.opaque_d_tag`); the legacy cleartext `sense-memory/{key}` form is read, deleted and migrated, never written
- Journal entries use NIP-78 (kind 30078) with a unique d-tag `sense-journal/{timestamp}`
- All content NIP-44 encrypted: only the agent can read its own memories
- Memory keys: max 256 chars, no slashes/backslashes/null bytes/path traversal
- Content length capped at 65000 chars, and the encoded entry at the NIP-44 limit of 65535 UTF-8 bytes
- Relay URLs must be `wss://`; one URL or a list (writes fan out, reads use the first relay that answers)
- A write raises `ConnectionError` if no relay accepted it; a read raises it if every relay failed
- PersonaMemory and IntrospectionReport are types only: MemoryStore has no persona methods yet (see `DESIGN-V2.md`)
- Relay queries capped at 1000 events (memory exhaustion prevention)
- Frozen dataclasses for Memory, JournalEntry, PersonaMemory and IntrospectionReport

## TODO: Before Next Push

- [ ] Red team security audit (follow social-value pattern from 2026-03-19). Still open:
  - SecretStr wrapper for nsec/passphrase fields (prevent repr/traceback leaks)
  - Sanitized exceptions (SenseMemoryError): never leak nsec in stack traces
  - Tests proving error sanitization
