# SpecGuard Security Model

## What Is Protected
1. **CI Secrets Isolation (Two-Job Pattern):**
   - The `verify` job that checks out and executes Pull Request code runs with `permissions: contents: read` and **zero API secrets** in its environment.
   - The `explain` job that reads `GEMINI_API_KEY` / `GROQ_API_KEY` never checks out or executes PR code; it installs SpecGuard from `main` and processes `report.json` as untrusted data.
2. **Environment Scrubbing (Local & Docker Modes):**
   - Worker subprocesses are launched with a minimal environment (`PATH`, `PYTHONHASHSEED=0`, `HOME=<temp_dir>`), preventing untrusted code from reading parent API keys or tokens in `os.environ`.
3. **Container Isolation (Docker Mode `--sandbox docker`):**
   - Runs inside `python:3.12-slim` with `--network none`, `--read-only`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 128`, `--memory 512m`, `--cpus 1`, `--user 65534:65534`, and the repo mounted `:ro`.

## What Is NOT Protected
1. **Local Mode (`--sandbox local`):**
   - When Docker is unavailable, SpecGuard prints `WARNING: running PR code WITHOUT container isolation.` Local subprocesses have no filesystem or network sandboxing, and macOS does not reliably enforce `RLIMIT_DATA` / `RLIMIT_AS`.
2. **Container Escapes & Custom Images:**
   - Docker isolation relies on the host kernel/container runtime; passing a custom `--image` executes whatever dependencies are baked into that image.
3. **LLM Prompt Injection:**
   - PR titles and bodies are untrusted user input. `specguard explain` only annotates failures and never overrides a `FAIL` verdict unless `--trust-intent` is explicitly passed.
