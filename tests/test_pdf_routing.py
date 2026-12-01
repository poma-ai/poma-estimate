"""Synthetic PDFs exercise detailed estimates and explicit missing-input fallbacks."""

import importlib
import io
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, BooleanObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
from rich.console import Console

from poma_estimate import difficulty as D
from poma_estimate import progressive as pg
from poma_estimate import scancode
from poma_estimate.credit_math import CreditBand, credits_for
from poma_estimate.estimators import pdf
from poma_estimate.estimators.office import SHORT_TOKENS_EXPECTED, SHORT_TOKENS_HIGH, SHORT_TOKENS_LOW
from poma_estimate.output import render_json, render_table
from poma_estimate.scan import FileResult, ScanReport
from poma_estimate.tokenizer import count_tokens


@pytest.fixture(params=[None, "lf", "crlf", "wide-crlf"],
                ids=["no-pdftotext", "pdftotext-lf", "pdftotext-crlf", "pdftotext-wide-crlf"])
def system_pdftotext(request, monkeypatch):
    """Simulate host PDF tools with differing layout output, without installing one."""
    command = "pdftotext-simulation"
    which = shutil.which
    run = subprocess.run
    extract_text = pdf.extract_text

    def simulated_run(args, **kwargs):
        if args[0] != command:
            return run(args, **kwargs)
        text = extract_text(io.BytesIO(Path(args[-2]).read_bytes()))
        text = "\n".join(line.rstrip(" ") for line in text.split("\n"))
        text = text.replace("\x0c", "\n\x0c")
        if request.param == "wide-crlf":
            # Two spaces between words reproduce the Windows CI token counts:
            # 1,841 per dense page, or 1,843 with the extra clipping text.
            text = text.replace(" ", "  ")
        if request.param in {"crlf", "wide-crlf"}:
            text = text.replace("\n", "\r\n")
        return subprocess.CompletedProcess(args, 0, stdout=text.encode("utf-8"), stderr=b"")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "which", lambda name: (command if request.param else None)
                      if name == "pdftotext" else which(name))
        patch.setattr(subprocess, "run", simulated_run)
        # Discovery used to happen at import time. Exercise it with and without a tool.
        importlib.reload(pdf)
        yield
    importlib.reload(pdf)


