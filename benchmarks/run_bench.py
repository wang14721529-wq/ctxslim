"""Reproducible multi-toolchain benchmark harness for ctxslim.

Generates deterministic anonymized build/test/diff/HTML payloads, runs them
through ``compress_output`` / ``distill_html`` + ``ContextStore`` SQLite FTS5
indexing & BM25 search, and reports byte/token savings and recall accuracy.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ctxslim.compressor import compress_output, distill_html
from ctxslim.store import ContextStore


@dataclass
class BenchCaseResult:
    name: str
    raw_bytes: int
    slim_bytes: int
    saved_pct: float
    est_tokens_raw: int
    est_tokens_slim: int
    est_tokens_saved: int
    compress_ms: float
    fts_ingest_ms: float
    fts_search_ms: float
    recall_ok: bool


def _make_compile_log() -> Tuple[str, str, str]:
    lines = [f"[{i}/2001] CC obj/module_{i:04d}.o" for i in range(1, 2002)]
    lines[1419] = "ERROR src/module_1420.c:88: undefined reference to `ssl_handshake_v2`"
    lines[-1] = "ninja: build stopped: subcommand failed."
    return "\n".join(lines), "ssl_handshake_v2", "ssl_handshake_v2"


def _make_pytest_log() -> Tuple[str, str, str]:
    lines = ["============================= test session starts ============================="]
    for i in range(1, 601):
        lines.append(f"\x1b[32mtests/test_suite_{i // 50}.py::test_case_{i:03d} PASSED\x1b[0m")
    lines.insert(312, "\x1b[31mFAILED tests/test_auth.py::test_refresh_token_expiry - AssertionError: token_expired_early\x1b[0m")
    lines.append("=========================== 1 failed, 600 passed in 4.82s ===========================")
    return "\n".join(lines), "token_expired_early", "token_expired_early"


def _make_cargo_log() -> Tuple[str, str, str]:
    lines = [f"   Compiling crate_{i:03d} v0.1.{i % 10}" for i in range(1, 801)]
    lines[410] = "error[E0308]: mismatched types in src/scheduler_ring.rs:42"
    lines.append("error: could not compile `worker_core` due to 1 previous error")
    return "\n".join(lines), "scheduler_ring", "E0308"


def _make_git_diff() -> Tuple[str, str, str]:
    chunks = []
    for i in range(1, 81):
        chunks.append(f"diff --git a/src/mod_{i:02d}.py b/src/mod_{i:02d}.py")
        chunks.append(f"--- a/src/mod_{i:02d}.py\n+++ b/src/mod_{i:02d}.py\n@@ -10,4 +10,5 @@")
        for j in range(1, 13):
            chunks.append(f" def helper_{i}_{j}(x): return x + {j}")
        if i == 53:
            chunks.append("+def validate_signature_hmac(payload, secret):")
            chunks.append("+    raise RuntimeError('invalid_hmac_digest')")
    return "\n".join(chunks), "invalid_hmac_digest", "validate_signature_hmac"


def _make_html_doc() -> Tuple[str, str, str]:
    items = "".join(
        f"<li><code>endpoint_{i}</code>: returns status metadata for service shard {i}.</li>"
        for i in range(1, 351)
    )
    html = (
        "<html><head><style>.nav{display:none}</style><script>console.log('noise')</script></head>"
        "<body><h1>Service Reference</h1>"
        "<p>See <a href='https://example.com/auth'>Auth Spec</a> for token rotation.</p>"
        f"<ul>{items}</ul>"
        "<pre>ERROR: deprecated_v1_gateway_removed\nUse /v2/stream instead.</pre>"
        "</body></html>"
    )
    return distill_html(html), "deprecated_v1_gateway_removed", "deprecated_v1_gateway_removed"


_CASES: List[Tuple[str, Callable[[], Tuple[str, str, str]]]] = [
    ("compile_log_2k", _make_compile_log),
    ("pytest_verbose_600", _make_pytest_log),
    ("cargo_build_800", _make_cargo_log),
    ("git_diff_80files", _make_git_diff),
    ("html_docs_distill", _make_html_doc),
]


def run_benchmarks(max_chars: int = 2400) -> List[BenchCaseResult]:
    results: List[BenchCaseResult] = []
    with tempfile.TemporaryDirectory() as tmp:
        store = ContextStore(Path(tmp) / "bench.db")
        try:
            for name, builder in _CASES:
                text, needle_summary, needle_fts = builder()
                t0 = time.perf_counter()
                comp = compress_output(text, max_chars=max_chars)
                compress_ms = (time.perf_counter() - t0) * 1000.0

                t1 = time.perf_counter()
                eid = store.ingest(
                    source=name,
                    content=text,
                    slim_bytes=comp.slim_bytes,
                    est_tokens_raw=comp.est_tokens_raw,
                    est_tokens_slim=comp.est_tokens_slim,
                )
                fts_ingest_ms = (time.perf_counter() - t1) * 1000.0

                t2 = time.perf_counter()
                hits = store.search(needle_fts, entry_id=eid, limit=3)
                fts_search_ms = (time.perf_counter() - t2) * 1000.0

                recall_ok = (needle_summary in comp.summary) and len(hits) >= 1
                results.append(
                    BenchCaseResult(
                        name=name,
                        raw_bytes=comp.raw_bytes,
                        slim_bytes=comp.slim_bytes,
                        saved_pct=comp.saved_pct,
                        est_tokens_raw=comp.est_tokens_raw,
                        est_tokens_slim=comp.est_tokens_slim,
                        est_tokens_saved=max(0, comp.est_tokens_raw - comp.est_tokens_slim),
                        compress_ms=round(compress_ms, 2),
                        fts_ingest_ms=round(fts_ingest_ms, 2),
                        fts_search_ms=round(fts_search_ms, 2),
                        recall_ok=recall_ok,
                    )
                )
        finally:
            store.close()
    return results


def format_markdown(results: List[BenchCaseResult]) -> str:
    lines = [
        "| Workload | Raw (B) | Slim (B) | Saved | Est. Tokens Saved | Compress + FTS (ms) | Recall |",
        "| --- | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for r in results:
        total_ms = r.compress_ms + r.fts_ingest_ms + r.fts_search_ms
        lines.append(
            f"| `{r.name}` | {r.raw_bytes:,} | {r.slim_bytes:,} | **{r.saved_pct:.1f}%** | "
            f"{r.est_tokens_saved:,} | {total_ms:.1f} | {'PASS' if r.recall_ok else 'FAIL'} |"
        )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Run reproducible ctxslim compression & FTS5 recall benchmarks.")
    p.add_argument("--max-chars", type=int, default=2400)
    p.add_argument("--json", action="store_true", help="Output JSON array")
    args = p.parse_args(argv)
    results = run_benchmarks(max_chars=args.max_chars)
    if args.json:
        print(json.dumps([asdict(r) for r in results], indent=2))
    else:
        print(format_markdown(results))
    return 0 if all(r.recall_ok for r in results) else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
