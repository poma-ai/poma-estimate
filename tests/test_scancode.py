"""Scan code: the run's counts in one copyable line, nothing derived, no file names."""
import json
import zipfile

import pytest

from poma_estimate import scancode
from poma_estimate.output import scan_code
from poma_estimate.progressive import scan_progressive


def _folder(root):
    (root / "secret-client-name.txt").write_text("word " * 3000)
    (root / "notes.md").write_text("# a\n" + "x " * 200)
    with zipfile.ZipFile(root / "bundle.zip", "w") as z:
        z.writestr("inner-private.txt", "word " * 500)


def test_round_trip():
    payload = {"schema": scancode.SCHEMA, "counts": {"text": {"files": 2, "bytes": 30, "tokens": 9}}, "files_counted": 2}
    code = scancode.encode(payload)
    assert code.startswith("PE1.") and "\n" not in code and " " not in code
    assert scancode.decode(code) == payload


def test_corrupted_code_is_rejected():
    code = scancode.encode({"schema": scancode.SCHEMA, "counts": {}})
    bad = code[:-3] + ("0" if code[-3] != "0" else "1") + code[-2:]
    with pytest.raises(ValueError):
        scancode.decode(bad)
    with pytest.raises(ValueError):
        scancode.decode("XX9." + code[4:])


def test_saved_code_holds_counts_only_and_no_names(tmp_path, run_cli, saved_results, scan_json):
    _folder(tmp_path)
    out = run_cli(str(tmp_path))
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert lines[1].startswith("Estimated PrimeCut pages billed at current rates (not guaranteed): ") and lines[2].startswith("Estimated index4.ai distribution/difficulty index (submit this for custom pricing): ")  # headline contract
    saved, = saved_results.glob("*.json")
    code = json.loads(saved.read_text())["scan_code"]
    d = scancode.decode(code)
    j = scan_json(tmp_path)
    assert d["counts"] == j["counts"] and d["files_counted"] == j["files_counted"]
    blob = json.dumps(d)
    for leak in ("secret-client-name", "inner-private", str(tmp_path), "primecut", "index4ai", "units", "pages_raw", "difficulty", "estimate"):
        assert leak not in blob  # no names or paths, and nothing derived from the counts


def test_payload_has_no_derived_statistics(tmp_path):
    _folder(tmp_path)
    code = scan_code(*scan_progressive(tmp_path))
    assert "relative_error_95" not in scancode.decode(code)


def test_wrapped_or_prefixed_paste_still_decodes():
    payload = {"schema": scancode.SCHEMA, "counts": {"text": {"files": 1, "bytes": 3}}}
    code = scancode.encode(payload)
    pasted = "scan code: " + code[:20] + "\n  " + code[20:40] + " \r\n" + code[40:] + "\n"
    assert scancode.decode(pasted) == payload


def test_valid_checksum_but_wrong_shape_is_rejected():
    import base64, zlib
    for raw in (b"[1, 2]", b'{"schema": "other"}', b"not json"):
        body = base64.urlsafe_b64encode(zlib.compress(raw)).decode().rstrip("=")
        with pytest.raises(ValueError):
            scancode.decode(f"PE1.{body}.{zlib.crc32(raw):08x}")


def test_oversized_or_bomb_codes_are_rejected():
    import base64, zlib
    with pytest.raises(ValueError):
        scancode.decode("PE1." + "A" * (scancode.MAX_CODE_CHARS + 1) + ".00000000")
    raw = b'{"schema":"scan-1","pad":"' + b"x" * (scancode.MAX_JSON_BYTES + 10) + b'"}'
    body = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")
    assert len(body) < scancode.MAX_CODE_CHARS  # small code, huge payload
    with pytest.raises(ValueError):
        scancode.decode(f"PE1.{body}.{zlib.crc32(raw):08x}")


def _raw_code(raw: bytes, mangle=lambda b: b) -> str:
    import base64, zlib
    body = base64.urlsafe_b64encode(mangle(zlib.compress(raw))).decode().rstrip("=")
    return f"PE1.{body}.{zlib.crc32(raw):08x}"