def _write_pdf(path, pages, *, text_commands=None, image_commands="q 300 0 0 300 40 40 cm /Im Do Q\n",
               image_form_depth=0):
    """Each page specifies its text and number of image placements."""
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    image = DecodedStreamObject()
    image.set_data(b"\x80" * 100 * 100 * 3)
    image.update({NameObject("/Type"): NameObject("/XObject"),
                  NameObject("/Subtype"): NameObject("/Image"),
                  NameObject("/Width"): NumberObject(100),
                  NameObject("/Height"): NumberObject(100),
                  NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                  NameObject("/BitsPerComponent"): NumberObject(8)})
    image_ref = writer._add_object(image)
    image_xobjects = DictionaryObject({NameObject("/Im"): image_ref})
    for _ in range(image_form_depth):
        form = DecodedStreamObject()
        form.set_data(image_commands.encode("ascii"))
        form.update({NameObject("/Type"): NameObject("/XObject"),
                     NameObject("/Subtype"): NameObject("/Form"),
                     NameObject("/BBox"): ArrayObject([NumberObject(n) for n in (0, 0, 600, 800)]),
                     NameObject("/Resources"): writer._add_object(DictionaryObject({
                         NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
                         NameObject("/XObject"): image_xobjects}))})
        image_xobjects = DictionaryObject({NameObject("/Figure"): writer._add_object(form)})
        image_commands = "/Figure Do\n"
    for text, images in pages:
        page = writer.add_blank_page(width=600, height=800)
        resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        if images:
            resources[NameObject("/XObject")] = image_xobjects
        page[NameObject("/Resources")] = resources
        content = DecodedStreamObject()
        lines = [text[i:i + 100] for i in range(0, len(text), 100)]
        body = "BT /F1 10 Tf 40 750 Td\n" + "\n".join(f"({line}) Tj 0 -10 Td" for line in lines) + "\nET\n"
        if text_commands is not None:
            body = text_commands
        body += image_commands * images
        content.set_data(body.encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(path)


def _write_pattern_pdf(path, *, form_depth=0, stroke=False,
                       tile_commands="q 300 0 0 300 0 0 cm /Im Do Q"):
    """Fill a 600x600 region with four 300x300 image tiles on a 600x800 page."""
    _write_pdf(path, [("", 1)], image_form_depth=form_depth)
    writer = PdfWriter(clone_from=path)
    owner = writer.pages[0]
    for _ in range(form_depth):
        owner = owner["/Resources"]["/XObject"]["/Figure"].get_object()
    pattern = DecodedStreamObject()
    pattern.set_data(tile_commands.encode("ascii"))
    pattern.update({NameObject("/Type"): NameObject("/Pattern"),
                    NameObject("/PatternType"): NumberObject(1),
                    NameObject("/PaintType"): NumberObject(1),
                    NameObject("/TilingType"): NumberObject(1),
                    NameObject("/BBox"): ArrayObject([NumberObject(n) for n in (0, 0, 300, 300)]),
                    NameObject("/XStep"): NumberObject(300),
                    NameObject("/YStep"): NumberObject(300),
                    NameObject("/Resources"): owner["/Resources"]})
    owner[NameObject("/Resources")] = DictionaryObject({NameObject("/Pattern"): DictionaryObject({
        NameObject("/Tile"): writer._add_object(pattern)})})
    commands = (b"/Pattern CS /Tile SCN 300 w 150 150 300 300 re S" if stroke else
                b"/Pattern cs /Tile scn 0 0 600 600 re f")
    if form_depth:
        owner.set_data(commands)
    else:
        owner["/Contents"].set_data(commands)
    writer.write(path)


@pytest.mark.parametrize("pages", [1, 3, 12])
def test_text_pdf_uses_extracted_tokens_and_page_floor(tmp_path, pages):
    path = tmp_path / "text.pdf"
    _write_pdf(path, [("word " * 1200, 0)] * pages)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["pages"] == pages and d["ocr_pages_est"] == d["n_images_significant"] == 0
    assert est.pages_estimate == credits_for(pages, d["body_tokens_extracted"]) == result.band.expected
    assert est.pages_estimate > pages


def test_scanned_pdf_uses_existing_scan_and_image_parameters(tmp_path):
    path = tmp_path / "scanned.pdf"
    _write_pdf(path, [("", 1)] * 3)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["scanned"] and d["pages"] == d["ocr_pages_est"] == d["n_images_significant"] == 3
    assert d["tokens_expected"] == 3 * (pdf._SCANNED_PAGE_TOKEN_FLOOR + SHORT_TOKENS_EXPECTED)
    assert est.pages_estimate == result.band.expected == 3
    assert D.kind_of("pdf", d, units=3) == "pdf_scan"


def test_mixed_pdf_uses_text_scans_and_image_placements(tmp_path):
    path = tmp_path / "mixed.pdf"
    _write_pdf(path, [("word " * 1200, 2), ("", 1), ("word " * 1200, 1)])
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["pages"] == 3 and d["ocr_pages_est"] == 1 and not d["scanned"]
    assert d["n_images_significant"] == 4 and d["n_images_unique"] == 1
    tokens = d["body_tokens_extracted"] + pdf._SCANNED_PAGE_TOKEN_FLOOR + 4 * SHORT_TOKENS_EXPECTED
    assert d["tokens_expected"] == tokens
    assert est.pages_estimate == result.band.expected == credits_for(3, tokens)
    assert est.pages_estimate != pytest.approx(result.band.expected * D._w(D.index_of("pdf", d, result.band.expected)))
    payload = json.loads(render_json(report, est, path))
    assert payload["files"][0]["detail"]["page_estimate"] == {"method": "detailed_pdf"}
    assert payload["primecut_pages_estimate"]["pages"] == est.pages_estimate


@pytest.mark.parametrize("ocr_pages", [0, 2])
def test_sparse_pdf_uses_measured_ocr_pages_in_every_band(tmp_path, system_pdftotext, ocr_pages):
    path = tmp_path / "sparse.pdf"
    text = "example " * 28
    _write_pdf(path, [(text, 2)] * (3 - ocr_pages) + [("", 2)] * ocr_pages)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["pages"] == 3 and d["ocr_pages_est"] == ocr_pages and d["n_images_significant"] == 6
    assert 0 < d["body_tokens_extracted"] < 3 * 50
    for level, ocr_tokens, image_tokens in (("low", pdf._SCANNED_LOW_TOK, SHORT_TOKENS_LOW),
                                           ("expected", pdf._SCANNED_PAGE_TOKEN_FLOOR, SHORT_TOKENS_EXPECTED),
                                           ("high", pdf._SCANNED_HIGH_TOK, SHORT_TOKENS_HIGH)):
        tokens = d["body_tokens_extracted"] + ocr_pages * ocr_tokens + 6 * image_tokens
        assert d[f"tokens_{level}"] == tokens
        assert getattr(result.band, level) == credits_for(3, tokens)
    assert not d["scanned"]
    payload = json.loads(render_json(report, est, path))
    assert payload["primecut_pages_estimate"]["pages"] == est.pages_estimate == 3
    assert payload["files"][0]["detail"]["page_estimate"] == {"method": "detailed_pdf"}
    assert payload["counts"]["pdf"]["scanned_pages"] == ocr_pages
    assert payload["counts"]["pdf"]["scanned_files"] == 0


@pytest.mark.parametrize("padded_layout", [False, True], ids=["extracted", "layout"])
def test_layout_padding_does_not_hide_sparse_text_pages(tmp_path, monkeypatch, system_pdftotext, padded_layout):
    path = tmp_path / "labels.pdf"
    commands = "".join(
        f"BT /F1 10 Tf {40 + i * 50} {750 - i * 20} Td (Example label {i}) Tj ET\n"
        for i in range(8)
    )
    _write_pdf(path, [("", 2)], text_commands=commands)
    if padded_layout:
        padded = "\n".join(" " * (10 * i) + f"Example label {i}" for i in range(8)) + "\x0c"
        monkeypatch.setattr(pdf, "_extract_text", lambda data: padded)
    text = pdf._extract_text(path.read_bytes())
    assert len(" ".join(text.split())) < 200
    if padded_layout:
        assert len(text.strip()) >= 200
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["ocr_pages_est"] == 1 and d["scanned"] and d["approx"]
    assert d["n_images_significant"] == 2
    assert d["body_tokens_extracted"] == count_tokens(text)
    assert d["tokens_expected"] == count_tokens(text) + pdf._SCANNED_PAGE_TOKEN_FLOOR + 2 * SHORT_TOKENS_EXPECTED
    assert est.pages_estimate == result.band.expected == 2
    payload = json.loads(render_json(report, est, path))
    assert payload["primecut_pages_estimate"]["pages"] == 2
    assert payload["counts"]["pdf"]["scanned_pages"] == 1


@pytest.mark.parametrize("clip_operator", ["W", "W*"])
def test_clipped_thumbnails_do_not_add_description_tokens(tmp_path, system_pdftotext, clip_operator):
    path = tmp_path / "thumbnails.pdf"
    commands = f"q 40 40 40 40 re {clip_operator} n 300 0 0 300 40 40 cm /Im Do Q\n"
    _write_pdf(path, [("word " * 920, 1)] * 4, image_commands=commands)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["pages"] == 4 and d["ocr_pages_est"] == 0
    assert 3700 < d["body_tokens_extracted"] <= 4000
    assert d["n_images_significant"] == 0
    assert d["tokens_expected"] == d["body_tokens_extracted"]
    assert est.pages_estimate == result.band.expected == 4
    payload = json.loads(render_json(report, est, path))
    assert payload["primecut_pages_estimate"]["pages"] == 4
    assert payload["counts"]["pdf"]["images"] == 0
    assert payload["files"][0]["detail"]["page_estimate"] == {"method": "detailed_pdf"}


@pytest.mark.parametrize("commands,expected", [
    ("40 40 79 300 re W n", 0),
    ("40 40 80 300 re W n", 1),
    ("40 40 m 80 40 l 80 80 l 40 80 l h W n", 0),
    ("40 40 m 340 40 l 40 340 l h W n", 1),
    ("40 40 m 40 340 l 340 40 l h W n", 1),
    ("40 40 40 40 re W S", 0),
    ("40 40 40 40 re n", 1),
    ("40 40 40 40 re n 40 40 300 300 re W n", 1),
    ("q 40 40 40 40 re W n Q", 1),
    ("2 0 0 2 0 0 cm 20 20 20 20 re W n 0.5 0 0 0.5 0 0 cm", 0),
    ("40 40 40 40 re W n q 40 40 300 300 re W n Q", 0),
], ids=["below-threshold", "at-threshold", "line-path", "triangle", "reversed-triangle", "stroke-path", "no-clip",
        "cleared-path", "restored-state", "scaled-clip", "nested-clip"])
def test_image_clipping_tracks_visible_area_and_graphics_state(tmp_path, commands, expected):
    path = tmp_path / "clipping.pdf"
    _write_pdf(path, [("", 1)], image_commands=f"{commands} 300 0 0 300 40 40 cm /Im Do\n")
    assert pdf._significant_images(path.read_bytes()) == (expected, 1)


def test_clip_does_not_leak_to_later_image_placements(tmp_path):
    path = tmp_path / "placements.pdf"
    commands = ("q 40 40 40 40 re W n 300 0 0 300 40 40 cm /Im Do Q\n"
                "q 300 0 0 300 40 40 cm /Im Do Q\n")
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (1, 2)


@pytest.mark.parametrize("clip_operator", ["W", "W*"])
def test_crossed_clip_with_zero_signed_area_is_unknown(tmp_path, clip_operator):
    path = tmp_path / "crossed-clip.pdf"
    commands = (f"40 40 m 340 340 l 40 340 l 340 40 l h {clip_operator} n "
                "300 0 0 300 40 40 cm /Im Do\n")
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


def test_form_bbox_clips_images_and_restores_parent_state(tmp_path):
    path = tmp_path / "form.pdf"
    _write_pdf(path, [("", 1)])
    writer = PdfWriter(clone_from=path)
    page = writer.pages[0]
    form = DecodedStreamObject()
    form.set_data(b"300 0 0 300 0 0 cm /Im Do")
    form.update({NameObject("/Type"): NameObject("/XObject"),
                 NameObject("/Subtype"): NameObject("/Form"),
                 NameObject("/BBox"): ArrayObject([NumberObject(n) for n in (0, 0, 40, 40)]),
                 NameObject("/Matrix"): ArrayObject([NumberObject(n) for n in (1, 0, 0, 1, 40, 40)]),
                 NameObject("/Resources"): page["/Resources"]})
    page["/Resources"]["/XObject"][NameObject("/Figure")] = writer._add_object(form)
    page["/Contents"].set_data(b"/Figure Do q 300 0 0 300 40 40 cm /Im Do Q")
    writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == (1, 2)
    # The page and form resource dictionaries both reference the same image.
    assert pdf._count_embedded_images(path.read_bytes()) == (2, 1)


def test_inline_image_uses_its_clipped_area(tmp_path):
    path = tmp_path / "inline.pdf"
    commands = ("q 40 40 40 40 re W n 300 0 0 300 40 40 cm\n"
                "BI /W 1 /H 1 /BPC 8 /CS /RGB ID abc EI Q\n")
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (0, 0)


@pytest.mark.parametrize("crop_box", [None, (0, 0, 500, 800)])
def test_image_area_is_limited_to_the_visible_page(tmp_path, crop_box):
    path = tmp_path / "page-edge.pdf"
    x = 580 if crop_box is None else 480
    _write_pdf(path, [("", 1)], image_commands=f"q 300 0 0 300 {x} 40 cm /Im Do Q\n")
    if crop_box is not None:
        writer = PdfWriter(clone_from=path)
        writer.pages[0][NameObject("/CropBox")] = ArrayObject([NumberObject(n) for n in crop_box])
        writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == (0, 1)


@pytest.mark.parametrize("form_depth", [0, 1, 2], ids=["page", "form", "nested-form"])
@pytest.mark.parametrize("clip_commands", [
    "40 40 m 80 40 80 80 40 80 c h W n",
    *(f"BT /F1 48 Tf 40 200 Td {mode} Tr (TEXT) Tj ET" for mode in range(4, 8)),
], ids=["curved-path", "fill-text", "stroke-text", "fill-stroke-text", "clip-only-text"])
def test_unsupported_image_clip_reports_missing_placement_count(tmp_path, system_pdftotext, form_depth,
                                                               clip_commands):
    path = tmp_path / "unsupported-clip.pdf"
    commands = f"q {clip_commands} 300 0 0 300 40 40 cm /Im Do Q\n"
    _write_pdf(path, [("word " * 920, 1)], image_commands=commands, image_form_depth=form_depth)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    assert result.detail["n_images_significant"] is None
    assert result.detail["approx"]
    assert result.detail["pages"] == 1 and result.detail["ocr_pages_est"] == 0
    tokens = result.detail["body_tokens_extracted"]
    assert 1000 - SHORT_TOKENS_EXPECTED < tokens <= 1000
    assert result.detail["n_images_total"] == result.detail["n_images_unique"] == 1
    assert result.detail["tokens_expected"] == tokens + SHORT_TOKENS_EXPECTED
    assert result.band.expected == 2
    assert est.pages_estimate == pytest.approx(2 * D._w(0.67))
    assert "embedded-image references" in result.detail["image_count_fallback"]
    assert "image placements could not be read" in result.detail["image_count_fallback"]
    payload = json.loads(render_json(report, est, path))
    assert payload["primecut_pages_estimate"]["pages"] == 2
    method = payload["files"][0]["detail"]["page_estimate"]
    assert method["method"] == "difficulty_fallback" and method["missing_inputs"] == ["image count"]
    stream = io.StringIO()
    render_table(report, est, path, Console(file=stream, width=240))
    assert "Missing image count" in stream.getvalue()
    assert "embedded-image references" in stream.getvalue()


@pytest.mark.parametrize("clip_operator", ["W", "W*"])
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_self_intersecting_image_clips_report_missing_count(tmp_path, system_pdftotext, clip_operator,
                                                          reverse):
    path = tmp_path / "star-clips.pdf"
    points = [(300, 380), (406, 54), (129, 256), (471, 256), (194, 54)]
    if reverse:
        points.reverse()
    star = " ".join(f"{x} {y} {'m' if i == 0 else 'l'}" for i, (x, y) in enumerate(points))
    commands = "".join(f"q 1 0 0 1 0 {y} cm {star} h {clip_operator} n "
                       "400 0 0 400 100 0 cm /Im Do Q\n" for y in (0, 400))
    _write_pdf(path, [("", 1)], image_commands=commands)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["n_images_significant"] is None and d["n_images_sig_pixels"] is None
    assert d["approx"] and d["pages"] == d["ocr_pages_est"] == 1
    assert d["body_tokens_extracted"] == 0
    assert d["n_images_unique"] == 1
    assert d["tokens_expected"] == pdf._SCANNED_PAGE_TOKEN_FLOOR + SHORT_TOKENS_EXPECTED
    assert est.pages_estimate == pytest.approx(result.band.expected * D._w(D.INDEX["pdf_scan"]))
    detail = json.loads(render_json(report, est, path))["files"][0]["detail"]
    assert detail["page_estimate"]["method"] == "difficulty_fallback"
    assert detail["page_estimate"]["missing_inputs"] == ["image count"]
    assert "embedded-image references" in detail["image_count_fallback"]
    stream = io.StringIO()
    render_table(report, est, path, Console(file=stream, width=240))
    assert "Missing image count" in stream.getvalue()
    assert "embedded-image references" in stream.getvalue()


@pytest.mark.parametrize("show_text", ["(TEXT) Tj", "[(TE) 20 (XT)] TJ", "(TEXT) '", '0 0 (TEXT) "'])
def test_text_clipping_tracks_each_text_showing_operator(tmp_path, show_text):
    path = tmp_path / "text-clip.pdf"
    commands = f"BT /F1 48 Tf 40 200 Td 7 Tr {show_text} ET 300 0 0 300 40 40 cm /Im Do\n"
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


@pytest.mark.parametrize("before,after,expected", [
    *((f"{mode} Tr", "", 1) for mode in range(4)),
    ("7 Tr 0 Tr", "", 1),
    ("q 7 Tr Q", "", 1),
    ("q 7 Tr", "Q", 1),
    ("7 Tr", "0 Tr", None),
    ("7 Tr BT ET", "", None),
], ids=["fill", "stroke", "fill-stroke", "invisible", "reset-mode", "restore-mode",
        "restore-clip", "clip-survives-mode-reset", "mode-survives-text-object"])
def test_text_clipping_respects_graphics_and_text_state(tmp_path, before, after, expected):
    path = tmp_path / "text-state.pdf"
    commands = (f"{before} BT /F1 48 Tf 40 200 Td (TEXT) Tj ET {after}\n"
                "300 0 0 300 40 40 cm /Im Do\n")
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (expected, 1 if expected is not None else None)


def test_text_rendering_mode_is_inherited_by_forms(tmp_path):
    path = tmp_path / "text-form.pdf"
    commands = "BT /F1 48 Tf 40 200 Td (TEXT) Tj ET 300 0 0 300 40 40 cm /Im Do\n"
    _write_pdf(path, [("", 1)], image_commands=commands, image_form_depth=2)
    writer = PdfWriter(clone_from=path)
    writer.pages[0]["/Contents"].set_data(b"7 Tr /Figure Do")
    writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


def test_text_clip_after_image_does_not_invalidate_its_count(tmp_path):
    path = tmp_path / "later-text-clip.pdf"
    commands = ("q 300 0 0 300 40 40 cm /Im Do Q\n"
                "BT /F1 48 Tf 40 200 Td 7 Tr (TEXT) Tj ET\n")
    _write_pdf(path, [("", 1)], image_commands=commands)
    assert pdf._significant_images(path.read_bytes()) == (1, 1)


def test_embedded_form_images_are_deduplicated_across_pages(tmp_path):
    path = tmp_path / "repeated-form.pdf"
    _write_pdf(path, [("", 2)] * 2, image_form_depth=2)
    assert pdf._count_embedded_images(path.read_bytes()) == (2, 1)
    assert pdf._significant_images(path.read_bytes()) == (4, 4)


@pytest.mark.parametrize("form_depth", [0, 2], ids=["page", "nested-form"])
@pytest.mark.parametrize("stroke", [False, True], ids=["fill", "stroke"])
def test_pattern_images_report_missing_placement_count(tmp_path, form_depth, stroke):
    path = tmp_path / "tiled-images.pdf"
    _write_pattern_pdf(path, form_depth=form_depth, stroke=stroke)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    d = result.detail
    assert d["n_images_significant"] is None and d["n_images_sig_pixels"] is None
    assert d["approx"] and d["pages"] == d["ocr_pages_est"] == 1
    assert d["body_tokens_extracted"] == 0
    assert d["n_images_total"] == d["n_images_unique"] == 1
    assert d["tokens_expected"] == pdf._SCANNED_PAGE_TOKEN_FLOOR + SHORT_TOKENS_EXPECTED
    assert est.pages_estimate == pytest.approx(result.band.expected * D._w(D.INDEX["pdf_scan"]))
    payload = json.loads(render_json(report, est, path))
    detail = payload["files"][0]["detail"]
    assert detail["page_estimate"]["method"] == "difficulty_fallback"
    assert detail["page_estimate"]["missing_inputs"] == ["image count"]
    assert "embedded-image references" in detail["image_count_fallback"]
    stream = io.StringIO()
    render_table(report, est, path, Console(file=stream, width=240))
    assert "Missing image count" in stream.getvalue()
    assert "embedded-image references" in stream.getvalue()


def test_pattern_image_references_are_deduplicated_across_pages(tmp_path):
    path = tmp_path / "repeated-pattern.pdf"
    _write_pattern_pdf(path, form_depth=2)
    writer = PdfWriter(clone_from=path)
    writer.add_page(writer.pages[0])
    writer.write(path)
    assert pdf._count_embedded_images(path.read_bytes()) == (2, 1)


def test_vector_pattern_keeps_complete_zero_image_count(tmp_path):
    path = tmp_path / "vector-pattern.pdf"
    _write_pattern_pdf(path, tile_commands="0.5 g 0 0 300 300 re f")
    assert pdf._significant_images(path.read_bytes()) == (0, 0)


@pytest.mark.parametrize("stroke", [False, True], ids=["fill", "stroke"])
@pytest.mark.parametrize("mode", [0, 1, 2, 3, 4, 5, 6, 7])
def test_pattern_text_uses_only_the_painted_color(tmp_path, stroke, mode):
    path = tmp_path / "pattern-text.pdf"
    _write_pattern_pdf(path)
    writer = PdfWriter(clone_from=path)
    page = writer.pages[0]
    resources = page["/Resources"]
    resources[NameObject("/Font")] = resources["/Pattern"]["/Tile"]["/Resources"]["/Font"]
    selection = "/Pattern CS /Tile SCN" if stroke else "/Pattern cs /Tile scn"
    page["/Contents"].set_data(f"{selection} BT /F1 48 Tf {mode} Tr 40 200 Td (TEXT) Tj ET".encode("ascii"))
    writer.write(path)
    paints_pattern = mode in ((1, 2, 5, 6) if stroke else (0, 2, 4, 6))
    assert pdf._significant_images(path.read_bytes()) == ((None, None) if paints_pattern else (0, 0))


@pytest.mark.parametrize("stroke", [False, True], ids=["fill", "stroke"])
def test_pattern_color_is_inherited_by_nested_forms(tmp_path, stroke):
    path = tmp_path / "inherited-pattern.pdf"
    _write_pattern_pdf(path, form_depth=2, stroke=stroke)
    writer = PdfWriter(clone_from=path)
    page = writer.pages[0]
    form = page["/Resources"]["/XObject"]["/Figure"]["/Resources"]["/XObject"]["/Figure"].get_object()
    page["/Resources"][NameObject("/Pattern")] = form["/Resources"]["/Pattern"]
    form.set_data(b"300 w 150 150 300 300 re S" if stroke else b"0 0 600 600 re f")
    selection = "/Pattern CS /Tile SCN" if stroke else "/Pattern cs /Tile scn"
    page["/Contents"].set_data(f"{selection} /Figure Do".encode("ascii"))
    writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


@pytest.mark.parametrize("inline", [False, True], ids=["xobject", "inline"])
@pytest.mark.parametrize("is_mask", [False, True], ids=["image", "mask"])
def test_image_mask_paints_with_the_selected_fill_pattern(tmp_path, inline, is_mask):
    path = tmp_path / "pattern-mask.pdf"
    _write_pattern_pdf(path)
    writer = PdfWriter(clone_from=path)
    page = writer.pages[0]
    mask_data = b"\x00" * 13 * 100
    if inline:
        settings = b"/IM true" if is_mask else b"/IM false /CS /G"
        paint = b"BI /W 100 /H 100 /BPC 1 " + settings + b" ID " + mask_data + b" EI"
    else:
        mask = DecodedStreamObject()
        mask.set_data(mask_data)
        mask.update({NameObject("/Type"): NameObject("/XObject"),
                     NameObject("/Subtype"): NameObject("/Image"),
                     NameObject("/Width"): NumberObject(100),
                     NameObject("/Height"): NumberObject(100),
                     NameObject("/BitsPerComponent"): NumberObject(1),
                     NameObject("/ImageMask"): BooleanObject(is_mask)})
        if not is_mask:
            mask[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
        page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Mask"): writer._add_object(mask)})
        paint = b"/Mask Do"
    page["/Contents"].set_data(b"/Pattern cs /Tile scn 300 0 0 300 40 40 cm " + paint)
    writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == ((None, None) if is_mask else (1, 0))


@pytest.mark.parametrize("prefix", [
    "",
    "/Pattern CS /Tile SCN",
    "/Pattern cs /Tile scn",
    "/Pattern CS /Tile SCN 0 0 600 600 re f",
    "/Pattern cs /Tile scn 0 0 600 600 re S",
    "q /Pattern cs /Tile scn Q 0 0 600 600 re f",
    "/Pattern cs /Tile scn 0 g 0 0 600 600 re f",
    "/Pattern CS /Tile SCN 0 G 0 0 600 600 re S",
], ids=["unselected", "unused-stroke", "unused-fill", "stroke-selected-fill-painted",
        "fill-selected-stroke-painted", "restored-color", "reset-fill-color", "reset-stroke-color"])
def test_unused_pattern_keeps_direct_image_measurements(tmp_path, system_pdftotext, prefix):
    path = tmp_path / "direct-images.pdf"
    _write_pattern_pdf(path)
    writer = PdfWriter(clone_from=path)
    page = writer.pages[0]
    resources = page["/Resources"]
    resources[NameObject("/XObject")] = resources["/Pattern"]["/Tile"]["/Resources"]["/XObject"]
    commands = "".join(f"q 300 0 0 300 {x} {y} cm /Im Do Q\n" for x in (0, 300) for y in (0, 300))
    page["/Contents"].set_data((prefix + "\n" + commands).encode("ascii"))
    writer.write(path)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    detail = result.detail
    assert detail["n_images_significant"] == 4
    assert detail["tokens_expected"] == pdf._SCANNED_PAGE_TOKEN_FLOOR + 4 * SHORT_TOKENS_EXPECTED
    assert est.pages_estimate == result.band.expected == 2
    payload = json.loads(render_json(report, est, path))
    assert payload["files"][0]["detail"]["page_estimate"] == {"method": "detailed_pdf"}
    assert "image_count_fallback" not in detail


@pytest.mark.parametrize("ext", ["md", "markdown", "txt"])
def test_markdown_and_text_token_estimates_are_unchanged(tmp_path, ext):
    text = "word " * 5000
    path = tmp_path / f"text.{ext}"
    path.write_text(text)
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert result.detail["body_tokens"] == count_tokens(text)
    assert result.band == CreditBand(6, 6, 6)
    assert est.pages_estimate == pytest.approx(6 * D._w(0.18))
    assert "page_estimate" not in json.loads(render_json(report, est, path))["files"][0]["detail"]


@pytest.mark.parametrize("field,label", [("pages", "page count"), ("ocr_pages_est", "scanned-page count"),
                                         ("body_tokens_extracted", "text tokens"),
                                         ("n_images_significant", "image count")])
@pytest.mark.parametrize("absent", [False, True], ids=["null", "absent"])
def test_missing_feature_uses_and_reports_fallback(field, label, absent):
    detail = {"kind": "pdf", "pages": 2, "ocr_pages_est": 0, "body_tokens_extracted": 1500,
              "n_images_significant": 0, "tokens_expected": 1500}
    if absent:
        del detail[field]
    else:
        detail[field] = None
    entry = pg.Entry(Path("example.pdf"), "pdf", 100)
    result = FileResult(entry.path, "pdf", 100, CreditBand(2, 2, 2), detail)
    report = ScanReport(results=[result])
    key = ("pdf", pg._bucket(100))
    est = pg.combine({key: [entry]}, {key: [result]}, {}, "complete", 0, report)
    assert est.pages_estimate == pytest.approx(2 * D._w(0.67))
    method = json.loads(render_json(report, est, entry.path))["files"][0]["detail"]["page_estimate"]
    assert method["method"] == "difficulty_fallback" and method["missing_inputs"] == [label]
    stream = io.StringIO()
    render_table(report, est, entry.path, Console(file=stream, width=240))
    assert f"Missing {label}" in stream.getvalue()
    assert "difficulty-weighted" in stream.getvalue()


def test_sampled_pdfs_scale_the_detailed_estimate():
    entries = [pg.Entry(Path(f"example{i}.pdf"), "pdf", 100) for i in range(12)]
    key = ("pdf", pg._bucket(100))
    measured = [FileResult(e.path, "pdf", 100, CreditBand(2, 3, 4),
                           {"kind": "pdf", "pages": 2, "ocr_pages_est": 1,
                            "body_tokens_extracted": 1200, "n_images_significant": 3}) for e in entries[:3]]
    est = pg.combine({key: entries}, {key: measured}, {}, "sample", 0, ScanReport(results=measured))
    assert not est.complete and est.pages_estimate == est.expected == 36


def test_unavailable_image_count_keeps_available_measurements(tmp_path, monkeypatch):
    path = tmp_path / "images.pdf"
    _write_pdf(path, [("word " * 1200, 2)])
    monkeypatch.setattr(pdf, "_significant_images", lambda data: (None, None))
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    assert result.detail["n_images_significant"] is None and result.detail["n_images_unique"] == 1
    assert result.detail["tokens_expected"] == result.detail["body_tokens_extracted"] + SHORT_TOKENS_EXPECTED
    assert "embedded-image references" in result.detail["image_count_fallback"]
    assert est.pages_estimate == pytest.approx(result.band.expected * D._w(0.67))


def test_unreadable_image_placements_are_unknown_not_zero(tmp_path, monkeypatch):
    from pypdf._page import PageObject
    path = tmp_path / "images.pdf"
    _write_pdf(path, [("word " * 1200, 1)])

    def unreadable_contents(self):
        raise ValueError("unreadable content")

    monkeypatch.setattr(PageObject, "get_contents", unreadable_contents)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


@pytest.mark.parametrize("command", [b"/Missing Do", b"1 0 0 1 0 cm"])
def test_invalid_image_resources_or_transform_are_unknown(tmp_path, command):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    content = DecodedStreamObject()
    content.set_data(command)
    page[NameObject("/Contents")] = writer._add_object(content)
    path = tmp_path / "invalid-images.pdf"
    writer.write(path)
    assert pdf._significant_images(path.read_bytes()) == (None, None)


def test_all_image_counts_unavailable_report_omitted_descriptions(tmp_path, monkeypatch):
    path = tmp_path / "images.pdf"
    _write_pdf(path, [("word " * 1200, 1)])
    monkeypatch.setattr(pdf, "_significant_images", lambda data: (None, None))
    monkeypatch.setattr(pdf, "_count_embedded_images", lambda data: (None, None))
    report, est = pg.scan_progressive(path)
    result = report.results[0]
    assert not result.error
    assert result.detail["tokens_expected"] == result.detail["body_tokens_extracted"]
    detail = json.loads(render_json(report, est, path))["files"][0]["detail"]
    assert detail["page_estimate"]["missing_inputs"] == ["image count"]
    assert "image-description tokens omitted" in detail["image_count_fallback"]


@pytest.mark.parametrize("include_measured", [False, True])
def test_unavailable_text_is_not_reported_as_a_measured_scan(tmp_path, monkeypatch, system_pdftotext, include_measured):
    path = tmp_path / "text.pdf"
    _write_pdf(path, [("word " * 1200, 0)])
    unreadable_data = path.read_bytes()
    extract_text = pdf.extract_text

    def unreadable_text(data):
        if data.getvalue() == unreadable_data:
            raise ValueError("unreadable text")
        return extract_text(data)

    monkeypatch.setattr(pdf, "extract_text", unreadable_text)
    if include_measured:
        _write_pdf(tmp_path / "measured.pdf", [("word " * 1200, 1), ("", 1)])
    root = tmp_path if include_measured else path
    report, est = pg.scan_progressive(root)
    result = next(r for r in report.results if r.path == path)
    assert not result.error
    assert result.detail["body_tokens_extracted"] is result.detail["ocr_pages_est"] is None
    payload = json.loads(render_json(report, est, root, with_scan_code=True))
    row = next(r for r in payload["files"] if r["path"] == str(path))
    method = row["detail"]["page_estimate"]
    assert method["missing_inputs"] == ["scanned-page count", "text tokens"]
    for field in ("tokens", "scanned_pages", "scanned_files"):
        assert field not in row["counts"]
    assert result.detail["scanned"] is None
    known = next((r for r in report.results if r.path != path), None)
    totals = payload["counts"]["pdf"]
    assert totals["pages"] == (3 if include_measured else 1)
    assert totals["tokens"] == (known.detail["body_tokens_extracted"] if known else 0)
    assert totals["scanned_pages"] == (1 if include_measured else 0)
    assert totals["scanned_files"] == 0
    decoded = scancode.decode(payload["scan_code"])
    assert decoded["counts"]["pdf"] == totals
    density = decoded["measured_distributions"]["pdf"]["tokens_per_page"]
    assert sum(density.values()) == int(include_measured)


def test_fast_pdf_reports_features_it_did_not_measure(tmp_path, system_pdftotext):
    path = tmp_path / "fast.pdf"
    _write_pdf(path, [("word " * 1200, 1)])
    report, est = pg.scan_progressive(path, fast=True)
    payload = json.loads(render_json(report, est, path, with_scan_code=True))
    method = payload["files"][0]["detail"]["page_estimate"]
    assert method["method"] == "difficulty_fallback"
    assert method["missing_inputs"] == ["scanned-page count", "text tokens", "image count"]
    assert "tokens" not in payload["files"][0]["counts"]
    assert payload["counts"]["pdf"]["tokens"] == 0
    decoded = scancode.decode(payload["scan_code"])
    assert decoded["counts"] == payload["counts"]
    assert decoded["measured_distributions"]["pdf"]["tokens_per_page"] == {}


def test_unreadable_pdf_reports_size_fallback(tmp_path):
    path = tmp_path / "unreadable.pdf"
    path.write_bytes(b"%PDF-1.4\ninvalid")
    report, est = pg.scan_progressive(path)
    assert report.results[0].error
    method = json.loads(render_json(report, est, path))["files"][0]["detail"]["page_estimate"]
    assert method["method"] == "size_fallback" and "size estimate" in method["fallback"]
    assert est.pages_estimate == D.pages_unread("pdf", pg.rough_units("pdf", path.stat().st_size))
