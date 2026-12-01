"""Difficulty index per kind of document: the table, the routing, archives, and sampled runs."""
import zipfile
from pathlib import Path

import pytest

from poma_estimate import difficulty as D
from poma_estimate import progressive as pg
from poma_estimate.credit_math import CreditBand
from poma_estimate.difficulty import _w
from poma_estimate.output import pages_figure, primecut_line
from poma_estimate.progressive import scan_progressive
from poma_estimate.scan import FileResult, ScanReport

L1 = "Estimated PrimeCut pages billed at current rates (not guaranteed): "


def test_table_values():
    assert D.INDEX == {"pdf_text_1": 0.85, "pdf_text_2_3": 0.67, "pdf_text_4_10": 0.49, "pdf_text_11": 0.33,
                       "pdf_scan": 0.55, "image": 0.45, "converted": 0.45, "presentation": 0.45,
                       "document": 0.18, "audio": 0.27, "video": 0.82, "other": 1.00}
    assert all(0 < v <= 1 for v in D.INDEX.values())


def test_kinds_from_extension_and_detail():
    assert D.kind_of("pdf", {"pages": 10, "ocr_pages_est": 2}, units=10) == "pdf_text_4_10"
    assert D.kind_of("pdf", {"pages": 10, "ocr_pages_est": 8}) == "pdf_scan"  # 80% of the pages: scanned
    assert D.kind_of("pdf", {"pages": 10, "ocr_pages_est": 7}) == "pdf_text_11"
    assert D.kind_of("pdf", {"pages": 4, "scanned": True}) == "pdf_scan"
    assert D.kind_of("png", {"kind": "image"}) == "image"
    for ext in ("docx", "xlsx", "md", "html", "txt", "xml", "csv"):
        assert D.kind_of(ext, {}, "text" if ext in ("txt", "csv") else None) == "document", ext
    assert D.kind_of("pptx", {}) == "presentation"
    assert D.kind_of("mp3", {"kind": "audio"}) == "audio" and D.kind_of("mp4", {"kind": "video"}) == "video"
    assert D.kind_of("epub", {}) == "converted" and D.kind_of("zzz", {}) == "other"


def test_text_pdf_row_follows_the_files_own_pages():
    for units, row in ((1, "pdf_text_1"), (2, "pdf_text_2_3"), (3, "pdf_text_2_3"), (4, "pdf_text_4_10"),
                       (10, "pdf_text_4_10"), (11, "pdf_text_11"), (None, "pdf_text_11")):
        assert D.text_pdf_kind(units) == row
        assert D.kind_of("pdf", {"pages": units or 50, "ocr_pages_est": 0}, units=units) == row
    assert D.pages_for("pdf", {"pages": 1, "ocr_pages_est": 0}, 1) == pytest.approx(_w(0.85))
    assert D.pages_for("pdf", {"pages": 100, "ocr_pages_est": 0}, 100) == pytest.approx(100 * _w(0.33))
    assert D.pages_unread("pdf", 2) == pytest.approx(2 * _w(0.67))
    assert D.pages_unread("zzz", 20) == pytest.approx(20 * _w(1.0))


def test_archive_members_use_their_own_rows():
    detail = {"kind": "archive", "archive_rows": {"pdf_text_11": 10.0, "document": 10.0}}
    assert D.pages_for("zip", detail, 20) == pytest.approx(10 * _w(0.33) + 10 * _w(0.18))


