# coding=utf-8
"""补记 V1.3 账本漏掉的 605155.SH BUY 400@11.02（2026-12-09）。

证据见 docs/reports/V13_账本补记605155_20261216.md。默认 dry-run；仅 --apply 写盘。
写入前在同目录生成时间戳备份和 qmt_trade_log.csv.restore_preview，校验后 os.replace。
"""
from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import os
import sys
import time
from pathlib import Path


DEFAULT_LEDGER = Path(
    r"D:\QuantLab\projects\Project_16_LightGBM股票大师\data\qmt_trade_log.csv"
)
FORBIDDEN_CLIENT_DIR = "国金证券QMT交易端"

HEADER = "time,code,side,vol,price,score,order_id,account_id"
EXPECTED_ACCOUNT = "67014907"
TARGET_CODE = "605155.SH"
CANDIDATE = (
    "2026-12-09 09:50:56,605155.SH,BUY,400,11.02,,"
    "src=exec_shell|sid=v13-20261209-394,67014907"
)
BASELINE_ANCHORS = (
    "2026-12-09 09:50:57,605155.SH,BUY,400,11.02,,"
    "src=exec_shell|sid=v13-20261209-394,67014907",
    "2026-12-09 09:51:03,605155.SH,BUY,300,11.02,,"
    "src=exec_shell|sid=v13-20261209-394,67014907",
    "2026-12-16 09:50:11,605155.SH,SELL,700,11.17,,"
    "src=exec_shell|sid=v13-20261216-4cb,67014907",
)
EXPECTED_BASELINE_NET = 0
EXPECTED_FINAL_NET = 400


