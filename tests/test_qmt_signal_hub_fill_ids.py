# coding=utf-8
"""qmt_signal_hub 成交号去重与历史无号行认领回归。"""
import csv
import datetime
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HUB_PATH = ROOT / "projects" / "Project_16_LightGBM股票大师" / "qmt_signal_hub.py"
spec = importlib.util.spec_from_file_location("qmt_signal_hub_fill_ids_under_test", str(HUB_PATH))
HUB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(HUB)

FID_A = "a" * 64
FID_B = "b" * 64
TODAY = datetime.datetime.now().strftime("%Y-%m-%d")


def _v3_fill_id(code, trade_day, trade_id, account_id="67014907"):
    payload = repr((
        "p16.fill.v3", str(account_id), str(code),
        str(trade_day), str(trade_id),
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _fill(fill_id=None, code="605155.SH", side="BUY", vol=400, price=11.02):
    item = {"code": code, "side": side, "vol": vol, "price": price}
    if fill_id is not None:
        item["fill_id"] = fill_id
    return item


def _write_legacy(path, code="605155.SH", side="BUY", vol=400, price=11.02):
    cols = HUB.LEDGER_COLS["g2"]
    values = {
        "time": TODAY + " 09:55:00",
        "account_id": "67014907",
        "code": code,
        "side": side,
        "vol": vol,
        "price": price,
        "order_id": "",
        "remark": "exec:legacy",
        "reason": "exec_shell",
    }
    text = ",".join(cols) + "\n" + ",".join(str(values[c]) for c in cols) + "\n"
    path.write_bytes(text.encode("utf-8"))
    return cols


def _rows(path):
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_different_fill_ids_with_same_signature_append_twice_and_retry_is_idempotent(tmp_path):
    ledger = tmp_path / "g2_trade_log.csv"
    fills = [_fill(FID_A), _fill(FID_B)]

    assert HUB.append_ledger(str(ledger), "g2", "67014907", fills, "sid-1") == 2
    rows = _rows(ledger)
    assert len(rows) == 2
    assert [row["order_id"] for row in rows] == ["fid=" + FID_A, "fid=" + FID_B]

    before = ledger.read_bytes()
    assert HUB.append_ledger(str(ledger), "g2", "67014907", fills, "sid-1") == 0
    assert ledger.read_bytes() == before


def test_legacy_client_without_fill_id_keeps_signature_deduplication(tmp_path):
    ledger = tmp_path / "g2_trade_log.csv"

    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill()], "sid-1") == 1
    before = ledger.read_bytes()
    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill()], "sid-1") == 0
    assert ledger.read_bytes() == before


def test_legacy_row_is_claimed_once_without_rewriting_ledger_bytes(tmp_path):
    ledger = tmp_path / "g2_trade_log.csv"
    _write_legacy(ledger)
    original = ledger.read_bytes()
    sidecar = Path(str(ledger) + ".fill_ids.json")

    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_A)], "sid-1") == 0
    assert ledger.read_bytes() == original
    assert sidecar.exists()

    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_A)], "sid-1") == 0
    assert ledger.read_bytes() == original

    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_B)], "sid-1") == 1
    assert ledger.read_bytes().startswith(original)
    rows = _rows(ledger)
    assert len(rows) == 2
    assert rows[1]["order_id"] == "fid=" + FID_B

    appended = ledger.read_bytes()
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", [_fill(FID_A), _fill(FID_B)], "sid-1") == 0
    assert ledger.read_bytes() == appended


@pytest.mark.parametrize("sidecar_text", [
    "{broken",
    json.dumps({"version": 1, "claims": [
        {"key": [TODAY, "605155.SH", "BUY", "400", "11.02"],
         "fill_ids": [FID_A, FID_B]}
    ]}),
])
def test_corrupt_or_overclaiming_sidecar_aborts_without_touching_ledger(tmp_path, sidecar_text):
    ledger = tmp_path / "g2_trade_log.csv"
    _write_legacy(ledger)
    before = ledger.read_bytes()
    Path(str(ledger) + ".fill_ids.json").write_text(sidecar_text, encoding="utf-8")

    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_A)], "sid-1") == -1
    assert ledger.read_bytes() == before


