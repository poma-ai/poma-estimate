"""Scan code: the counts of one run in a single copyable line.

`PE1.<base64url(zlib(json))>.<crc32>`. The JSON holds aggregate counts
(per file-type group, plus how much of the folder was walked and measured): no file names, no
paths, and no figure computed from the counts. It is not encrypted; anyone can read it with
`poma_estimate.scancode.decode`. The checksum only catches copy-and-paste damage.
"""

from __future__ import annotations

import base64
import json
import re
import zlib

PREFIX = "PE1"
SCHEMA = "scan-4"  # adds measured distributions; earlier codes still decode
SCHEMAS = {"scan-1", "scan-2", "scan-3", "scan-4"}
_LEGACY_ONLY = {"difficulty_class", "difficulty_rule"}  # scan-2 fields: accepted when reading, dropped


def encode(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    body = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")
    return f"{PREFIX}.{body}.{zlib.crc32(raw):08x}"


MAX_CODE_CHARS = 20_000  # a real code is a few hundred characters
MAX_JSON_BYTES = 200_000  # decompressed; caps a crafted "zip bomb" code


def decode(code: str) -> dict:
    """Read a scan code as pasted: a leading "scan code:" and any whitespace or line breaks an email
    added are ignored. Raises ValueError for anything that is not an intact scan code."""
    if len(code) > 4 * MAX_CODE_CHARS:
        raise ValueError("scan code is too long")
    text = re.sub(r"(?m)^[ \t]*>+", "", code)  # e-mail reply markers on wrapped lines
    text = "".join(ch for ch in text if not ch.isspace() and ch not in _INVISIBLE)
    m = _CODE.search(text)  # the code inside whatever text was pasted around it
    if not m:
        raise ValueError("not a poma-estimate scan code")
    text = m.group(0)
    if len(text) > MAX_CODE_CHARS:
        raise ValueError("scan code is too long")
    parts = text.split(".")
    if not _B64URL.fullmatch(parts[1]) or not _HEX8.fullmatch(parts[2]):
        raise ValueError("scan code is damaged")
    try:
        d = zlib.decompressobj()
        raw = d.decompress(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)), MAX_JSON_BYTES + 1)
    except Exception as e:  # damaged base64 or zlib stream
        raise ValueError("scan code is damaged") from e
    if len(raw) > MAX_JSON_BYTES or d.unconsumed_tail:
        raise ValueError("scan code is too large")
    if not d.eof or d.unused_data:  # truncated stream, or bytes after its end
        raise ValueError("scan code is damaged")
    if f"{zlib.crc32(raw):08x}" != parts[2].lower():
        raise ValueError("scan code is damaged (checksum mismatch)")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ValueError("scan code is damaged") from e
    if not isinstance(payload, dict) or not isinstance(payload.get("schema"), str) or payload["schema"] not in SCHEMAS:
        raise ValueError("scan code has an unknown format")
    _check_shape(payload)
    for k in _LEGACY_ONLY:
        payload.pop(k, None)
    return payload


_B64URL = re.compile(r"[A-Za-z0-9_-]+")
_CODE = re.compile(PREFIX + r"\.[A-Za-z0-9_-]+\.[0-9a-fA-F]{8}")
_INVISIBLE = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"}
_RULE = re.compile(r"[a-z]+-[0-9]{1,4}")
_HEX8 = re.compile(r"[0-9a-fA-F]{8}")
_TEXT_KEYS = {"schema", "tool", "counts_schema"}
_FLAG_KEYS = {"complete", "walk_incomplete"}
_COUNT_KEYS = {"files_counted", "files_measured", "bytes_counted", "bytes_measured", "archives_not_measured",
               "files_dropped", "unreadable_folders", "ignored_files", "icloud_skipped", "cloud_skipped_bytes"}


def _count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _check_shape(payload: dict) -> None:
    """Only the fields a scan writes, with their types: counts are non-negative integers, the
    per-type groups and their fields are the ones measures.py defines, and the difficulty
    fields of a scan-2 code are checked and then dropped. Anything else is rejected."""
    from poma_estimate import measures as M
    for k, v in payload.items():
        if k in _TEXT_KEYS:
            ok = isinstance(v, str) and len(v) <= 32
        elif k in _FLAG_KEYS:
            ok = isinstance(v, bool)
        elif k in _COUNT_KEYS:
            ok = _count(v)
        elif k == "measured_distributions" and payload.get("schema") == "scan-4":
            from poma_estimate.detail_counts import valid_distributions
            ok = valid_distributions(v, _count)
        elif k == "counts":
            ok = isinstance(v, dict)
        elif k == "difficulty_class" and payload.get("schema") == "scan-2":
            ok = v is None or v in ("A", "B", "C", "D", "E")
        elif k == "difficulty_rule" and payload.get("schema") == "scan-2":
            ok = isinstance(v, str) and _RULE.fullmatch(v) is not None
        else:
            ok = False
        if not ok:
            raise ValueError(f"scan code has an unexpected field: {k[:32]!r}")
    groups = dict(M.GROUPS)
    for g, c in payload.get("counts", {}).items():
        allowed = {"files", "bytes", "unmeasured_files", "unmeasured_bytes", *M.FIELDS.get(g, []),
                   *(["started_minutes"] if payload.get("schema") == "scan-2" and g in ("audio", "video") else [])}
        if g not in groups or not isinstance(c, dict) or not all(k in allowed and _count(x) for k, x in c.items()):
            raise ValueError("scan code has unexpected counts")
