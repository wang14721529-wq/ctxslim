"""Command-line interface for ctxslim."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from .compressor import compress_output, distill_html
from .mcp_server import CtxSlimMCPServer
from .runner import run_and_slim
from .store import ContextStore


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ctxslim",
        description="Local SQLite FTS5 context compressor & MCP server for AI coding agents.",
    )
    p.add_argument("--version", action="version", version=f"ctxslim {__version__}")
    p.add_argument("--db", help="Path to SQLite index database (default: ~/.ctxslim/context.db)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run a command, index full output, print compressed summary")
    r.add_argument("--max-chars", type=int, default=2400)
    r.add_argument("--timeout", type=float, default=60.0)
    r.add_argument("--json", action="store_true")
    r.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (prefix with --)")

    i = sub.add_parser("ingest", help="Index a file or stdin into FTS5 and print compressed summary")
    i.add_argument("path", help="File path or '-' for stdin")
    i.add_argument("--source", default="")
    i.add_argument("--max-chars", type=int, default=2400)
    i.add_argument("--strip-html", action="store_true", help="Distill HTML into compact Markdown before indexing")

    s = sub.add_parser("search", help="BM25 full-text search across indexed entries")
    s.add_argument("query", help="Search keywords")
    s.add_argument("--entry-id", help="Restrict search to one entry_id")
    s.add_argument("--limit", type=int, default=5)
    s.add_argument("--json", action="store_true")

    sl = sub.add_parser("slice", help="Read an exact line range from an entry")
    sl.add_argument("entry_id")
    sl.add_argument("start_line", type=int)
    sl.add_argument("end_line", type=int)

    st = sub.add_parser("stats", help="Show cumulative bytes and estimated tokens saved")
    st.add_argument("--json", action="store_true")

    pr = sub.add_parser("prune", help="Prune old or excess indexed entries and optionally VACUUM")
    pr.add_argument("--keep", type=int, default=None, help="Keep only the newest N entries")
    pr.add_argument("--days", type=float, default=None, help="Delete entries older than N days")
    pr.add_argument("--vacuum", action="store_true", help="Reclaim SQLite free pages via VACUUM")
    pr.add_argument("--json", action="store_true")

    sub.add_parser("mcp", help="Start the stdio MCP JSON-RPC 2.0 server")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    args = build_parser().parse_args(argv)
    store = ContextStore(Path(args.db) if args.db else None)
    try:
        if args.cmd == "run":
            cmd = list(args.command)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                print("error: provide a command after `ctxslim run -- <cmd>`", file=sys.stderr)
                return 2
            res = run_and_slim(cmd, store=store, timeout=args.timeout, max_chars=args.max_chars)
            if args.json:
                print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(res.compression.summary)
            return res.exit_code

        if args.cmd == "ingest":
            if args.path == "-":
                text = sys.stdin.read()
                src = args.source or "stdin"
            else:
                p = Path(args.path)
                text = p.read_text(encoding="utf-8", errors="replace")
                src = args.source or p.name
            if getattr(args, "strip_html", False):
                text = distill_html(text)
            eid = store.ingest(source=src, content=text)
            comp = compress_output(text, max_chars=args.max_chars, entry_id=eid)
            store.update_compression_stats(eid, comp.slim_bytes, comp.est_tokens_raw, comp.est_tokens_slim)
            print(comp.summary)
            return 0

        if args.cmd == "search":
            hits = store.search(args.query, entry_id=args.entry_id, limit=args.limit)
            if args.json:
                print(json.dumps([h.to_dict() for h in hits], ensure_ascii=False, indent=2))
            elif not hits:
                print("(no matches)")
            else:
                for h in hits:
                    print(f"[{h.entry_id}] {h.source} L{h.start_line}-{h.end_line}: {h.snippet}")
            return 0

        if args.cmd == "slice":
            out = store.read_slice(args.entry_id, args.start_line, args.end_line)
            if out is None:
                print(f"error: entry not found: {args.entry_id}", file=sys.stderr)
                return 1
            print(out)
            return 0

        if args.cmd == "stats":
            st = store.stats()
            if args.json:
                print(json.dumps(st, indent=2))
            else:
                print(
                    f"Entries: {st['entries']} | Raw: {st['raw_bytes']} B -> Slim: {st['slim_bytes']} B "
                    f"(saved {st['saved_pct']}%, ~{st['est_tokens_saved']} tokens)"
                )
            return 0

        if args.cmd == "prune":
            keep = 200 if (args.keep is None and args.days is None) else args.keep
            removed = store.prune(keep_latest=keep, max_age_days=args.days, vacuum=args.vacuum)
            remaining = store.stats()["entries"]
            if args.json:
                print(json.dumps({"removed": removed, "remaining": remaining, "vacuumed": bool(args.vacuum)}, indent=2))
            else:
                print(f"Pruned {removed} entries ({remaining} remaining)")
            return 0

        if args.cmd == "mcp":
            return CtxSlimMCPServer(store=store).serve_stdio()
    finally:
        store.close()
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
