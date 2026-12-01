"""The index4.ai distribution: how the page count and the files split over seven kinds.

Per kind: its share of the page count, and its difficulty index averaged over its files weighted by
their pages. Archive members count in their own kind. Everything is summed per file, so a sampled
run scales like the units do."""

from __future__ import annotations

# (key, label) in order of definition
KINDS = [
    ("text_pdf", "Text PDF"),
    ("scanned_pdf", "Scanned PDF"),
    ("office", "Office"),
    ("presentations", "Presentations"),
    ("text", "Text"),
    ("images", "Images"),
    ("audio_video", "Audio & video"),
]
LABELS = dict(KINDS)


def kind_of(ext: str, detail: dict | None = None, file_kind: str | None = None) -> str:
    """The KINDS key of one file that is not an archive (routing: difficulty.route)."""
    from poma_estimate import difficulty as B
    from poma_estimate import measures as M
    d = detail or {}
    return B.route(M.group_of(ext, file_kind or d.get("kind")), d, None, ext)[1]


def member_kind(ext: str) -> str:
    """Kind of an archive member or of a file not read, from its extension only."""
    from poma_estimate.difficulty import ext_file_kind
    return kind_of(ext, {}, ext_file_kind(ext))


def split(ext: str, detail: dict | None, units: float, file_kind: str | None = None) -> dict[str, tuple[float, float, float]]:
    """{kind: (pages, files, pages x difficulty index)} of one file. An archive splits over the kinds
    of the files inside (`archive_index` in its detail: kind -> row -> [pages, files]); other files
    are one file of one kind."""
    from poma_estimate.difficulty import INDEX, index_of
    d = detail or {}
    if d.get("kind") == "archive" or file_kind == "archive":
        parts = d.get("archive_index") or {"text_pdf": {"pdf_text_11": [1.0, 1.0]}}
        total = sum(p for rows in parts.values() for p, _ in rows.values())
        k = units / total if total else 0.0
        return {kind: (k * sum(p for p, _ in rows.values()), sum(f for _, f in rows.values()),
                       k * sum(p * INDEX[r] for r, (p, _) in rows.items())) for kind, rows in parts.items()}
    return {kind_of(ext, d, file_kind): (units, 1.0, units * index_of(ext, d, units, file_kind))}


def split_unread(ext: str, units: float) -> dict[str, tuple[float, float, float]]:
    from poma_estimate.difficulty import INDEX, member_kind as row_of
    from poma_estimate.scan import _classify
    if _classify(ext) == "archive":
        return split(ext, {"kind": "archive"}, units)
    return {member_kind(ext): (units, 1.0, units * INDEX[row_of(ext, units)])}


def shares(kinds: dict[str, dict]) -> list[dict]:
    """[{kind, share_pct, share_text, difficulty, pages, files}] for kinds with pages, largest first.

    Shares of 1% or more are whole percents (largest remainder over those kinds, so they add up to
    the whole percent of their combined share); a smaller share keeps one decimal ("0.4"), or
    prints "<0.1" below a tenth of a percent. The shown shares can therefore add up to a little
    more than 100."""
    live = {k: v for k, v in kinds.items() if v.get("pages", 0) > 0 and k in LABELS}
    total = sum(v["pages"] for v in live.values())
    if total <= 0:
        return []
    raw = {k: 100.0 * v["pages"] / total for k, v in live.items()}
    big = [k for k in raw if raw[k] >= 1]
    order = [k for k, _ in KINDS]
    pct = {k: int(raw[k]) for k in big}
    target = round(sum(raw[k] for k in big))
    for k in sorted(big, key=lambda k: (-(raw[k] - pct[k]), order.index(k)))[: max(0, target - sum(pct.values()))]:
        pct[k] += 1
    out = []
    for k in live:
        if k in pct:
            text, num = f"{pct[k]}%", pct[k]
        elif raw[k] < 0.05:
            text, num = "<0.1%", round(raw[k], 4)
        elif round(raw[k], 1) >= 1.0:
            text, num = "1%", 1
        else:
            text, num = f"{raw[k]:.1f}%", round(raw[k], 1)
        out.append({"kind": LABELS[k], "share_pct": num, "share_text": text, "key": k,
                    "difficulty": live[k].get("ipages", 0.0) / live[k]["pages"],
                    "pages": live[k]["pages"], "files": live[k]["files"], "_raw": raw[k]})
    out.sort(key=lambda r: (-r["_raw"], order.index(r["key"])))
    for r in out:
        del r["_raw"]
    return out


def fmt_index(x: float) -> str:
    """Two decimals, no leading zero: '.33', '.05', '1'."""
    t = f"{x:.2f}"
    return "1" if t == "1.00" else t[1:] if t.startswith("0.") else t
