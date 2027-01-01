"""Terminal output cleaner and structured log compressor for LLM context windows."""
from __future__ import annotations

from html.parser import HTMLParser
import math
import re
from dataclasses import dataclass
from typing import List, Tuple

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
_HIGHLIGHT_RE = re.compile(
    r"(?i)\b(error|failed|failure|exception|traceback|assertionerror|runtimeerror|valueerror|"
    r"keyerror|oserror|fatal|panic|warning|warn|syntaxerror|typeerror|importerror|"
    r"exit code|timed out)\b|"
    r"^\s*(E\s{2,}|FAILED\s|ERROR\s|ERROR in\s|File \".*\", line \d+|"
    r"error\[E\d+\]:|panicked at|--- FAIL:|FAIL\t|Build failed|short test summary info|"
    r"=+.*\b(failed|passed|errors?)\b.*=+)"
)
_PROGRESS_RE = re.compile(r"^\s*(downloading|fetching|compiling|building|installing|reading|unpacking|\[\s*\d+/\d+\]|\d+%)", re.I)


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimate (~3.6 chars/token for mixed code + prose + CJK)."""
    if not text:
        return 0
    # CJK characters average ~1-1.5 tokens; ASCII code averages ~4 chars/token.
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(math.ceil(cjk * 1.2 + other / 4.0)))


def strip_ansi_and_cr(text: str) -> str:
    """Remove ANSI escape codes and collapse carriage-return progress overwrites."""
    cleaned = _ANSI_RE.sub("", text).replace("\r\n", "\n")
    out_lines: List[str] = []
    for raw_line in cleaned.split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p]
            out_lines.append(parts[-1] if parts else "")
        else:
            out_lines.append(raw_line)
    # Trim single trailing empty line if input ended with newline
    if text.endswith("\n") and out_lines and out_lines[-1] == "":
        out_lines.pop()
    return "\n".join(out_lines)


class _HTMLDistiller(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown distiller (drops scripts/styles/nav chrome)."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "blockquote", "pre", "tr", "br", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_pre = False
        self._parts: List[str] = []
        self._link_href: str = ""
        self._link_text: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t in {"h1", "h2", "h3", "h4"}:
            self._parts.append(f"\n{'#' * int(t[1])} ")
        elif t == "li":
            self._parts.append("\n- ")
        elif t == "pre":
            self._in_pre = True
            self._parts.append("\n```\n")
        elif t == "code" and not self._in_pre:
            self._parts.append("`")
        elif t == "a":
            href = dict(attrs).get("href", "") or ""
            self._link_href = href.strip()
            self._link_text = []
        elif t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if t in {"h1", "h2", "h3", "h4"}:
            self._parts.append("\n")
        elif t == "pre":
            self._in_pre = False
            self._parts.append("\n```\n")
        elif t == "code" and not self._in_pre:
            self._parts.append("`")
        elif t == "a":
            label = " ".join("".join(self._link_text).split())
            if label and self._link_href and not self._link_href.startswith("javascript:"):
                self._parts.append(f"[{label}]({self._link_href})")
            elif label:
                self._parts.append(label)
            self._link_href = ""
            self._link_text = []
        elif t in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._link_href or self._link_text:
            self._link_text.append(data)
            return
        if self._in_pre:
            self._parts.append(data)
        else:
            cleaned = re.sub(r"[ \t\r\n]+", " ", data)
            if cleaned:
                self._parts.append(cleaned)

    def result(self) -> str:
        raw = "".join(self._parts)
        lines = [ln.strip() for ln in raw.splitlines()]
        collapsed: List[str] = []
        blank = False
        for ln in lines:
            if not ln:
                if not blank and collapsed:
                    collapsed.append("")
                blank = True
            else:
                collapsed.append(ln)
                blank = False
        return "\n".join(collapsed).strip()


def distill_html(html: str) -> str:
    """Distill noisy HTML documents into clean, compact Markdown text."""
    parser = _HTMLDistiller()
    parser.feed(html)
    parser.close()
    return parser.result()


def fold_repetitive_lines(lines: List[str]) -> Tuple[List[str], int]:
    """Collapse consecutive duplicate lines and runs of noisy progress lines."""
    if not lines:
        return [], 0
    out: List[str] = []
    folded = 0
    i = 0
    n = len(lines)
    while i < n:
        cur = lines[i]
        # 1. Exact consecutive duplicates
        j = i + 1
        while j < n and lines[j] == cur:
            j += 1
        if j - i >= 3:
            out.append(cur)
            out.append(f"  ... ({j - i - 1} identical lines omitted)")
            folded += j - i - 1
            i = j
            continue

        # 2. Long runs of progress/build chatter (keep first + last)
        if _PROGRESS_RE.match(cur):
            k = i + 1
            while k < n and _PROGRESS_RE.match(lines[k]) and not _HIGHLIGHT_RE.search(lines[k]):
                k += 1
            if k - i >= 6:
                out.append(cur)
                out.append(f"  ... ({k - i - 2} progress lines folded)")
                out.append(lines[k - 1])
                folded += k - i - 2
                i = k
                continue

        out.append(cur)
        i += 1
    return out, folded


@dataclass
class CompressionResult:
    summary: str
    raw_bytes: int
    slim_bytes: int
    raw_lines: int
    folded_lines: int
    est_tokens_raw: int
    est_tokens_slim: int

    @property
    def saved_bytes(self) -> int:
        return max(0, self.raw_bytes - self.slim_bytes)

    @property
    def saved_pct(self) -> float:
        if self.raw_bytes <= 0:
            return 0.0
        return round(max(0.0, (1.0 - self.slim_bytes / self.raw_bytes) * 100.0), 1)

    @property
    def saved_tokens(self) -> int:
        return max(0, self.est_tokens_raw - self.est_tokens_slim)

    def to_dict(self) -> dict:
        return {
            "raw_bytes": self.raw_bytes,
            "slim_bytes": self.slim_bytes,
            "raw_lines": self.raw_lines,
            "folded_lines": self.folded_lines,
            "est_tokens_raw": self.est_tokens_raw,
            "est_tokens_slim": self.est_tokens_slim,
            "saved_tokens": self.saved_tokens,
            "saved_pct": self.saved_pct,
        }


def compress_output(
    text: str,
    max_chars: int = 2400,
    head_lines: int = 18,
    tail_lines: int = 22,
    entry_id: str = "",
) -> CompressionResult:
    """Compress verbose terminal or log output into a high-signal context summary."""
    raw_bytes = len(text.encode("utf-8", "replace"))
    est_raw = estimate_tokens(text)

    cleaned = strip_ansi_and_cr(text)
    raw_lines = cleaned.splitlines()
    folded_lines_list, folded_count = fold_repetitive_lines(raw_lines)
    joined = "\n".join(folded_lines_list)

    if len(joined) <= max_chars:
        summary = joined
    else:
        total = len(folded_lines_list)
        head = folded_lines_list[:head_lines]
        tail = folded_lines_list[max(head_lines, total - tail_lines):]

        # Pull high-signal error/warning/summary lines from the middle section
        mid_start = head_lines
        mid_end = max(head_lines, total - tail_lines)
        highlights: List[str] = []
        for idx in range(mid_start, mid_end):
            ln = folded_lines_list[idx]
            if _HIGHLIGHT_RE.search(ln):
                highlights.append(f"L{idx + 1}: {ln[:220]}")
                if len(highlights) >= 16:
                    break

        sections: List[str] = []
        if head:
            sections.append("--- HEAD ---\n" + "\n".join(head))
        if highlights:
            sections.append("--- HIGHLIGHTS (errors/warnings/summary) ---\n" + "\n".join(highlights))
        else:
            omitted = max(0, mid_end - mid_start)
            if omitted:
                sections.append(f"... ({omitted} middle lines indexed in SQLite FTS5) ...")
        if tail:
            sections.append("--- TAIL ---\n" + "\n".join(tail))

        summary = "\n\n".join(sections)
        if len(summary) > max_chars and highlights:
            # Preserve highlights by trimming head/tail line budgets first.
            hl_block = "--- HIGHLIGHTS (errors/warnings/summary) ---\n" + "\n".join(highlights)
            slim_head = head[: min(6, len(head))]
            slim_tail = tail[-min(8, len(tail)) :] if tail else []
            compact_parts = []
            if slim_head:
                compact_parts.append("--- HEAD ---\n" + "\n".join(slim_head))
            compact_parts.append(hl_block)
            if slim_tail:
                compact_parts.append("--- TAIL ---\n" + "\n".join(slim_tail))
            summary = "\n\n".join(compact_parts)
        if len(summary) > max_chars:
            keep = max(200, max_chars - 160)
            half = keep // 2
            summary = summary[:half] + "\n\n... [truncated; query full output via ctxslim search/slice] ...\n\n" + summary[-half:]

    if entry_id:
        footer = (
            f"\n\n[ctxslim entry={entry_id} | lines={len(raw_lines)} | "
            f"raw={raw_bytes}B -> slim={len(summary.encode('utf-8'))}B | "
            f"use search_context(entry_id='{entry_id}', query=...) or read_slice(...) for details]"
        )
        summary = summary + footer

    slim_bytes = len(summary.encode("utf-8", "replace"))
    return CompressionResult(
        summary=summary,
        raw_bytes=raw_bytes,
        slim_bytes=slim_bytes,
        raw_lines=len(raw_lines),
        folded_lines=folded_count,
        est_tokens_raw=est_raw,
        est_tokens_slim=estimate_tokens(summary),
    )
