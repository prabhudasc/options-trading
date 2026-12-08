---
description: Workspace execution rules for zero-dte-options (Windows pytest sandbox rule)
---

# Workspace Rules — `zero-dte-options`

## Running Backend `pytest` on Windows
- **Always run `pytest` with `BypassSandbox: true` (outside the sandbox).**
  - Reason: Backend tests use `pytest-asyncio` and FastAPI `TestClient`, which initialize Python's Windows `ProactorEventLoop._make_self_pipe()` via a local `127.0.0.1` loopback `socketpair`. Inside the sandbox, `socket.accept()` blocks indefinitely and hangs the test runner.
- **Invoke the test binary directly (avoid `;` command chaining):**
  - Run `backend\.venv\Scripts\python.exe -m pytest -c backend\pyproject.toml backend\tests -q` (or target a specific test file under `backend\tests\...`) so prefix-based command approval works cleanly without re-prompting.
