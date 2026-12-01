"""The index4.ai line: files and storage as they would be uploaded, computed per file by its own rule."""
import zipfile
from pathlib import Path

from poma_estimate import measures as M
from poma_estimate.credit_math import credits_for
from poma_estimate.progressive import scan_progressive


def _fixture(root: Path) -> dict:
    """A small mixed folder; returns what each product's rule should count, worked out by hand."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "dense.txt").write_text("word " * 6000)  # ~6,000 tokens: more than one page
    for i in range(3):
        (root / f"small{i}.md").write_text("# note\n" + "x " * 50)
    with zipfile.ZipFile(root / "bundle.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", "word " * 3000)
        z.writestr("b.md", "short")
        z.writestr("c.unknownext", "ignored")
    (root / "notes.unknownext").write_text("not a supported type")
    inner = {"a.txt": len("word " * 3000), "b.md": len("short")}
    plain = [p for p in root.iterdir() if p.suffix in (".txt", ".md")]
    return {
        "index4ai_files": len(plain) + len(inner),
        "index4ai_bytes": sum(p.stat().st_size for p in plain) + sum(inner.values()),
    }


def test_both_counts_bottom_up_on_the_same_folder(tmp_path):
    want = _fixture(tmp_path)
    report, est = scan_progressive(tmp_path, workers=2)
    assert est.complete
    # PrimeCut: per file max(pages, 1,000-token blocks), summed
    pc = 0
    for r in report.results:
        if r.detail.get("kind") == "archive":
            pc += r.band.expected
        else:
            pc += credits_for(int(r.detail.get("pages") or 1), int(r.detail["tokens_expected"]))
    assert est.expected == pc
    # index4.ai: files and bytes as uploaded (archive contents, since archives must be unpacked)
    i4 = M.index4ai_totals(est.counts)
    assert (i4["files"], i4["bytes"]) == (want["index4ai_files"], want["index4ai_bytes"])
    assert i4["exact"]


def test_figures_move_independently(tmp_path):
    """Same PrimeCut pages, different index4.ai files: one is not a factor of the other."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "one.txt").write_text("word " * 4500)  # one file, 5 PrimeCut pages
    for i in range(5):
        (b / f"p{i}.txt").write_text("word " * 10)  # five files, 1 page each
    _, ea = scan_progressive(a)
    _, eb = scan_progressive(b)
    assert ea.expected == eb.expected == 5
    assert M.index4ai_totals(ea.counts)["files"] == 1 and M.index4ai_totals(eb.counts)["files"] == 5


def test_unlisted_archive_counts_as_itself_and_is_flagged():
    counts = {"archive": {"files": 2, "bytes": 300, "contained_files": 4, "contained_bytes": 1000,
                          "unlisted_files": 1, "unlisted_bytes": 200, "unmeasured_files": 0, "unmeasured_bytes": 0},
              "text": {"files": 3, "bytes": 30, "tokens": 9, "unmeasured_files": 0, "unmeasured_bytes": 0}}
    i4 = M.index4ai_totals(counts)
    assert (i4["files"], i4["bytes"], i4["archives_counted_as_one_file"]) == (8, 1230, 1)
    assert not i4["exact"]


def test_unlisted_archive_file_is_one_index4ai_file_of_its_size(tmp_path):
    from poma_estimate.scan import estimate_one
    p = tmp_path / "bad.zip"
    p.write_bytes(b"PK\x03\x04garbage")
    r = estimate_one(p)
    g, m = M.counts_for_result(r)
    assert g == "archive" and M.index4ai_counts(g, m) == (1, r.size_bytes)




def test_nested_archive_marks_index4ai_approximate(tmp_path):
    import io
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        for i in range(20):
            z.writestr(f"n{i}.txt", "word " * 50)
    with zipfile.ZipFile(tmp_path / "outer.zip", "w") as z:
        z.writestr("a.txt", "word " * 50)
        z.writestr("inner.zip", inner.getvalue())
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    assert i4["files"] == 2 and not i4["exact"] and i4["archives_counted_as_one_file"] == 1


def test_misnamed_file_does_not_take_archive_bytes(tmp_path):
    """A PDF named .zip next to a real zip of the same size class: each file's bytes stay its own."""
    (tmp_path / "renamed.zip").write_bytes(b"%PDF-1.4\n" + b"%" * 400 + b"\n%%EOF\n")
    with zipfile.ZipFile(tmp_path / "real.zip", "w") as z:
        z.writestr("a.txt", "x" * 350)
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    rows = [M.index4ai_counts(*M.counts_for_result(r)) for r in report.results]
    assert i4["bytes"] == sum(b for _, b in rows) and i4["files"] == sum(f for f, _ in rows)


