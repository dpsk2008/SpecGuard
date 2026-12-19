# SpecGuard

**Deterministic Behavioral & Invariant Verification Gate for Code Changes**

SpecGuard is an evidence-first behavioral regression gate for AI-written Python PRs: it proves behavior changes with minimal counterexamples, shows who is affected, and asks whether the change was intended.

## Architecture
1. **AST Diff Extraction (`specguard.differ`)**: Extracts modified Python functions from `git diff` or file pairs while ignoring comment/whitespace-only edits.
2. **Type-Inference Fuzzer (`specguard.type_inference` + `specguard.fuzzer`)**: Infers parameter types from annotations, defaults, AST usage, and parameter names, generates adversarial inputs with Hypothesis, and shrinks failures down to minimal reproducing counterexamples.
3. **Resource-Capped Subprocess Sandbox (`specguard.sandbox`)**: Executes old and new function versions in isolated subprocesses with per-call timeouts and memory caps.
4. **Cross-Module Call Graph & Contract Checker (`specguard.call_graph`)**: Builds a repository-wide directed call graph using `AST` + `NetworkX`, computes transitive blast radius and hop distances, checks `try/except` exception handling along call paths, and flags signature/return-type contract breaks.
5. **SQL Scale-Cliff Simulator (`specguard.sql_analyzer`)** *(SQLite only)*: Extracts SQL queries from modified functions, simulates small vs. scaled synthetic tables, inspects `EXPLAIN QUERY PLAN` for full table scans, and suggests missing indexes.
6. **Verification History Store (`specguard.storage`)**: Persists verification runs and findings to `.specguard/history.db` (SQLite).
7. **AI Root-Cause Explainer (`specguard.ai_explainer`)**: Provider-agnostic explainer supporting `GEMINI_API_KEY` (Google Gemini), `GROQ_API_KEY` (Groq), or a deterministic offline fallback.
8. **3-Panel Interactive Dashboard (`specguard.dashboard`)**: Visualizes the Blast-Radius Graph, Bug Replay (before/after), and SQL Scale-Cliff charts at `http://localhost:3000`.

## Quick Start

```bash
# Install directly from GitHub
pip install "git+https://github.com/dpsk2008/SpecGuard@main"

# Or install locally in editable mode (Python 3.9+)
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# One-command interactive demo (runs all 3 stages + opens dashboard at http://127.0.0.1:3000)
specguard demo

# Run verification on a git repo
specguard verify --repo . --base main --head WORKTREE

# Compare two files directly
specguard verify-files old.py new.py

# Launch the 3-panel web dashboard for an existing repo
specguard dashboard --repo . --port 3000

# Run full test suite & seeded-bug benchmark
python -m unittest discover -s tests -v
python -m benchmarks.run
```

## Benchmark Results (T5.1)
Measured reproducibly on 30 AST-mutated regressions across 10 Python modules + 20 behavior-preserving refactors (`python -m benchmarks.run`):
- **Detected regressions:** `27 / 30` (`90.0%`)
- **False alarms:** `0 / 20` (`0.0%`)
- **Average runtime:** `~3.1s` per function

## Related Work
- **Hypothesis Ghostwriter** (`hypothesis.readthedocs.io/en/latest/ghostwriter.html`): Generates equivalence tests (`--equivalent`, `--errors-equivalent`) for Python functions; SpecGuard builds on differential property-based testing with diff extraction, literal mining, call-graph blast radius, and intent-aware gating.
- **Testora** (Pradel, ICSE 2026, `arxiv.org/abs/2503.18597`): Showed that flagging every behavioral difference creates false positives unless changes are triaged against PR intent. SpecGuard adopts intent-aware gating via `.specguard.json` and `specguard explain`.

## Known limitations
- Static call-graph analysis is approximate (dynamic dispatch, reflection, and decorators are not fully resolved; coverage is printed explicitly).
- SQL Scale-Cliff simulation uses the SQLite query planner (`EXPLAIN QUERY PLAN`), which differs from production PostgreSQL/MySQL planners.
- Class methods under test require a zero-argument constructor (`Cls()`), otherwise they are reported as `INCONCLUSIVE`.
- In Docker mode (`--sandbox docker`), third-party project dependencies not present in `python:3.12-slim` result in `INCONCLUSIVE` unless a custom `--image` is provided.
- Nested functions and dynamically generated functions are not analyzed.

## Roadmap (not implemented)
Planned cloud deployment architecture:

```bash
docker build -t specguard .
docker run -p 3000:3000 specguard
```

- **AWS ECS Fargate / EC2**: Runs the isolated verification worker and dashboard container with least-privilege IAM task roles.
- **AWS S3**: Archives counterexample reports and AST graph snapshots.
- **AWS RDS (PostgreSQL)**: Stores verification run history and benchmarks query plans against scaled tables.