def test_only_the_scan_shape_is_accepted():
    bad = [
        {"schema": "scan-1", "counts": {"folder-marker": {"path": "/folder-marker"}}},  # unknown group, text value
        {"schema": "scan-1", "counts": {"text": {"files": 1, "path": 3}}},  # unknown field
        {"schema": "scan-1", "counts": {"text": {"files": -1}}},  # negative
        {"schema": "scan-1", "counts": {"text": {"files": [[[1]]]}}},  # nesting
        {"schema": "scan-1", "counts": {}, "note": "hello"},  # unknown top-level key
        {"schema": "scan-1", "counts": {}, "complete": "yes"},  # wrong type
    ]
    for payload in bad:
        raw = json.dumps(payload).encode()
        with pytest.raises(ValueError):
            scancode.decode(_raw_code(raw))


def test_damaged_streams_are_rejected():
    raw = json.dumps({"schema": "scan-1", "counts": {}}).encode()
    for mangle in (lambda b: b[:-4], lambda b: b + b"garbage"):
        with pytest.raises(ValueError):
            scancode.decode(_raw_code(raw, mangle))
    good = _raw_code(raw)
    with pytest.raises(ValueError):
        scancode.decode(good.replace(".", ".+", 1))  # not base64url


def test_pasted_code_is_found_inside_email_text():
    payload = {"schema": scancode.SCHEMA, "counts": {"text": {"files": 1, "bytes": 3}}}
    code = scancode.encode(payload)
    a, b = code[:30], code[30:]
    for pasted in (f"Here it is: {code}. Thanks", f'"{code}"', f"<{code}>", f"`{code}`",
                   f"> {a}\n> {b}\n", f"scan code - {code}", f"{a}​{b}", f"{a}­{b}"):
        assert scancode.decode(pasted) == payload, pasted


def test_deeply_nested_code_is_rejected_cleanly():
    raw = b'{"schema":"scan-1","x":' + b"[" * 5000 + b"]" * 5000 + b"}"
    with pytest.raises(ValueError):
        scancode.decode(_raw_code(raw))


def test_empty_code_is_rejected():
    with pytest.raises(ValueError, match="scan code"):
        scancode.decode("")


def test_new_codes_are_scan_4_and_carry_no_difficulty_fields(tmp_path):
    _folder(tmp_path)
    code = scan_code(*scan_progressive(tmp_path))
    d = scancode.decode(code)
    assert d["schema"] == "scan-4" == scancode.SCHEMA
    assert not any("difficult" in k for k in d)


def test_scan_2_codes_still_decode_and_their_difficulty_fields_are_ignored():
    payload = {"schema": "scan-2", "counts": {"video": {"files": 1, "bytes": 5, "minutes": 3, "started_minutes": 3}},
               "files_counted": 1, "difficulty_class": "B", "difficulty_rule": "difficulty-1"}
    d = scancode.decode(scancode.encode(payload))
    assert d["schema"] == "scan-2" and "difficulty_class" not in d and "difficulty_rule" not in d
    assert d["counts"]["video"]["minutes"] == 3


def test_scan_1_codes_still_decode():
    payload = {"schema": "scan-1", "counts": {"text": {"files": 2, "bytes": 30, "tokens": 9}}, "files_counted": 2,
               "complete": True}
    assert scancode.decode(scancode.encode(payload)) == payload


def test_difficulty_fields_are_not_accepted_in_scan_3_or_scan_1():
    for schema in ("scan-3", "scan-1"):
        raw = json.dumps({"schema": schema, "counts": {}, "difficulty_class": "A"}).encode()
        with pytest.raises(ValueError):
            scancode.decode(_raw_code(raw))
    raw = json.dumps({"schema": "scan-2", "counts": {}, "difficulty_class": "Z"}).encode()
    with pytest.raises(ValueError):
        scancode.decode(_raw_code(raw))
