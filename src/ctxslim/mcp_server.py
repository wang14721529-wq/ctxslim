"""Pure-Python MCP JSON-RPC 2.0 server over stdio for Claude Code, Codex CLI, and Cursor."""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, IO, List, Optional

from . import __version__
from .compressor import compress_output, distill_html
from .runner import run_and_slim
from .store import ContextStore

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "exec_slim",
        "description": "Run a shell command, index its full output in local SQLite FTS5, and return only a high-signal compressed summary + entry_id to save context tokens.",
        "inputSchema": {
            "type": "object",
            "required": ["command"],
            "properties": {
                "command": {"type": "string"},
                "cwd": {"type": "string"},
                "timeout": {"type": "number", "default": 60},
                "max_chars": {"type": "integer", "default": 2400},
            },
        },
    },
    {
        "name": "ingest_text",
        "description": "Store large log, diff, or documentation text in local SQLite FTS5 and return a compact summary + entry_id.",
        "inputSchema": {
            "type": "object",
            "required": ["text"],
            "properties": {
                "text": {"type": "string"},
                "source": {"type": "string", "default": "manual"},
                "max_chars": {"type": "integer", "default": 2400},
                "strip_html": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "search_context",
        "description": "Search previously indexed outputs with SQLite FTS5 BM25 ranking and return compact line-numbered snippets.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "entry_id": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
            },
        },
    },
    {
        "name": "read_slice",
        "description": "Read an exact line range from an indexed entry_id.",
        "inputSchema": {
            "type": "object",
            "required": ["entry_id"],
            "properties": {
                "entry_id": {"type": "string"},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "context_stats",
        "description": "Show cumulative bytes/tokens saved across all indexed entries.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class CtxSlimMCPServer:
    def __init__(self, store: Optional[ContextStore] = None) -> None:
        self.store = store or ContextStore()

    def _call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "exec_slim":
            res = run_and_slim(
                str(args["command"]),
                store=self.store,
                timeout=float(args.get("timeout", 60.0)),
                max_chars=int(args.get("max_chars", 2400)),
                cwd=args.get("cwd"),
            )
            header = f"exit={res.exit_code} ({res.duration_ms:.0f}ms, saved {res.compression.saved_pct}%)\n"
            return {"content": [{"type": "text", "text": header + res.compression.summary}]}

        if name == "ingest_text":
            text = str(args["text"])
            if args.get("strip_html"):
                text = distill_html(text)
            source = str(args.get("source", "manual"))
            max_chars = int(args.get("max_chars", 2400))
            eid = self.store.ingest(source=source, content=text)
            comp = compress_output(text, max_chars=max_chars, entry_id=eid)
            self.store.update_compression_stats(eid, comp.slim_bytes, comp.est_tokens_raw, comp.est_tokens_slim)
            return {"content": [{"type": "text", "text": comp.summary}]}

        if name == "search_context":
            hits = self.store.search(
                str(args["query"]),
                entry_id=args.get("entry_id"),
                limit=int(args.get("limit", 5)),
            )
            return {"content": [{"type": "text", "text": json.dumps([h.to_dict() for h in hits], ensure_ascii=False, indent=2)}]}

        if name == "read_slice":
            sl = self.store.read_slice(
                str(args["entry_id"]),
                start_line=int(args.get("start_line", 1)),
                end_line=int(args.get("end_line", 80)),
            )
            if sl is None:
                return {"isError": True, "content": [{"type": "text", "text": f"entry not found: {args['entry_id']}"}]}
            return {"content": [{"type": "text", "text": sl}]}

        if name == "context_stats":
            return {"content": [{"type": "text", "text": json.dumps(self.store.stats(), indent=2)}]}

        return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if req_id is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ctxslim", "version": __version__},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            try:
                res = self._call_tool(str(params.get("name", "")), dict(params.get("arguments") or {}))
                return {"jsonrpc": "2.0", "id": req_id, "result": res}
            except Exception as exc:
                return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]}}
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def serve_stdio(self, stdin: Optional[IO[str]] = None, stdout: Optional[IO[str]] = None) -> int:
        inp = stdin or sys.stdin
        out = stdout or sys.stdout
        for line in inp:
            raw = line.lstrip("\ufeff").strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            else:
                resp = self.handle_message(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
        return 0
