# SpecGuard

**Differential & Invariant Verification Engine for Code Changes**

SpecGuard acts as a deterministic verification gate for Python code changes before merge.

## Architecture
1. **AST Diff Extraction (`specguard.differ`)**: Extracts modified Python functions from `git diff` or file pairs while ignoring comment/whitespace-only edits.
2. **Type-Inference Fuzzer (`specguard.type_inference` + `specguard.fuzzer`)**: Infers parameter types from annotations, defaults, AST usage, and parameter names, generates adversarial inputs with Hypothesis, and shrinks failures down to minimal reproducing counterexamples.
3. **Resource-Capped Subprocess Sandbox (`specguard.sandbox`)**: Executes old and new function versions in isolated subprocesses with per-call timeouts and memory caps.
4. **Cross-Module Call Graph & Contract Checker (`specguard.call_graph`)**: Builds a repository-wide directed call graph using `AST` + `NetworkX`, computes transitive blast radius and hop distances, checks `try/except` exception handling along call paths, and flags signature/return-type contract breaks.
5. **SQL Scale-Cliff Simulator (`specguard.sql_analyzer`)**: Extracts SQL queries from modified functions, simulates small vs. scaled synthetic tables, inspects `EXPLAIN QUERY PLAN` for full table scans, and suggests missing indexes.
6. **Verification History Store (`specguard.storage`)**: Persists verification runs and findings to `.specguard/history.db` (SQLite).
7. **AI Root-Cause Explainer (`specguard.ai_explainer`)**: Provider-agnostic explainer supporting `GEMINI_API_KEY` (Google Gemini), `GROQ_API_KEY` (Groq), or a deterministic offline fallback.
8. **3-Panel Interactive Dashboard (`specguard.dashboard`)**: Visualizes the Blast-Radius Graph, Bug Replay (before/after), and SQL Scale-Cliff charts at `http://localhost:3000`.

## Quick Start

```bash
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

# Run full test suite
python -m unittest discover -s tests -v
```

## Docker & AWS Deployment Architecture
Build and run the containerized demo locally or on **AWS ECS Fargate / EC2**:

```bash
docker build -t specguard .
docker run -p 3000:3000 specguard
```

- **AWS ECS Fargate / EC2**: Runs the isolated verification worker and dashboard container with least-privilege IAM task roles.
- **AWS S3**: Archives counterexample reports and AST graph snapshots.
- **AWS RDS (PostgreSQL)**: Stores verification run history and benchmarks query plans against scaled tables.
