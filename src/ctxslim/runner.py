"""Execute commands, store full output in SQLite FTS5, and return slim summaries."""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import List, Optional, Union

from .compressor import CompressionResult, compress_output
from .store import ContextStore


@dataclass
class ExecResult:
    entry_id: str
    command: str
    exit_code: int
    duration_ms: float
    timed_out: bool
    compression: CompressionResult

    def to_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "command": self.command,
            "exit_code": self.exit_code,
            "duration_ms": round(self.duration_ms, 2),
            "timed_out": self.timed_out,
            "stats": self.compression.to_dict(),
            "summary": self.compression.summary,
        }


def run_and_slim(
    command: Union[str, List[str]],
    store: ContextStore,
    timeout: float = 60.0,
    max_chars: int = 2400,
    cwd: Optional[str] = None,
) -> ExecResult:
    """Run ``command``, index full stdout+stderr in ``store``, and return a compressed view."""
    t0 = time.perf_counter()
    use_shell = isinstance(command, str)
    cmd_label = command if isinstance(command, str) else " ".join(command)
    timed_out = False

    try:
        proc = subprocess.run(
            command,
            shell=use_shell,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        raw_out = proc.stdout.decode("utf-8", "replace")
        exit_code = int(proc.returncode)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = 124
        partial = exc.stdout or b""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        raw_out = f"{partial}\n[ctxslim] command timed out after {timeout}s"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    entry_id = store.ingest(
        source=f"cmd:{cmd_label[:120]}",
        content=raw_out,
        meta={"exit_code": exit_code, "timed_out": timed_out, "duration_ms": round(elapsed_ms, 2)},
    )
    comp = compress_output(raw_out, max_chars=max_chars, entry_id=entry_id)
    store.update_compression_stats(entry_id, comp.slim_bytes, comp.est_tokens_raw, comp.est_tokens_slim)
    return ExecResult(
        entry_id=entry_id,
        command=cmd_label,
        exit_code=exit_code,
        duration_ms=elapsed_ms,
        timed_out=timed_out,
        compression=comp,
    )