def test_zip_of_text_files_counts_as_documents(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z:
        z.writestr("a.txt", "word " * 3000)
    r = scan_progressive(tmp_path)[0].results[0]
    assert r.detail["archive_rows"] == {"document": r.detail["unpacked_units_est"]}
    assert D.pages_for(r.ext, r.detail, r.band.expected) == pytest.approx(r.band.expected * _w(0.18))


def test_unreadable_zip_counts_as_pdf_size_guess():
    d = {"kind": "archive", "archive_toc": "unreadable", "archive_rows": {"pdf_text_11": 3.0}}
    assert D.pages_for("zip", d, 4) == pytest.approx(4 * _w(0.33))


def test_run_total_is_the_sum_of_the_files(tmp_path):
    (tmp_path / "a.txt").write_text("word " * 20000)
    (tmp_path / "b.md").write_text("word " * 10000)
    _, est = scan_progressive(tmp_path)
    assert est.complete and est.pages_estimate == pytest.approx(_w(0.18) * est.expected)


def _stratum(n_total, n_meas):
    ents = [pg.Entry(Path(f"f{i}.txt"), "txt", 100) for i in range(n_total)]
    key = ("txt", pg._bucket(100))
    res = [FileResult(path=e.path, ext="txt", size_bytes=100, band=CreditBand(8, 10, 12),
                      detail={"kind": "text", "pages": 1, "tokens_expected": 10_000}) for e in ents[:n_meas]]
    return pg.combine({key: ents}, {key: res}, {}, "s", 0.0, ScanReport())


def test_sampled_run_scales_like_the_units():
    full, sample = _stratum(100, 100), _stratum(100, 5)
    assert full.expected == sample.expected == 1000
    assert full.pages_estimate == pytest.approx(1000 * _w(0.18)) == pytest.approx(sample.pages_estimate)


def test_unmeasured_files_are_counted_by_their_extension():
    ents = [pg.Entry(Path(f"f{i}.pdf"), "pdf", 3_000_000) for i in range(4)]
    key = ("pdf", pg._bucket(3_000_000))
    est = pg.combine({key: ents}, {}, {}, "walked", 0.0, ScanReport())
    assert est.pages_estimate == pytest.approx(_w(0.33) * est.expected)  # ~100 pages each: the 11+ row


def test_figure_is_never_above_the_page_count():
    from types import SimpleNamespace
    assert pages_figure(SimpleNamespace(expected=1000, pages_estimate=1500.0))["display"] == 1000
    assert pages_figure(SimpleNamespace(expected=1000, pages_estimate=None))["display"] == 1000


def test_line_is_one_number():
    from types import SimpleNamespace
    assert primecut_line(SimpleNamespace(expected=550, pages_estimate=350.0)) == L1 + "350"
    assert primecut_line(SimpleNamespace(expected=1500, pages_estimate=1234.4)) == L1 + "1,234"
    assert primecut_line(SimpleNamespace(expected=1, pages_estimate=0.6)) == L1 + "1"


def test_cli_first_line_and_json(tmp_path, run_cli, scan_json):
    (tmp_path / "a.txt").write_text("word " * 6000)
    lines = run_cli(str(tmp_path)).stdout.splitlines()
    assert len(lines) > 2 and lines[1].startswith(L1) and lines[1][len(L1):].replace(",", "").isdigit()
    assert lines[2].startswith("Estimated index4.ai distribution/difficulty index (submit this for custom pricing): ")
    d = scan_json(tmp_path)
    est = d["primecut_pages_estimate"]
    assert est["pages"] == est["display"] <= d["total_units"] and "primecut_pages_estimate" in d
    assert set(d["index4ai_index"]["kinds"][0]) == {"kind", "share_pct", "difficulty"}


def _text_pdf(pages: int) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(pages))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>"]
    font = "<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >>"
    for i in range(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {3 + pages + i} 0 R /Resources {font} >>")
    body = "BT /F1 10 Tf 40 750 Td " + " ".join("(" + "lorem ipsum dolor sit amet " * 4 + ") Tj 0 -12 Td" for _ in range(30)) + " ET"
    objs += [f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"] * pages
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode()
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()


def test_one_page_text_pdfs_use_detailed_units(tmp_path):
    for i in range(10):
        (tmp_path / f"p{i}.pdf").write_bytes(_text_pdf(1) + b"%" + str(i).encode())
    _, est = scan_progressive(tmp_path)
    assert est.expected == est.pages_estimate == 10
    assert pages_figure(est)["display"] == 10


def test_a_hundred_page_text_pdf_uses_detailed_units(tmp_path):
    (tmp_path / "long.pdf").write_bytes(_text_pdf(100))
    _, est = scan_progressive(tmp_path)
    assert est.expected == est.pages_estimate == 100


def test_sampled_text_pdfs_with_missing_features_scale_the_fallback():
    ents = [pg.Entry(Path(f"f{i}.pdf"), "pdf", 100) for i in range(100)]
    key = ("pdf", pg._bucket(100))
    res = [FileResult(path=e.path, ext="pdf", size_bytes=100, band=CreditBand(2, 2, 2),
                      detail={"kind": "pdf", "pages": 2, "ocr_pages_est": 0}) for e in ents[:4]]
    est = pg.combine({key: ents}, {key: res}, {}, "s", 0.0, ScanReport())
    assert est.expected == 200 and est.pages_estimate == pytest.approx(200 * _w(0.67))


def test_converted_formats_have_their_own_row_whatever_their_kind():
    for ext, detail in (("ods", {}), ("ppt", {}), ("webp", {"kind": "image"}), ("epub", {}),
                        ("tiff", {"kind": "image", "n_frames": 4}), ("xls", {})):
        assert D.kind_of(ext, detail, units=5) == "converted", ext
        assert D.pages_unread(ext, 10) == pytest.approx(10 * _w(0.45)), ext
    assert D.kind_of("xlsx", {}) == "document" and D.kind_of("png", {"kind": "image"}) == "image"


def test_multi_page_tiff_is_counted_and_listed_by_one_route():
    from poma_estimate import distribution as X
    d = {"kind": "image", "n_frames": 6}
    assert D.kind_of("tiff", d) == "converted" and X.kind_of("tiff", d) == "text_pdf"


def test_hundred_small_ods_files(tmp_path):
    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P
    for i in range(100):
        ods = OpenDocumentSpreadsheet()
        t = Table(name="S")
        r = TableRow(); c = TableCell(); c.addElement(P(text=f"file {i}")); r.addElement(c); t.addElement(r)
        ods.spreadsheet.addElement(t)
        ods.save(str(tmp_path / f"s{i}.ods"))
    _, est = scan_progressive(tmp_path)
    assert est.complete and est.expected == 100
    assert est.pages_estimate == pytest.approx(100 * _w(0.45))


def test_sixteen_one_page_text_pdfs_print_the_detailed_sum(tmp_path, run_cli, scan_json):
    for i in range(16):
        (tmp_path / f"p{i}.pdf").write_bytes(_text_pdf(1) + b"%" + str(i).encode())
    d = scan_json(tmp_path)
    assert d["primecut_pages_estimate"] == {"pages": 16, "display": 16}
    assert all(r["detail"]["page_estimate"] == {"method": "detailed_pdf"} for r in d["files"])
    first = run_cli(str(tmp_path)).stdout.splitlines()[1]
    assert first == L1 + "16"


def test_twenty_six_markdown_files_print_fourteen(tmp_path):
    for i in range(26):
        (tmp_path / f"n{i}.md").write_text(f"# note {i}\n" + "word " * 50)
    _, est = scan_progressive(tmp_path)
    assert est.expected == 26 and pages_figure(est)["display"] == round(26 * _w(0.18)) == 14


def test_the_figure_rounds_half_up_is_plain_and_capped():
    from types import SimpleNamespace
    assert pages_figure(SimpleNamespace(expected=40, pages_estimate=14.5))["display"] == 15
    assert pages_figure(SimpleNamespace(expected=123456, pages_estimate=98765.4))["display"] == 98765
    assert pages_figure(SimpleNamespace(expected=16, pages_estimate=17.0))["display"] == 16