class LedgerError(RuntimeError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _parse_csv_line(text: str, line_no: int) -> tuple[str, ...]:
    try:
        parsed = list(csv.reader([text], strict=True))
    except csv.Error as exc:
        raise LedgerError(f"line {line_no}: invalid CSV: {exc}") from exc
    if len(parsed) != 1 or len(parsed[0]) != 8:
        raise LedgerError(f"line {line_no}: expected exactly 8 CSV columns")
    return tuple(parsed[0])


def _decode_and_validate(data: bytes) -> tuple[str, list[bytes], list[tuple[int, str, tuple[str, ...]]]]:
    if data.startswith(b"\xef\xbb\xbf"):
        raise LedgerError("unexpected UTF-8 BOM")
    if b"\x00" in data:
        raise LedgerError("unexpected NUL byte")
    if not data.endswith(b"\r\n"):
        raise LedgerError("file must end with CRLF")
    without_crlf = data[:-2]
    if b"\n" in without_crlf.replace(b"\r\n", b""):
        raise LedgerError("bare LF detected; expected CRLF only")
    if b"\r" in without_crlf.replace(b"\r\n", b""):
        raise LedgerError("bare CR detected; expected CRLF only")
    try:
        data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise LedgerError(f"not strict UTF-8: {exc}") from exc

    raw_lines = without_crlf.split(b"\r\n")
    if len(raw_lines) < 2:
        raise LedgerError("ledger must contain a header and at least one data row")
    try:
        decoded_lines = [raw.decode("utf-8") for raw in raw_lines]
    except UnicodeDecodeError as exc:
        raise LedgerError(f"line decode failed: {exc}") from exc
    if decoded_lines[0] != HEADER:
        raise LedgerError(
            f"unexpected header: {decoded_lines[0]!r}; expected {HEADER!r}"
        )

    rows: list[tuple[int, str, tuple[str, ...]]] = []
    for line_no, (raw, decoded) in enumerate(
        zip(raw_lines[1:], decoded_lines[1:]), start=2
    ):
        fields = _parse_csv_line(decoded, line_no)
        if fields[7] != EXPECTED_ACCOUNT:
            raise LedgerError(
                f"line {line_no}: account_id={fields[7]!r}, expected {EXPECTED_ACCOUNT!r}"
            )
        rows.append((line_no, decoded, fields))
    return "\r\n".join(decoded_lines) + "\r\n", raw_lines, rows


def _count_exact(lines: list[bytes], expected: str) -> int:
    expected_raw = expected.encode("utf-8")
    return sum(raw == expected_raw for raw in lines[1:])


def _count_logic(rows: list[tuple[int, str, tuple[str, ...]]], expected: str) -> int:
    expected_fields = _parse_csv_line(expected, 0)
    return sum(fields == expected_fields for _, _, fields in rows)


def _net_volume(rows: list[tuple[int, str, tuple[str, ...]]]) -> int:
    net = 0
    for line_no, _, fields in rows:
        if fields[1] != TARGET_CODE:
            continue
        side = fields[2]
        try:
            volume = int(float(fields[3]))
        except ValueError as exc:
            raise LedgerError(f"line {line_no}: invalid volume {fields[3]!r}") from exc
        if side == "BUY":
            net += volume
        elif side == "SELL":
            net -= volume
        else:
            raise LedgerError(f"line {line_no}: unsupported side {side!r}")
    return net


def _validate_ledger(data: bytes) -> tuple[str, list[bytes], list[tuple[int, str, tuple[str, ...]]]]:
    text, raw_lines, rows = _decode_and_validate(data)
    exact_candidate = _count_exact(raw_lines, CANDIDATE)
    logical_candidate = _count_logic(rows, CANDIDATE)
    if exact_candidate not in (0, 1) or logical_candidate not in (0, 1) or exact_candidate != logical_candidate:
        raise LedgerError(
            "candidate row is present but is not one exact, unique CSV record "
            f"(exact={exact_candidate}, logical={logical_candidate})"
        )

    for anchor in BASELINE_ANCHORS:
        if _count_exact(raw_lines, anchor) != 1:
            raise LedgerError(f"expected baseline anchor is missing or duplicated: {anchor}")
    net = _net_volume(rows)
    expected_net = EXPECTED_FINAL_NET if exact_candidate == 1 else EXPECTED_BASELINE_NET
    if net != expected_net:
        raise LedgerError(
            f"net position for {TARGET_CODE} is {net}, expected {expected_net} "
            f"(candidate_count={exact_candidate})"
        )
    return text, raw_lines, rows


def _is_already_applied(data: bytes) -> bool:
    _, raw_lines, rows = _validate_ledger(data)
    return _count_exact(raw_lines, CANDIDATE) == 1 and _count_logic(rows, CANDIDATE) == 1


def _build_preview(original: bytes, ledger: Path) -> tuple[bytes, str, str]:
    if not original.endswith(b"\r\n"):
        raise LedgerError("cannot append: ledger does not end with CRLF")
    candidate_bytes = (CANDIDATE + "\r\n").encode("utf-8")
    preview = original + candidate_bytes

    _, raw_lines_before, _ = _validate_ledger(original)
    _, raw_lines_preview, rows_preview = _validate_ledger(preview)
    if _count_exact(raw_lines_preview, CANDIDATE) != 1:
        raise LedgerError("preview must contain the candidate row exactly once")
    if not preview.startswith(original):
        raise LedgerError("preview does not preserve original bytes as an exact prefix")
    if preview[len(original):] != candidate_bytes:
        raise LedgerError("preview suffix differs from the exact candidate CRLF row")
    if len(raw_lines_preview) != len(raw_lines_before) + 1:
        raise LedgerError("preview line count is not original + 1")
    old_lines = raw_lines_before[1:]
    new_lines = raw_lines_preview[1:]
    if new_lines[: len(old_lines)] != old_lines or new_lines[-1] != candidate_bytes[:-2]:
        raise LedgerError("existing rows changed or candidate row was not appended last")
    after_net = _net_volume(rows_preview)
    if after_net != EXPECTED_FINAL_NET:
        raise LedgerError(
            f"preview net position for {TARGET_CODE} is {after_net}, "
            f"expected {EXPECTED_FINAL_NET}"
        )

    before_text = "\r\n".join(raw.decode("utf-8") for raw in raw_lines_before) + "\r\n"
    after_text = "\r\n".join(raw.decode("utf-8") for raw in raw_lines_preview) + "\r\n"
    diff = "\n".join(
        difflib.unified_diff(
            before_text.splitlines(),
            after_text.splitlines(),
            fromfile=f"{ledger.name} (before)",
            tofile=f"{ledger.name} (preview)",
            lineterm="",
        )
    )
    return preview, diff, before_text


def _write_new_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        raise


def _validate_target_path(path: Path) -> Path:
    if not path.is_absolute():
        raise LedgerError("--ledger must be an absolute path")
    if path.name != "qmt_trade_log.csv":
        raise LedgerError("--ledger must point to qmt_trade_log.csv")
    normalized = os.path.normcase(os.path.normpath(str(path)))
    if FORBIDDEN_CLIENT_DIR.casefold() in normalized.casefold():
        raise LedgerError("refusing any path under the real-money trading client directory")
    if not path.is_file():
        raise LedgerError(f"ledger does not exist or is not a file: {path}")
    return path


def _print_summary(path: Path, original: bytes, preview: bytes, diff: str) -> None:
    _, before_lines, before_rows = _decode_and_validate(original)
    before_net = _net_volume(before_rows)
    _, after_lines, after_rows = _decode_and_validate(preview)
    after_net = _net_volume(after_rows)
    print(f"ledger={path}")
    print(f"encoding=utf-8; bom=absent; line_endings=CRLF; header_columns=8; account_id={EXPECTED_ACCOUNT}")
    print(f"rows_before={len(before_lines) - 1}; rows_after={len(after_lines) - 1}")
    print(f"sha256_before={_sha256(original)}")
    print(f"sha256_after={_sha256(preview)}")
    print(f"net_{TARGET_CODE}_before={before_net}; net_{TARGET_CODE}_after={after_net}")
    print(f"append_row={CANDIDATE}")
    print("--- unified diff (complete) ---")
    print(diff)
    print("--- end diff ---")


def _apply(path: Path, original: bytes, preview: bytes) -> Path:
    preview_path = path.with_name(path.name + ".restore_preview")
    if preview_path.exists():
        raise LedgerError(
            f"stale preview exists; inspect and resolve before applying: {preview_path}"
        )

    original_sha = _sha256(original)
    preview_sha = _sha256(preview)
    backup_stamp = time.strftime("%Y%m%d_%H%M%S")
    backup_path = path.with_name(
        f"{path.name}.bak_backfill_605155_20261216_{backup_stamp}"
    )
    _write_new_file(backup_path, original)
    if _sha256(backup_path.read_bytes()) != original_sha:
        raise LedgerError(f"backup hash mismatch: {backup_path}")
    print(f"backup={backup_path}")
    print(f"backup_sha256={original_sha}")

    _write_new_file(preview_path, preview)
    if _sha256(preview_path.read_bytes()) != preview_sha:
        raise LedgerError(f"preview hash mismatch: {preview_path}")
    _validate_ledger(preview_path.read_bytes())
    print(f"preview={preview_path}")
    print(f"preview_sha256={preview_sha}")

    if _sha256(path.read_bytes()) != original_sha:
        raise LedgerError("ledger changed after preview was built; refusing to replace")
    if _sha256(backup_path.read_bytes()) != original_sha:
        raise LedgerError("backup changed after preview was built; refusing to replace")
    if backup_path.read_bytes() != original:
        raise LedgerError("backup bytes differ from original; refusing to replace")

    os.replace(preview_path, path)
    final_bytes = path.read_bytes()
    if final_bytes != preview:
        raise LedgerError("post-replace byte verification failed")
    _, final_lines, final_rows = _validate_ledger(final_bytes)
    if _count_exact(final_lines, CANDIDATE) != 1:
        raise LedgerError("post-replace candidate count verification failed")
    if _net_volume(final_rows) != EXPECTED_FINAL_NET:
        raise LedgerError("post-replace net position verification failed")
    print(f"applied=true; final_sha256={_sha256(final_bytes)}; net_{TARGET_CODE}={_net_volume(final_rows)}")
    return backup_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill the missing 2026-12-09 BUY 400 for 605155.SH"
    )
    parser.add_argument(
        "--ledger",
        type=Path,
        default=DEFAULT_LEDGER,
        help=f"absolute ledger path (default: {DEFAULT_LEDGER})",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write backup + restore_preview and atomically replace the ledger",
    )
    args = parser.parse_args(argv)

    try:
        path = _validate_target_path(args.ledger)
        original = path.read_bytes()
        _validate_ledger(original)
        if _is_already_applied(original):
            _, raw_lines, _ = _decode_and_validate(original)
            print(f"mode={'APPLY' if args.apply else 'DRY-RUN'}")
            print(f"ledger={path}")
            print(
                f"already_applied=true; candidate_count={_count_exact(raw_lines, CANDIDATE)}; "
                f"net_{TARGET_CODE}=400"
            )
            print(f"sha256={_sha256(original)}; no file written")
            return 0

        preview, diff, _ = _build_preview(original, path)
        print(f"mode={'APPLY' if args.apply else 'DRY-RUN'}")
        _print_summary(path, original, preview, diff)
        if not args.apply:
            print("dry_run=true; no backup, preview, or ledger file written")
            return 0
        _apply(path, original, preview)
        return 0
    except (LedgerError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
