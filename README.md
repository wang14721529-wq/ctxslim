# ctxslim

[![CI](https://github.com/wang14721529-wq/ctxslim/actions/workflows/ci.yml/badge.svg)](https://github.com/wang14721529-wq/ctxslim/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Glama MCP Server](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim/badge)](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim)

**English** | [简体中文](README.zh-CN.md)

![ctxslim demo](docs/demo.gif)

![ctxslim preview](docs/preview.png)

A **zero-dependency**, local **SQLite FTS5** context compressor and **MCP server** that stops verbose build logs, test suites, and diffs from flooding your AI coding agent's context window (Claude Code, Codex CLI, Cursor, Gemini CLI).

## Why ctxslim?

Running `pytest`, `cargo build`, `npm install`, or `git diff` inside an AI coding agent routinely dumps **50 KB–500 KB** (10k–100k+ tokens) straight into the conversation context, causing higher cost, slower turns, and earlier compaction.

`ctxslim` fixes this with a two-stage local pipeline using **only the Python standard library**:

1. **Compress before returning**: Strips ANSI escape codes, collapses `\r` progress overwrites and repetitive build/progress runs, and extracts head, tail, and error/warning/summary highlights.
2. **Index everything locally in SQLite FTS5**: Every full raw output is chunked and indexed with `unicode61` + BM25 ranking under `~/.ctxslim/context.db`, returning a compact `entry_id`. When the agent needs exact lines, it calls `search_context` or `read_slice` on demand.

### Real Verified Compression Example

Running a 2,001-line compile log (`93,849 B`, ~`23,463` tokens) with one buried linker error through `ctxslim run`:

| Metric | Raw Output | After `ctxslim` | Reduction |
| --- | :---: | :---: | :---: |
| Size | `93,849 B` | `340 B` | **99.6% saved** |
| Estimated tokens | `~23,463` | `~85` | **~23,378 tokens saved** |
| Error preserved | Yes | Yes (`ERROR src/module_1420.c:88`) | Full log searchable via FTS5 |

## Install

Requires Python 3.9+. **Zero third-party runtime dependencies.**

```bash
pip install ctxslim          # once published to PyPI
# or from source
pip install .
```

## Connect as an MCP Server

Browse `ctxslim`'s tools, quality score, and try it online via [MCP Inspector on Glama](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim) before installing.

Add to **Claude Code**, **Codex CLI**, or **Cursor**:

```json
{
  "mcpServers": {
    "ctxslim": {
      "command": "ctxslim",
      "args": ["mcp"]
    }
  }
}
```

Exposed MCP tools:

| Tool | Purpose |
| --- | --- |
| `exec_slim` | Execute a command, index full output in SQLite FTS5, return only compressed high-signal summary + `entry_id` |
| `ingest_text` | Index a large log, diff, or doc string and return a compact summary + `entry_id` |
| `search_context` | BM25 full-text search across indexed entries returning line-numbered snippets |
| `read_slice` | Pull an exact line range (`start_line..end_line`) from any `entry_id` |
| `context_stats` | Cumulative bytes & estimated tokens saved across your session |

## CLI Usage

```bash
# Run any noisy build/test command with compressed output
ctxslim run -- pytest -vv

# Index a huge log file (or distill an HTML doc into compact Markdown)
ctxslim ingest build.log --max-chars 2000
ctxslim ingest page.html --strip-html

# BM25 full-text search across everything you indexed
ctxslim search "undefined reference ssl_handshake"

# Pull exact lines from a hit
ctxslim slice 3a8c447bfb 1995 2001

# Check cumulative token savings
ctxslim stats

# Prune entries older than 30 days or keep newest 200 and reclaim disk space
ctxslim prune --keep 200 --days 30 --vacuum
```

## Configuration

| Environment Variable | Default | Meaning |
| --- | --- | --- |
| `CTXSLIM_DB` | `~/.ctxslim/context.db` | Local SQLite FTS5 index path (or pass `--db PATH`) |

## Development

```bash
pip install -e ".[dev]"
pytest -q
python benchmarks/run_bench.py
```

See [`benchmarks/README.md`](benchmarks/README.md) for the reproducible 5-workload compression & BM25 recall harness.

## Roadmap

Tracked in [GitHub Issues](https://github.com/wang14721529-wq/ctxslim/issues):

- [#1](https://github.com/wang14721529-wq/ctxslim/issues/1) — Toolchain-aware log compressors (`pytest`, `cargo`, `webpack`, `go test`)
- [#2](https://github.com/wang14721529-wq/ctxslim/issues/2) — Automatic TTL / disk-budget pruning CLI (`ctxslim prune`) and `VACUUM` support
- [#3](https://github.com/wang14721529-wq/ctxslim/issues/3) — Reproducible `benchmarks/` harness across real anonymized build/test logs

## License

MIT
