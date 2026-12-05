Implemented the merchant service.

Files added: `apps/merchant/{main,models,service}.py` and `tests/merchant/{__init__,conftest,test_merchant}.py`.

Validation: **`56 passed in 4.42s`**. Uvicorn started on port 8102; `/health` returned `200 {"ok":true,"service":"merchant"}`.

Run from the worktree root:

```powershell
$python = 'C:/Users/pavle.bliadze/Desktop/GAIA_hackathon/ojakhi/.venv/Scripts/python.exe'
& $python -m pytest -q tests/merchant
& $python -m uvicorn apps.merchant.main:app --port 8102
```

Blockers: none. Missing fixture images return 404 as specified.

**Contract notes:**

- Search prefers direct matches, then reverse-substring fallback, so “ჩაიდანი” returns exactly five kettles without also matching tea.
- Idempotency keys are scoped to each operation/checkout endpoint.
- Tbilisi dates use UTC+04 because the venv lacks timezone data.
- Refund requests must match the completed order’s verified payment.

No commits created.