def test_sampled_regular_files_with_resolved_archives_stay_exact():
    from types import SimpleNamespace
    from poma_estimate.output import index4ai_figure
    counts = {"archive": {"files": 1, "bytes": 100, "contained_files": 2, "contained_bytes": 50},
              "text": {"files": 2500, "bytes": 375_000}}
    est = SimpleNamespace(counts=counts, complete=False, archives_pending=0, files_dropped=0)
    rep = SimpleNamespace(walk_incomplete=False, unreadable_dirs=0)
    assert index4ai_figure(rep, est)["exact"]
    est.archives_pending = 3
    assert not index4ai_figure(rep, est)["exact"]
    est.archives_pending, est.files_dropped = 0, 1
    assert not index4ai_figure(rep, est)["exact"]


def test_unlisted_archive_bytes_follow_walk_sizes():
    """Sampled unlistable archives: their fallback bytes come from the walk sizes of the stratum,
    not the sample's sizes times N/n."""
    from poma_estimate import progressive as pg
    from poma_estimate.credit_math import CreditBand
    from poma_estimate.scan import FileResult, ScanReport
    ents = [pg.Entry(Path(f"t{i}.tar"), "tar", 1_000_000 + (i * 40_000 if i >= 3 else 0)) for i in range(10)]
    key = ("tar", pg._bucket(1_000_000))
    res = [FileResult(path=e.path, ext="tar", size_bytes=e.size, band=CreditBand(1, 1, 1),
                      detail={"kind": "archive", "archive_toc": "unreadable", "pages": 1})
           for e in ents[:3]]
    est = pg.combine({key: ents}, {key: res}, {}, "s", 0.0, ScanReport())
    assert est.counts["archive"]["unlisted_bytes"] == sum(e.size for e in ents)
    assert est.archives_pending == 7




def test_zip64_member_size_is_not_trusted(tmp_path):
    p = tmp_path / "big.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("events.log", "x" * 10)
    raw = bytearray(p.read_bytes())
    cd = raw.rfind(b"PK\x01\x02")
    raw[cd + 24:cd + 28] = b"\xff\xff\xff\xff"  # per-member ZIP64 sentinel: real size lives in the extra field
    p.write_bytes(bytes(raw))
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    assert i4["bytes"] != 0xFFFFFFFF and not i4["exact"] and i4["archives_counted_as_one_file"] == 1


def test_index4ai_files_not_lost_to_per_group_rounding():
    from poma_estimate import progressive as pg
    from poma_estimate.credit_math import CreditBand
    from poma_estimate.scan import FileResult, ScanReport
    ents = [pg.Entry(Path(f"f{i}.txt"), "txt", 100) for i in range(1001)]
    key = ("txt", pg._bucket(100))
    res = [FileResult(path=e.path, ext="txt", size_bytes=100, band=CreditBand(1, 1, 1),
                      detail={"kind": "pdf" if i % 2 else "text", "pages": 1, "tokens_expected": 10})
           for i, e in enumerate(ents[:4])]
    est = pg.combine({key: ents}, {key: res}, {}, "s", 0.0, ScanReport())
    from types import SimpleNamespace
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(SimpleNamespace(walk_incomplete=False, unreadable_dirs=0), est)
    assert (i4["files"], i4["bytes"]) == (1001, 100_100)


def test_unreadable_file_row_band_matches_its_pages(tmp_path, scan_json):
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4\n" + b"\0" * 600_000)
    d = scan_json(tmp_path)
    f = d["files"][0]
    b = f["units_raw"]
    assert b["low"] <= b["expected"] <= b["high"] and b["expected"] > 0




def test_zip_with_repeated_paths_counts_the_last_entry(tmp_path):
    import warnings
    p = tmp_path / "updated.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate name, which is the point
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("a.txt", "old " * 1000)
            z.writestr("a.txt", "new")
            z.writestr("b.md", "bb")
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    assert (i4["files"], i4["bytes"], i4["exact"]) == (2, 5, True)




def test_unreadable_row_band_never_below_one_page(tmp_path, scan_json):
    (tmp_path / "tiny.pdf").write_bytes(b"%PDF-1.4\n" + b"\0" * 2000)
    b = scan_json(tmp_path)["files"][0]["units_raw"]
    assert b["low"] >= 1


