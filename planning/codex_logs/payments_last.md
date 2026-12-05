Implemented:

- `apps/payments/{main,flitt,store,service,reconciler}.py`
- `scripts/flitt_smoke.py`
- `tests/payments/`

Validation: **`56 passed in 3.33s`**. Uvicorn started; `/health` returned `{"ok":true,"service":"payments"}`.

Run from the worktree root:

```powershell
$py = 'C:/Users/pavle.bliadze/Desktop/GAIA_hackathon/ojakhi/.venv/Scripts/python.exe'
& $py -m pytest -q tests/payments
& $py -m uvicorn apps.payments.main:app --port 8104
& $py scripts/flitt_smoke.py
```

Set `OJK_RECONCILER=0` to disable background reconciliation. Live Flitt verification remains for Claude.

**Contract notes:** Refund IDs stay local; reversals are never resent. Unresolved refunds are serialized per payment. Exact grant retries remain read-only after expiry. Ambiguous hosted payments remain UNKNOWN until status resolves them.

**Blocker:** The subsequent full-suite run encountered zero free disk space (`26 passed, 36 errors` from storage failures). Sandbox policy rejected cleanup of this task’s temporary pytest folders as “blocked by policy.” No commit was created.