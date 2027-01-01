# ctxslim Benchmarks

Deterministic, zero-dependency benchmark harness covering five developer and coding-agent log workloads:

- `compile_log_2k`: 2,001-line C/Ninja build log with a buried linker error
- `pytest_verbose_600`: 600-test `pytest -vv` output with ANSI escapes and 1 buried failure
- `cargo_build_800`: 800-crate `cargo build` progress log with `error[E0308]`
- `git_diff_80files`: 80-file unified diff with one injected runtime failure
- `html_docs_distill`: API HTML page processed through `distill_html` + `compress_output`

## Run Locally

```bash
python benchmarks/run_bench.py
python benchmarks/run_bench.py --json
```
