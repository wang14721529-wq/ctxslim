import io
import json
import sys
from pathlib import Path

from ctxslim.cli import main
from ctxslim.compressor import compress_output, distill_html, estimate_tokens, fold_repetitive_lines, strip_ansi_and_cr
from ctxslim.mcp_server import CtxSlimMCPServer
from ctxslim.runner import run_and_slim
from ctxslim.store import ContextStore


def test_strip_ansi_and_carriage_return():
    raw = "\x1b[32mOK\x1b[0m\n10%\r50%\r100% Done\n"
    assert strip_ansi_and_cr(raw) == "OK\n100% Done"


def test_fold_repetitive_and_progress_lines():
    lines = ["repeat"] * 5 + [f"[{i}/20] Compiling file_{i}.c" for i in range(1, 12)] + ["Build finished"]
    folded, count = fold_repetitive_lines(lines)
    assert count >= 10
    assert any("identical lines omitted" in ln for ln in folded)
    assert any("progress lines folded" in ln for ln in folded)
    assert folded[-1] == "Build finished"


def test_compress_large_log_preserves_middle_error_and_saves_90pct():
    lines = [f"INFO step {i}: processing module_{i}.py ok" for i in range(1, 1500)]
    lines[750] = "ERROR AssertionError: payment_timeout in checkout.py line 88"
    raw = "\n".join(lines)
    res = compress_output(raw, max_chars=2200, entry_id="abc1234567")
    assert res.saved_pct >= 90.0
    assert "payment_timeout" in res.summary
    assert "abc1234567" in res.summary
    assert res.est_tokens_slim < res.est_tokens_raw


def test_estimate_tokens_handles_cjk_and_ascii():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") > 0
    assert estimate_tokens("中文语音转文字测试") >= 8


def test_sqlite_fts5_ingest_search_slice_and_prune(tmp_path):
    store = ContextStore(tmp_path / "ctx.db", chunk_lines=20)
    try:
        lines = [f"log line {i}: normal activity" for i in range(1, 201)]
        lines[119] = "CRITICAL database_deadlock_detected on shard_09"
        eid = store.ingest("build.log", "\n".join(lines), slim_bytes=600, est_tokens_raw=1200, est_tokens_slim=150)

        hits = store.search("database_deadlock_detected shard_09", entry_id=eid)
        assert len(hits) >= 1
        assert hits[0].start_line <= 120 <= hits[0].end_line

        sl = store.read_slice(eid, 118, 122)
        assert sl is not None and "120: CRITICAL database_deadlock_detected" in sl

        # Add extra entries and test prune
        for k in range(5):
            store.ingest(f"extra_{k}", f"extra content {k}")
        removed = store.prune(keep_latest=3)
        assert removed == 3
        assert len(store.list_entries()) == 3
        st = store.stats()
        assert st["entries"] == 3
    finally:
        store.close()


def test_fts_query_handles_punctuation_safely(tmp_path):
    store = ContextStore(tmp_path / "safe.db")
    try:
        store.ingest("test", "foo-bar: baz/qux (error-code=502)")
        hits = store.search("foo-bar: (502) -- OR NOT *")
        assert len(hits) == 1
    finally:
        store.close()


def test_run_and_slim_executes_command(tmp_path):
    store = ContextStore(tmp_path / "run.db")
    try:
        cmd = [sys.executable, "-c", "for i in range(600): print(f'line {i} verbose output')\nprint('ERROR: sentinel_boom')"]
        res = run_and_slim(cmd, store=store, max_chars=1800)
        assert res.exit_code == 0
        assert res.compression.saved_pct >= 75.0
        assert "sentinel_boom" in res.compression.summary
        hits = store.search("sentinel_boom", entry_id=res.entry_id)
        assert len(hits) == 1
    finally:
        store.close()


def test_mcp_stdio_full_workflow(tmp_path):
    store = ContextStore(tmp_path / "mcp.db")
    try:
        srv = CtxSlimMCPServer(store=store)
        big_text = "\n".join([f"ok {i}" for i in range(400)] + ["FATAL: needle_token_xyz at line 401"])
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ingest_text", "arguments": {"text": big_text, "source": "ci.log", "max_chars": 1200}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "search_context", "arguments": {"query": "needle_token_xyz"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "context_stats", "arguments": {}}},
        ]
        # Prefix first line with UTF-8 BOM to verify Windows PowerShell pipe compatibility
        payload = "\ufeff" + "\n".join(json.dumps(r) for r in reqs) + "\n"
        out = io.StringIO()
        assert srv.serve_stdio(io.StringIO(payload), out) == 0
        resps = [json.loads(ln) for ln in out.getvalue().strip().splitlines()]
        assert len(resps) == 5
        assert resps[0]["result"]["serverInfo"]["name"] == "ctxslim"
        assert len(resps[1]["result"]["tools"]) == 5
        assert "needle_token_xyz" in resps[2]["result"]["content"][0]["text"]
        hits = json.loads(resps[3]["result"]["content"][0]["text"])
        assert len(hits) == 1
        stats = json.loads(resps[4]["result"]["content"][0]["text"])
        assert stats["entries"] == 1 and stats["saved_bytes"] > 0
    finally:
        store.close()