def test_sidecar_write_failure_returns_error_and_retry_is_safe(tmp_path, monkeypatch):
    ledger = tmp_path / "g2_trade_log.csv"
    _write_legacy(ledger)
    before = ledger.read_bytes()
    original_save = HUB._save_fill_claims

    monkeypatch.setattr(HUB, "_save_fill_claims", lambda path, claims: False)
    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_A)], "sid-1") == -1
    assert ledger.read_bytes() == before

    monkeypatch.setattr(HUB, "_save_fill_claims", original_save)
    assert HUB.append_ledger(str(ledger), "g2", "67014907", [_fill(FID_A)], "sid-1") == 0
    assert ledger.read_bytes() == before
    assert Path(str(ledger) + ".fill_ids.json").exists()


def test_mixed_claim_and_append_sidecar_failure_leaves_ledger_unchanged(
        tmp_path, monkeypatch):
    ledger = tmp_path / "g2_trade_log.csv"
    _write_legacy(ledger, vol=400)
    before = ledger.read_bytes()
    original_save = HUB._save_fill_claims

    monkeypatch.setattr(HUB, "_save_fill_claims", lambda path, claims: False)
    fills = [_fill(FID_A, vol=400), _fill(FID_B, vol=300)]
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == -1
    assert ledger.read_bytes() == before

    monkeypatch.setattr(HUB, "_save_fill_claims", original_save)
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == 1
    rows = _rows(ledger)
    assert [row["vol"] for row in rows] == ["400", "300"]
    assert rows[1]["order_id"] == "fid=" + FID_B
    assert ledger.read_bytes().startswith(before)


def test_claim_persisted_before_failed_ledger_append_is_retry_safe(
        tmp_path, monkeypatch):
    ledger = tmp_path / "g2_trade_log.csv"
    _write_legacy(ledger, vol=400)
    before = ledger.read_bytes()
    real_replace = HUB.os.replace
    failed = []

    def fail_ledger_replace(src, dst):
        if Path(dst) == ledger and not failed:
            failed.append(dst)
            raise OSError("ledger replace failed")
        return real_replace(src, dst)

    monkeypatch.setattr(HUB.os, "replace", fail_ledger_replace)
    fills = [_fill(FID_A, vol=400), _fill(FID_B, vol=300)]
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == -1
    assert ledger.read_bytes() == before
    assert Path(str(ledger) + ".fill_ids.json").exists()

    monkeypatch.setattr(HUB.os, "replace", real_replace)
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == 1
    rows = _rows(ledger)
    assert [row["vol"] for row in rows] == ["400", "300"]

    appended = ledger.read_bytes()
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == 0
    assert ledger.read_bytes() == appended


def test_v13_ledger_stays_eight_columns_and_carries_fill_id(tmp_path):
    ledger = tmp_path / "v13_trade_log.csv"

    assert HUB.append_ledger(
        str(ledger), "v13", "67014907", [_fill(FID_A)], "v13-sid") == 1
    with ledger.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == HUB.LEDGER_COLS["v13"]
    assert len(rows[0]) == 8
    assert len(rows[1]) == 8
    record = dict(zip(rows[0], rows[1]))
    assert record["order_id"] == "src=exec_shell|sid=v13-sid|fid=" + FID_A


def test_malformed_fill_id_aborts_before_any_write(tmp_path):
    ledger = tmp_path / "g2_trade_log.csv"
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", [_fill("not-a-fill-id")], "sid-1") == -1
    assert not ledger.exists()


def test_v3_trade_id_fill_ids_share_signature_and_both_append(tmp_path):
    ledger = tmp_path / "g2_trade_log.csv"
    id_a = _v3_fill_id("605155.SH", "20261217", "50023584")
    id_b = _v3_fill_id("605155.SH", "20261217", "50023585")
    assert id_a != id_b
    assert len(id_a) == 64
    fills = [
        _fill(id_a, vol=400, price=11.02),
        _fill(id_b, vol=400, price=11.02),
    ]

    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == 2
    rows = _rows(ledger)
    assert [row["order_id"] for row in rows] == [
        "fid=" + id_a, "fid=" + id_b]

    before = ledger.read_bytes()
    assert HUB.append_ledger(
        str(ledger), "g2", "67014907", fills, "sid-1") == 0
    assert ledger.read_bytes() == before
