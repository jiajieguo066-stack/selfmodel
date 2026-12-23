# SelfModel

Local-first AI long-term memory runtime. SelfModel imports your notes, forms a
timeline and sessions, builds an evidence-linked five-layer personal model, and
writes a deterministic `HUMAN.md` you can inspect, correct, export, and serve to
trusted MCP clients.

Runs on macOS and Linux with Python 3.11+ and SQLite. Private by default. No
hosted memory service.

## Why SelfModel

SelfModel keeps durable context on your machine and makes it available to the
AI tools you choose.

- **One memory across agents.** Connect the same model to Claude Code, Codex,
  Cursor Agent, Claude Desktop, opencode, or any MCP client.
- **Evidence, not hidden summaries.** Points, Lines, Faces, Volumes, and the
  Root keep receipts. `resolve_evidence` separates direct sources from nearby
  context.
- **Owner-local by design.** Data lives under `~/.selfmodel` (override with
  `SELFMODEL_ROOT`). Exports are redacted by default.
- **Works offline.** If no LLM key is configured, a deterministic heuristic
  extractor still builds the full loop.

## Architecture

```text
Markdown / Obsidian / Notion / POST /ingest
                 |
                 v
        capture-buffer/*.json
                 |
                 v
     1-minute timeline blocks
                 |
                 v
        bounded work sessions
                 |
                 v
     durable Markdown memories
                 |
                 v
   Point -> Line -> Face -> Volume -> Root
                 |
     +-----------+-----------+
     v           v           v
 HUMAN.md       MCP        /model viewer
                 |
                 v
         redacted export
```

| Layer | Meaning |
| --- | --- |
| **Point** | A versioned, receipt-bearing observation or fact |
| **Line** | An evolution chain or a sourced relation |
| **Face** | A level-1 behavioral pattern with repeated support |
| **Volume** | A level-2 cross-domain structure across owner-scoped topics |
| **Root** | At most one live integrated model of the owner |

If geometry is sparse, the build is marked `degraded` and `HUMAN.md` says the
model is still forming. SelfModel does not invent a Root.

## Quickstart

```bash
uv tool install .
# or: pip install .

selfmodel import-data examples/sample_notes
selfmodel model build
selfmodel model status
```

That flow imports the sample vault, builds the model, and prints Point / Line /
Face / Volume / Root counts. Open the viewer with:

```bash
selfmodel start
selfmodel model open
```

`HUMAN.md` is written to `~/.selfmodel/HUMAN.md` with mode `0600`. An unknown
file already sitting at that path is preserved.

## Storage layout

Default root: `~/.selfmodel` (`SELFMODEL_ROOT` overrides).

| Artifact | Purpose |
| --- | --- |
| `capture-buffer/*.json` | Normalized capture and import records |
| `memory/*.md` | Human-readable durable memories |
| `index.db` | SQLite WAL database with FTS5, sessions, geometry, receipts |
| `model-build.json` | Atomic build manifest |
| `HUMAN.md` | Deterministic owner-local reading view |
| `exports/*.json` | Redacted snapshots, mode `0600` |
| `.runtime-state.json` | Daemon generation and readiness |
| `.daemon.lock` / `model-build.lock` | `flock` coordination |

## CLI

```text
selfmodel start [--foreground]
selfmodel stop
selfmodel status
selfmodel import-data <path> [--source auto|folder|obsidian|notion] [--build]
selfmodel model build [--wait-seconds 30] [--no-wait]
selfmodel model status
selfmodel model export [--out path] [--raw]
selfmodel model open
selfmodel mcp
selfmodel llm setup --provider openai --protocol openai --model gpt-4.1-mini --api-key ...
selfmodel llm status
selfmodel install claude-code|codex|cursor-agent|claude-desktop|opencode|mcp-json
```

Import is read-only and idempotent. Hidden directories, `.obsidian`, symlinks,
and files larger than 2 MiB are skipped.

## Ingest API

`POST /ingest` requires `Authorization: Bearer $SELFMODEL_LOCAL_API_TOKEN`.
The token is created in `~/.selfmodel/env`.

```json
{
  "device": "laptop",
  "source_app": "Notes",
  "event_kind": "observation",
  "title": "Draft",
  "text": "Authored text stays verbatim.",
  "occurred_at": "2026-11-03T10:15:22+00:00",
  "sensitivity": "private",
  "metadata": {}
}
```

`GET /health` is the only unauthenticated route. The HTTP server binds to
loopback and rejects non-local Host/Origin values.

## MCP

Stdio (preferred for editors):

```bash
selfmodel mcp
```

The process exits on stdin EOF.

Streamable HTTP, after `selfmodel start`:

```text
http://127.0.0.1:8742/mcp
Authorization: Bearer <SELFMODEL_LOCAL_API_TOKEN>
```

### Tools

Model and memory: `list_memories`, `read_memory`, `search`, `read_receipt`,
`related_events`, `resolve_evidence`, `recent_activity`, `behavior_patterns`,
`get_model_snapshot`, `entity_graph`, `verify_fact`, `get_schema`.

Capture and state: `current_context`, `search_captures`, `read_recent_capture`,
`attention_trajectory`.

Writes: `remember`, `correct_memory`.

`get_model_snapshot` defaults to `section="overview"` and a separately
versioned bounded projection. Page `points|lines|faces|volumes|root|receipts`
with a cursor, at most 100 items, and a hard 64 KiB JSON budget. `section="full"`
returns the CLI export instruction instead of an unbounded payload.

`resolve_evidence` returns a human `label`, a technical `reference`, direct
`sources`, nearby `context`, and Point `history`. Nearby context is not proof.

### Client setup

```bash
selfmodel install claude-code
selfmodel install codex
selfmodel install cursor-agent
selfmodel install claude-desktop
selfmodel install opencode
selfmodel install mcp-json --filename selfmodel-mcp.json
```

Stdio registrations launch `selfmodel mcp` on demand. Register only clients you
trust: MCP access is access to personal data.

Example:

```json
{
  "mcpServers": {
    "selfmodel": {
      "command": "selfmodel",
      "args": ["mcp"]
    }
  }
}
```

## Viewer

`/model` is a self-contained browser viewer. No Node build step is required.

- Layered constellation of Root, Volumes, Faces, Points, and Lines
- Search, layer filters, and an `as_of` time-travel slider
- Evidence drawer with sources, nearby context, and history
- Tabs for `HUMAN.md`, memory search, remember/correct, and build status

`selfmodel model open` exchanges the long-lived bearer for a one-time
capability URL, then an HttpOnly session cookie.

## Optional LLM

Heuristic mode is the default and is enough for import, build, MCP, and the
viewer. To enable an OpenAI-compatible or Anthropic provider:

```bash
selfmodel llm setup --provider openai --protocol openai --model gpt-4.1-mini --api-key "$OPENAI_API_KEY"
selfmodel llm status
```

Keys stay in the owner-only `env` file. Routing lives in `config.toml`.

## Export

```bash
selfmodel model export --out ./model-snapshot.json
selfmodel model export --out ./model-snapshot.json --raw
```

Default export scrubs detectable secrets, emails, phone numbers, and home
paths, writes atomically, and sets mode `0600`. `--raw` is an explicit local
opt-out.

## Development

```bash
uv sync --extra dev
uv run pytest
```

## License

Apache-2.0