def test_cli_end_to_end(tmp_path, capsys):
    db = tmp_path / "cli.db"
    log_file = tmp_path / "sample.log"
    log_file.write_text("\n".join(f"item {i}: ok" for i in range(300)) + "\nERROR special_cli_marker\n", encoding="utf-8")
    assert main(["--db", str(db), "ingest", str(log_file), "--max-chars", "1000"]) == 0
    out1 = capsys.readouterr().out
    assert "special_cli_marker" in out1
    assert main(["--db", str(db), "search", "special_cli_marker"]) == 0
    assert "special_cli_marker" in capsys.readouterr().out
    assert main(["--db", str(db), "stats", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["entries"] == 1 and st["saved_pct"] > 50.0


def test_toolchain_highlights_and_cli_prune(tmp_path, capsys):
    # Toolchain-aware patterns (cargo, go test, vite)
    lines = [f"Compiling crate_{i} v0.1.0" for i in range(1, 300)]
    lines[120] = "error[E0308]: mismatched types in src/main.rs"
    lines[121] = "--- FAIL: TestOrderTimeout (0.02s)"
    lines[122] = "ERROR in ./src/App.tsx"
    res = compress_output("\n".join(lines), max_chars=1800)
    assert "error[E0308]" in res.summary
    assert "--- FAIL: TestOrderTimeout" in res.summary
    assert "ERROR in ./src/App.tsx" in res.summary

    db = tmp_path / "prune.db"
    store = ContextStore(db)
    try:
        for k in range(5):
            store.ingest(f"s{k}", f"body {k}")
        # Backdate one entry by 10 days to verify age-based pruning
        old_id = store.list_entries(limit=10)[-1]["id"]
        store._conn.execute("UPDATE entries SET created_at = created_at - 864000 WHERE id = ?", (old_id,))
        store._conn.commit()
    finally:
        store.close()

    assert main(["--db", str(db), "prune", "--days", "5", "--json"]) == 0
    res_days = json.loads(capsys.readouterr().out)
    assert res_days["removed"] == 1 and res_days["remaining"] == 4

    assert main(["--db", str(db), "prune", "--keep", "2", "--vacuum", "--json"]) == 0
    res_keep = json.loads(capsys.readouterr().out)
    assert res_keep["removed"] == 2 and res_keep["remaining"] == 2 and res_keep["vacuumed"] is True


def test_distill_html_and_ingest_strip_html(tmp_path, capsys):
    html = (
        "<html><head><style>body{color:red}</style><script>alert(1)</script></head>"
        "<body><h1>Build Guide</h1><p>Read <a href='https://example.com/docs'>the docs</a>.</p>"
        "<ul><li>Step one</li><li>Step two</li></ul>"
        "<pre>pytest -q</pre></body></html>"
    )
    md = distill_html(html)
    assert "alert(1)" not in md
    assert "color:red" not in md
    assert "# Build Guide" in md
    assert "[the docs](https://example.com/docs)" in md
    assert "- Step one" in md
    assert "pytest -q" in md

    db = tmp_path / "html.db"
    page = tmp_path / "page.html"
    page.write_text(html, encoding="utf-8")
    assert main(["--db", str(db), "ingest", str(page), "--strip-html"]) == 0
    out = capsys.readouterr().out
    assert "# Build Guide" in out
    assert "<script>" not in out


def test_benchmark_harness_runs_and_recalls(capsys):
    import importlib.util

    bench_path = Path(__file__).resolve().parents[1] / "benchmarks" / "run_bench.py"
    spec = importlib.util.spec_from_file_location("ctxslim_run_bench", bench_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ctxslim_run_bench"] = mod
    spec.loader.exec_module(mod)

    results = mod.run_benchmarks()
    assert len(results) == 5
    assert all(r.recall_ok for r in results)
    assert all(r.saved_pct >= 75.0 for r in results)
    assert mod.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 5