def test_zip_legacy_names_are_not_merged(tmp_path):
    """Names without the UTF-8 flag are CP437: distinct names must stay distinct."""
    p = tmp_path / "legacy.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("éx.txt", "a" * 10)  # zipfile sets the UTF-8 flag for non-ASCII names...
        z.writestr("äx.txt", "b" * 100)
    raw = bytearray(p.read_bytes())
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):  # ...so rewrite them as a legacy CP437 archive
        i = raw.find(sig)
        while i >= 0:
            off = 6 if sig == b"PK\x03\x04" else 8
            flags = int.from_bytes(raw[i + off:i + off + 2], "little") & ~0x800
            raw[i + off:i + off + 2] = flags.to_bytes(2, "little")
            i = raw.find(sig, i + 4)
    raw = bytes(raw).replace("é".encode(), "é".encode("cp437") + b"_").replace("ä".encode(), "ä".encode("cp437") + b"_")
    p.write_bytes(raw)
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    assert (i4["files"], i4["bytes"]) == (2, 110)


def _rep(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(walk_incomplete=False, unreadable_dirs=0, **kw)


def _est(counts, kinds=None):
    from types import SimpleNamespace
    return SimpleNamespace(counts=counts, complete=True, archives_pending=0, files_dropped=0,
                           index_kinds=kinds or {})


L2 = "Estimated index4.ai distribution/difficulty index (submit this for custom pricing): "


def test_line_singular_and_plural():
    from poma_estimate.output import index4ai_line
    assert index4ai_line(_rep(), _est({"text": {"files": 1, "bytes": 3}})) == L2 + "1 file, 3 B"
    est = _est({"text": {"files": 10, "bytes": 13_300_000}}, {"text": {"pages": 40.0, "files": 10.0, "ipages": 7.2}})
    assert index4ai_line(_rep(), est) == L2 + "10 files, 13.3 MB; Text 100%/.18"


def test_line_marks_inexact_with_a_tilde_and_keeps_the_archive_note_for_json():
    from poma_estimate.output import index4ai_index, index4ai_line
    est = _est({"archive": {"files": 2, "bytes": 30, "unlisted_files": 2, "unlisted_bytes": 30}})
    assert index4ai_line(_rep(), est) == L2 + "~2 files, ~30 B"
    assert index4ai_index(_rep(), est)["exact"] is False


def test_distribution_line_sorted_by_share():
    from poma_estimate.output import index4ai_line
    k = {"text_pdf": {"pages": 620.0, "files": 93.0, "ipages": 620 * 0.33},
         "scanned_pdf": {"pages": 250.0, "files": 100.0, "ipages": 250 * 0.55},
         "office": {"pages": 130.0, "files": 10.4, "ipages": 130 * 0.18}}
    est = _est({"pdf": {"files": 120, "bytes": 85_000_000}}, k)
    assert index4ai_line(_rep(), est) == (L2 + "120 files, 85.0 MB; Text PDF 62%/.33, Scanned PDF 25%/.55, Office 13%/.18")


def test_seven_kinds_in_order_of_definition():
    from poma_estimate import distribution as D
    assert [l for _, l in D.KINDS] == ["Text PDF", "Scanned PDF", "Office", "Presentations", "Text", "Images",
                                       "Audio & video"]


def test_shares_use_largest_remainder_and_omit_empty_kinds():
    from poma_estimate import distribution as D
    rows = D.shares({"text_pdf": {"pages": 1.0, "files": 1.0}, "scanned_pdf": {"pages": 1.0, "files": 1.0},
                     "office": {"pages": 1.0, "files": 1.0}, "text": {"pages": 0.0, "files": 0.0}})
    assert sum(r["share_pct"] for r in rows) == 100 and len(rows) == 3
    assert sorted(r["share_pct"] for r in rows) == [33, 33, 34]


def test_a_small_share_keeps_a_decimal_and_a_tiny_one_prints_less_than():
    from poma_estimate import distribution as D
    rows = {r["kind"]: r for r in D.shares({"text_pdf": {"pages": 100_000.0, "files": 100.0},
                                           "text": {"pages": 400.0, "files": 400.0},
                                           "images": {"pages": 20.0, "files": 20.0}})}
    assert rows["Text"]["share_text"] == "0.4%" and rows["Images"]["share_text"] == "<0.1%"
    assert rows["Text PDF"]["share_text"] == "100%"  # whole percents add up to their combined share


def test_one_big_and_one_small_kind_are_both_shown():
    from poma_estimate.output import index4ai_line
    est = _est({"pdf": {"files": 500, "bytes": 5_000_000_000}},
               {"text_pdf": {"pages": 100_000.0, "files": 100.0, "ipages": 33_000.0},
                "text": {"pages": 400.0, "files": 400.0, "ipages": 72.0}})
    assert index4ai_line(_rep(), est) == L2 + "500 files, 5.0 GB; Text PDF 100%/.33, Text 0.4%/.18"


def test_index_format():
    from poma_estimate.distribution import fmt_index as f
    assert (f(0.33), f(1.0), f(0.05), f(0.999), f(0.18), f(0.5)) == (".33", "1", ".05", "1", ".18", ".50")


def test_the_index_of_a_kind_is_its_page_weighted_average():
    from poma_estimate import distribution as X
    rows = X.shares({"text_pdf": {"pages": 30.0, "files": 3.0, "ipages": 30 * 0.85 + 0.0},
                     "office": {"pages": 10.0, "files": 5.0, "ipages": 10 * 0.18}})
    assert {r["kind"]: round(r["difficulty"], 2) for r in rows} == {"Text PDF": 0.85, "Office": 0.18}


def test_kinds_by_extension_and_detail():
    from poma_estimate.distribution import kind_of
    assert kind_of("pdf", {"pages": 10, "ocr_pages_est": 9}) == "scanned_pdf"
    assert kind_of("pdf", {"pages": 10, "ocr_pages_est": 1}) == "text_pdf"
    assert kind_of("epub", {}) == "text_pdf"  # converted documents
    assert {kind_of("docx", {}), kind_of("xlsx", {})} == {"office"} and kind_of("pptx", {}) == "presentations"
    assert {kind_of("md", {}), kind_of("html", {}), kind_of("xml", {}), kind_of("txt", {}, "text")} == {"text"}
    assert kind_of("png", {"kind": "image"}) == "images" and kind_of("zzz", {}) == "images"
    assert {kind_of("mp3", {"kind": "audio"}), kind_of("mp4", {"kind": "video"})} == {"audio_video"}


def test_every_group_routes_the_same_in_both_modules():
    from poma_estimate import difficulty as B
    from poma_estimate import distribution as D
    from poma_estimate import measures as M
    probe = {"pdf": "pdf", "converted_docs": "epub", "word": "docx", "excel": "xlsx", "powerpoint": "pptx",
             "markdown": "md", "html": "html", "text": "txt", "xml": "xml", "image": "png", "audio": "mp3",
             "video": "mp4", "archive": "zip", "other": "zzz"}
    assert set(probe) == {g for g, _ in M.GROUPS}
    for group, ext in probe.items():
        kind = {"audio": "audio", "video": "video", "text": "text", "image": "image", "archive": "archive"}.get(group)
        assert M.group_of(ext, kind) == group or group == "other", (group, ext)
        row, index = B.route(group, {}, None, ext)
        assert row in B.INDEX and index in D.LABELS, group
        if group != "archive":
            assert B.kind_of(ext, {}, kind) == row and D.kind_of(ext, {}, kind) == index, group


def test_stdout_starts_with_two_lines_and_json_carries_the_figure(tmp_path, scan_json, run_cli):
    want = _fixture(tmp_path)
    out = run_cli(str(tmp_path))
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert len(lines) > 2 and lines[2].startswith(L2) and " files, " in lines[2]
    d = scan_json(tmp_path)
    assert (d["index4ai"]["files"], d["index4ai"]["bytes"], d["index4ai"]["exact"]) == (
        want["index4ai_files"], want["index4ai_bytes"], True)
    x = d["index4ai_index"]
    assert (x["files"], x["bytes"]) == (want["index4ai_files"], want["index4ai_bytes"])
    assert x["kinds"] and {"kind", "share_pct", "difficulty"} == x["kinds"][0].keys()
    assert d["total_units"] >= 6 and set(d["primecut_pages_estimate"]) == {"pages", "display"}


def test_zip_inside_zip_counts_the_inner_pdf_once(tmp_path):
    import io
    from poma_estimate.progressive import rough_units
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("doc.pdf", b"%PDF-1.4\n" + b"x" * 300_000)
    with zipfile.ZipFile(tmp_path / "outer.zip", "w") as z:
        z.writestr("inner.zip", inner.getvalue())
    report, est = scan_progressive(tmp_path)
    from poma_estimate.output import index4ai_figure
    i4 = index4ai_figure(report, est)
    assert i4["files"] == 1 and i4["archives_counted_as_one_file"] == 1
    import math
    assert est.expected == math.ceil(rough_units("pdf", len(inner.getvalue()))) == est.index_kinds["text_pdf"]["pages"]
    assert est.index_kinds["text_pdf"]["files"] == 1


def test_a_share_that_rounds_to_one_tenth_step_prints_as_one_percent():
    from poma_estimate import distribution as D
    rows = {r["kind"]: r for r in D.shares({"text_pdf": {"pages": 9960.0, "files": 10.0},
                                           "text": {"pages": 40.0, "files": 40.0}})}
    assert rows["Text"]["share_text"] == "0.4%"
    rows = {r["kind"]: r for r in D.shares({"text_pdf": {"pages": 99_040.0, "files": 10.0},
                                           "text": {"pages": 960.0, "files": 960.0}})}
    assert rows["Text"]["share_text"] == "1%"
