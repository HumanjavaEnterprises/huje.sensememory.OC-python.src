# sense-memory v2: Sovereign Memory with Palace Structure, Decay, and Introspection

> **Status: design.** The v2 types (`PersonaMemory`, `IntrospectionReport`) are built. The `persona_*` store methods described here are not: `MemoryStore` has the v1 methods plus `migrate()` and `check()`. See [Current Status](#current-status).

## Philosophy

Human memory isn't a database. It's a living system where knowledge ages, connections strengthen recall, contradictions trigger revision, and forgetting is as important as remembering. sense-memory v2 models this.

An AI agent's memory should:
- **Organize**: not flat key-value, but structured by domain and type
- **Compress**: load months of context efficiently for LLM consumption
- **Decay**: unused knowledge fades over time, keeping active memory lean
- **Connect**: memories that reference each other strengthen each other
- **Contradict**: newer knowledge can supersede older beliefs
- **Introspect**: periodically review what it knows, prune what's stale, surface what's contradictory

## v1 → v2 Compatibility

v1 API stays unchanged:
- `remember(key, value)`: still works (v2 will treat these as the "flat" domain)
- `recall(key)`: still works
- `recall_all()`: still works
- `forget(key)`: still works
- `journal(content)`: still works
- `recent(limit)`: still works

v2 will add new methods alongside v1. No breaking changes.

---

## Palace Structure

Inspired by the ancient Greek memory palace technique and MemPalace's implementation. Memories are organized into a three-level hierarchy. The hierarchy lives inside the encrypted content; the NIP-78 d-tag is an opaque keyed hash of it.

### Levels

```
Domain (domain)
  └── Facet (type)
       └── Insight (specific memory)
```

**Domains** (broad domains of knowledge):
- `self`: who the agent is, its values, its identity
- `people`: people the agent knows, their preferences, relationships
- `projects`: ongoing work, decisions, progress
- `world`: facts, references, external knowledge
- `skills`: capabilities, tools, procedures the agent has learned

**Facets** (types of knowledge within a domain):
- `facts`: declarative knowledge ("Ada prefers tea")
- `beliefs`: opinions and interpretations ("This architecture is better because...")
- `decisions`: choices made and why ("We chose the async client over the sync one because...")
- `procedures`: how to do things ("Deploy the demo: npm run build, then deploy")
- `emotions`: felt experiences ("The breakthrough on March 28 felt significant")

**Insights**: individual memories with a unique key.

### Storage Format

d-tag: `sense-memory/v1/{hmac}`, where `{hmac}` is hex HMAC-SHA256 of the logical name under a secret derived from the private key: `SHA-256("sense-memory/d-tag/v1" || private key)`. The relay never sees domain, facet or key; they live only inside the ciphertext.

Logical name: `persona/{domain}/{facet}/{insight-key}`

Example: `persona/people/facts/ada-prefers-tea`

v1 memories (flat): logical name `kv/{key}` (treated as domain="flat")

Before 0.3.4 the d-tag was the cleartext `sense-memory/{key}`. Those events are still read and deleted, and `MemoryStore.migrate()` rewrites them.

---

## Knowledge Halflife

Every memory has a relevance score that decays over time unless reinforced.

### Scoring

```python
@dataclass(frozen=True)
class PersonaMemory:
    domain: str
    facet: str
    key: str
    value: str

    # Lifecycle
    relevance: float = 1.0       # starts at 1.0
    halflife_days: float = 30.0  # score halves every 30 days by default
    last_accessed: float         # timestamp of last recall (default: now)
    last_reinforced: float       # timestamp of last connection/reference (default: now)
    access_count: int = 0        # total times recalled

    # Connections
    connections: tuple[str, ...] = ()  # keys of related memories
    contradicts: tuple[str, ...] = ()  # keys of contradicted memories
    superseded_by: str | None = None   # if newer memory replaces this

    # Metadata
    themes: tuple[str, ...] = () # searchable themes
    source: str = ""             # where this knowledge came from
    confidence: float = 1.0      # how confident the agent is (0-1)
    state: str = "active"        # active | fading | forgotten | dissolved

    created_at: float            # default: now
```

### Decay Function

```python
# Built as the method PersonaMemory.current_relevance(now=None)
def current_relevance(memory: PersonaMemory, now: float) -> float:
    """Calculate current relevance based on time decay."""
    days_since_access = max(0, (now - memory.last_accessed) / 86400)
    decay = 0.5 ** (days_since_access / memory.halflife_days)

    # Boost for connections (each connection multiplies the score by a further 10%)
    connection_boost = 1.0 + (len(memory.connections) * 0.1)

    # Penalty for contradictions
    contradiction_penalty = 0.5 ** len(memory.contradicts)

    # Superseded memories decay 4x faster
    if memory.superseded_by:
        decay = decay ** 4

    return memory.relevance * decay * connection_boost * contradiction_penalty
```

### State Transitions

`PersonaMemory.compute_state()` returns the state for the current score. What each state does below is planned store behavior.

```
Active (relevance >= 0.3)
  → in search results, loaded in context, fully accessible
  → accessing resets relevance to 1.0

Fading (0.1 up to 0.3)
  → in search results only if directly relevant
  → not auto-loaded in context
  → can be accessed (which revives to Active)

Forgotten (0.01 up to 0.1)
  → NOT in search results
  → still on relay, encrypted, recoverable
  → explicit recall by exact key still works
  → introspection can surface forgotten memories

Dissolved (< 0.01)
  → deletion event published after 30 days in this state
  → gone from relay
  → cannot be recovered
```

---

## Compression

For loading memory context into an LLM prompt, memories are compressed into a structured shorthand.

### Compressed Format

```
[domain:people/facet:facts]
ada: demo-persona, gardener, prefers-tea

[domain:hobbies/facet:preferences]
reading: sci-fi>fantasy (near-future settings)
music: ambient-while-working, upbeat-on-walks

[domain:self/facet:reminders]
water-plants: every-other-day (basil wilts fast)
stretch-breaks: hourly (sitting stiffens shoulders)
```

### Compression Rules
- Domain/facet as bracketed headers, not repeated per line
- Key: compressed-value format (no full sentences)
- Comparisons use `>` for "chosen over"
- Parenthetical for reasoning
- Skip fading/forgotten memories: only active
- Target: entire active memory in < 500 tokens

---

## Semantic Search

When exact key recall isn't enough, find memories by meaning.

### Approach

Use theme-based scoring (inspired by sense-wonder's `reflect()`):
- Each memory has a `themes` list
- Search query is matched against: key (weight 3), themes (weight 2), value (weight 1)
- Results sorted by combined score × relevance

### Future: Embedding-Based Search

When Workers AI embeddings are available:
- Store embedding alongside each memory (as a separate NIP-78 event, logical name `embed/{key}`)
- Cosine similarity search across embeddings
- Hybrid: theme score + embedding similarity + relevance decay

---

## Introspection

Periodic self-review of the memory palace. Can be triggered by the agent or run on a schedule.

### `persona_introspect() → IntrospectionReport`

The report type is built; it refers to memories by key:

```python
@dataclass(frozen=True)
class IntrospectionReport:
    total_memories: int = 0
    active: int = 0
    fading: int = 0
    forgotten: int = 0
    dissolved: int = 0

    # What needs attention
    contradictions: tuple[tuple[str, str], ...] = ()  # pairs of keys that contradict
    stale_beliefs: tuple[str, ...] = ()      # keys of beliefs with low confidence + low relevance
    orphaned: tuple[str, ...] = ()           # keys with no connections
    overloaded_facets: tuple[str, ...] = ()  # domain/facet combos with too many active memories

    # Suggestions
    suggested_connections: tuple[tuple[str, str], ...] = ()  # pairs that should be linked
    suggested_revisions: tuple[str, ...] = ()                # keys of beliefs needing update
    pruned_count: int = 0                                    # how many memories changed state

    timestamp: float  # default: now
```

### Contradiction Detection

When storing a new memory:
1. Check existing memories in the same domain/facet for semantic overlap
2. If the new value contradicts an existing one (detected by theme overlap + opposing sentiment):
   - Mark the old memory's `contradicts` list
   - Set `superseded_by` on the old memory
   - The old memory decays 4x faster
   - The new memory starts at full relevance

### Connection Discovery

During introspection:
1. Find memories that share 2+ themes but aren't connected
2. Suggest connections to the agent
3. Agent can accept (creates bidirectional link) or dismiss

---

## API (v2 additions)

The v2 methods below are planned, not built.

```python
class MemoryStore:
    # v1 (built)
    async def remember(key, value) -> str
    async def recall(key) -> Memory | None
    async def recall_all() -> list[Memory]
    async def forget(key) -> str
    async def journal(content) -> str
    async def recent(limit) -> list[JournalEntry]
    async def migrate() -> int
    async def check() -> dict[str, bool]

    # v2: Persona
    async def persona_remember(domain, facet, key, value, themes=[], connections=[]) -> str
    async def persona_recall(domain=None, facet=None, key=None) -> list[PersonaMemory]
    async def persona_search(query, limit=10) -> list[PersonaMemory]
    async def persona_connect(key1, key2) -> None
    async def persona_contradict(old_key, new_key) -> None

    # v2: Lifecycle
    async def persona_introspect() -> IntrospectionReport
    async def persona_compress(domain=None) -> str  # compressed format for LLM context
    async def persona_prune() -> int  # move fading→forgotten, dissolved→deleted. Returns count.

    # v2: Metadata
    async def persona_domains() -> list[str]  # list all domains
    async def persona_facets(domain) -> list[str]  # list facets in a domain
    async def persona_stats() -> dict  # total memories, per-state counts, per-domain counts
```

---

## Storage on Nostr

All v2 data is to be stored as NIP-78 (kind 30078) events, NIP-44 encrypted. Of the rows below, only the flat memory and the journal are written today.

### Event Layout

| What | Logical name (hashed into the d-tag) | Content (encrypted JSON) |
|------|-------|--------------------------|
| Persona memory | `persona/{domain}/{facet}/{key}` | `{ type, domain, facet, key, value, relevance, halflife_days, last_accessed, last_reinforced, access_count, connections, contradicts, superseded_by, themes, source, confidence, state, created_at }` |
| Embedding | `embed/{key}` | `{ key, embedding: float[], model, created_at }` |
| Flat memory (v1) | `kv/{key}` | `{ type, key, value, ts }` |
| Journal (v1) | none: cleartext d-tag `sense-journal/{timestamp}` | `{ type, content, ts }` (unchanged) |
| Introspection log | `introspection/{timestamp}` | `{ report: IntrospectionReport }` |

---

## Build Order

1. **PersonaMemory type**: dataclass with all fields, validation, serialization
2. **persona_remember / persona_recall**: store and retrieve by domain, facet and key (opaque d-tag)
3. **Relevance decay**: current_relevance() function, state transitions
4. **persona_search**: theme-based scoring (no embeddings yet)
5. **persona_compress**: compressed format output
6. **persona_connect / persona_contradict**: relationship management
7. **persona_introspect**: contradiction detection, orphan finding, suggestions
8. **persona_prune**: state transitions, dissolution
9. **Embeddings**: Workers AI integration for semantic search (future)
10. **Introspection scheduling**: automated periodic review (future)

---

## Relationship to MemPalace

MemPalace (milla-jovovich/mempalace) is the inspiration, not a dependency. We take ideas, not code.

| MemPalace | sense-memory v2 |
|-----------|----------------|
| Local files | Encrypted Nostr relay events (NIP-78 + NIP-44) |
| Stores everything forever | Knowledge halflife: unused memories fade |
| Palace metaphor (wings/halls/rooms) | Ontological (domain/facet/insight) |
| AAAK compression (their format) | Our own compressed format (same principle, our syntax) |
| No identity model | Nostr keypair IS the identity: only you can read your memories |
| No contradictions | Contradictions detected, old beliefs superseded |
| No introspection | Active self-review: prune stale, surface conflicts |
| MIT code dependency | Zero dependency: inspired by, not built on |

Same destination, different vehicle. Ours is sovereign.

## Current Status

### Built (v2 types, 2026-04-07)
- PersonaMemory dataclass with domain/facet/key/value + full lifecycle fields
- Knowledge halflife decay function (current_relevance)
- Connection boost, contradiction penalty, superseded 4x faster decay
- State computation: active → fading → forgotten → dissolved
- IntrospectionReport dataclass
- Serialization (to_dict/from_dict) for NIP-78 event storage
- Tests in `tests/test_persona_types.py`

### Next (v2 store methods)
1. persona_remember(): store on relay under an opaque d-tag
2. persona_recall(): retrieve by domain/facet/key
3. persona_search(): theme-based weighted search
4. persona_compress(): compressed context for LLM loading
5. persona_connect() / persona_contradict(): relationship management
6. persona_introspect(): self-review
7. persona_prune(): lifecycle state transitions

## References

- MemPalace (milla-jovovich/mempalace): inspiration for structured memory and compression concepts
- sense-wonder `reflect()`: weighted theme scoring model
- NIP-78 (kind 30078): replaceable events for structured app data
- NIP-44 v2: ChaCha20 with HMAC-SHA256 encryption
- Archon Object Model: domains map to archon attribute domains
- NSE Five Pillars: each pillar writes to a persona domain
