# ctxslim

[![CI](https://github.com/wang14721529-wq/ctxslim/actions/workflows/ci.yml/badge.svg)](https://github.com/wang14721529-wq/ctxslim/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Glama MCP Server](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim/badge)](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim)

[English](README.md) | **简体中文**

![ctxslim demo](docs/demo.gif)

![ctxslim preview](docs/preview.png)

一个**零第三方依赖**、基于本地 **SQLite FTS5** 的上下文压缩工具与 **MCP Server**，专门防止冗长的构建日志、测试输出和 Diff 撑爆 Claude Code、Codex CLI、Cursor、Gemini CLI 的上下文窗口。

## 为什么做 ctxslim？

在 AI 编程助手里跑一次 `pytest`、`cargo build` 或长日志查询，动辄把几万 Token 的重复进度行直接塞进上下文，既费钱又拖慢响应、还会提前触发上下文压缩。

`ctxslim` 仅使用 Python 标准库提供两步本地管道：

1. **先压缩再返回**：清除 ANSI 颜色码、合并 `\r` 进度条覆盖与重复构建输出，自动提取首尾与错误/警告/汇总高亮。
2. **全量入本地 SQLite FTS5 索引**：完整原文按块切分写入 `~/.ctxslim/context.db` 并返回短 `entry_id`。模型只在需要细节时调用 `search_context`（BM25 排序）或 `read_slice` 按行精确拉取。

### 实测压缩效果

2,001 行编译日志（`93,849 B`，约 `23,463` tokens）夹带一条报错：

| 指标 | 原始输出 | 经 `ctxslim` 后 | 节省 |
| --- | :---: | :---: | :---: |
| 字节数 | `93,849 B` | `340 B` | **节省 99.6%** |
| 估算 Token | `~23,463` | `~85` | **省约 23,378 tokens** |
| 报错保留 | 保留 | 完整保留 | 原文可随时 FTS5 精准检索 |

## 安装

需要 Python 3.9+，**零第三方依赖**：

```bash
pip install ctxslim
# 或从源码安装
pip install .
```

## 接入 MCP Server（Claude Code / Codex CLI / Cursor）

可在 [Glama MCP Server 页面](https://glama.ai/mcp/servers/wang14721529-wq/ctxslim) 查看工具列表、质量评分，或通过 MCP Inspector 在线试用。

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

提供 5 个工具：`exec_slim`、`ingest_text`、`search_context`、`read_slice`、`context_stats`。

## 命令行用法

```bash
ctxslim run -- pytest -vv                          # 运行命令并压缩输出
ctxslim ingest build.log --max-chars 2000          # 索引大日志并吐出摘要
ctxslim ingest page.html --strip-html              # 将 HTML 蒸馏为紧凑 Markdown 后索引
ctxslim search "ssl_handshake"                     # FTS5 BM25 全文检索
ctxslim slice 3a8c447bfb 1995 2001                 # 精确查看指定行区间
ctxslim stats                                      # 查看累计节省字节与 Token
ctxslim prune --keep 200 --days 30 --vacuum        # 清理旧记录并执行 VACUUM 释放空间
```

## 开发与测试

```bash
pip install -e ".[dev]"
pytest -q
python benchmarks/run_bench.py
```

可复现的多工具链压缩与 BM25 召回评测说明见 [`benchmarks/README.md`](benchmarks/README.md)。

## 路线图（Roadmap）

对应追踪于 [GitHub Issues](https://github.com/wang14721529-wq/ctxslim/issues)：

- [#1](https://github.com/wang14721529-wq/ctxslim/issues/1) — 面向常见工具链（`pytest`、`cargo`、`webpack`、`go test`）的专用日志折叠器
- [#2](https://github.com/wang14721529-wq/ctxslim/issues/2) — 支持 `ctxslim prune` 命令与基于 TTL/磁盘上限的自动清理及 `VACUUM`
- [#3](https://github.com/wang14721529-wq/ctxslim/issues/3) — 补充覆盖真实构建与测试日志的可复现 `benchmarks/` 评测脚本

## 许可证

MIT
