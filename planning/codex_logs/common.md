## Common rules for this task (from Claude, the integrator)
- Repo: Ojakhi, a hackathon prototype (GAIA 2026, "Agentic Payments"). SANDBOX ONLY: fictional merchants, synthetic data, the public Flitt test merchant 1549901/"test". Never real money, never production credentials.
- Base commit 12851e0. Read `docs/contracts.md` FIRST — it is the binding interface. Also read `packages/security/__init__.py`, `packages/contracts/{config,db,svc}.py`, `fixtures/catalogs/catalog.json`.
- Python: use the existing venv by absolute path: `C:/Users/pavle.bliadze/Desktop/GAIA_hackathon/ojakhi/.venv/Scripts/python.exe` (Python 3.12; fastapi, uvicorn, httpx, pydantic 2, cryptography, mcp 1.30 (use mcp.server.fastmcp.FastMCP), pytest installed). Do NOT pip install anything; if you truly need a package, report it as a blocker.
- Run from the worktree root (it is the import root). First run `<venv python> scripts/gen_keys.py` to create local secrets/ (git-ignored) so the app can start.
- Persistence: `packages.contracts.db.DB` (SQLite, one file `data/<service>.db`; tests must use a tmp path). Service auth via `packages.contracts.svc.service_guard` / `ServiceClient`. Do not invent a different auth or signing scheme.
- Do NOT modify `packages/`, `fixtures/`, `scripts/gen_keys.py`, or `docs/contracts.md`. If the contract is wrong or ambiguous, follow the most sensible reading and list it under "Contract notes" in your final message.
- Windows host. Keep code simple, typed, readable; no over-engineering. Business-rule failures return 4xx JSON `{"detail":{"code","message"}}`.
- Tests: pytest, fast (<20 s total), no network (use `httpx.MockTransport` / FastAPI TestClient / monkeypatch). Run them and make them pass.
- Do not run git commit (Claude commits). Final message: files changed, how to run, test results (paste the pytest summary line), blockers, contract notes.
