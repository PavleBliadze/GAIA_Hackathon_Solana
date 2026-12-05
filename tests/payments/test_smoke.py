import json
import sys

import pytest

from scripts import flitt_smoke


def prepare(env, monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["flitt_smoke.py", *args])
    monkeypatch.setattr(flitt_smoke, "ROOT", env.tmp_path)
    monkeypatch.setattr(flitt_smoke, "FlittClient", lambda credentials: env.rail)


def evidence(env):
    paths = list((env.tmp_path / "docs" / "evidence").glob("flitt_smoke_*.json"))
    assert len(paths) == 1
    return json.loads(paths[0].read_text(encoding="utf-8"))


def test_smoke_creates_both_checkouts(env, monkeypatch, capsys):
    prepare(env, monkeypatch, [])
    assert flitt_smoke.main() == 0
    result = evidence(env)
    assert len(result["results"]) == 2
    assert env.flitt.counts["/checkout/url"] == 2
    assert env.flitt.calls[0][1]["amount"] == 100
    assert env.flitt.calls[1][1]["verification"] == "Y"
    assert env.flitt.calls[1][1]["required_rectoken"] == "Y"
    assert "https://pay.flitt.com/checkout/" in capsys.readouterr().out


def test_smoke_recurring_and_timeout_evidence_keeps_order_id(env, monkeypatch, capsys):
    token = "abcd_PRIVATE_TOKEN"
    prepare(env, monkeypatch, ["--recurring", token])
    env.flitt.timeout_dispatch = True
    assert flitt_smoke.main() == 1
    saved = evidence(env)
    assert saved["attempts"][0]["order_id"].startswith("smoke_rec_")
    assert saved["attempts"][0]["amount"] == 50
    assert token not in json.dumps(saved)
    output = capsys.readouterr()
    assert token not in output.out + output.err
    assert env.flitt.counts["/recurring"] == 1


@pytest.mark.parametrize("mode", ["status", "reverse", "recurring"])
def test_smoke_modes_and_token_redaction(env, monkeypatch, capsys, mode):
    token = "abcd_PRIVATE_TOKEN"
    env.flitt.orders["smoke_order"] = {
        "order_id": "smoke_order", "merchant_id": 1549901, "order_status": "approved", "amount": 100,
        "currency": "GEL", "reversal_amount": 0, "rectoken": token, "response_status": "success",
    }
    args = ["--recurring", token] if mode == "recurring" else ["--" + mode, "smoke_order"]
    if mode == "reverse":
        args += ["--amount", "50"]
    prepare(env, monkeypatch, args)
    assert flitt_smoke.main() == 0
    saved = evidence(env)
    assert token not in json.dumps(saved)
    output = capsys.readouterr().out
    assert token not in output
    if mode in {"status", "reverse"}:
        assert "abcd…" in output
    if mode == "reverse":
        assert saved["results"][-1]["result"]["reversal_amount"] == 50
