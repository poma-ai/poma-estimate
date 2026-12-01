"""Units are PrimeCut pages: the stdout and JSON name them, and the counting fixes behind them."""
import warnings
import zipfile

from poma_estimate import measures as M
from poma_estimate.output import UNIT_RULE
from poma_estimate.progressive import scan_progressive


def test_stdout_first_line_names_the_unit(tmp_path, run_cli):
    (tmp_path / "a.txt").write_text("word " * 6000)
    first = run_cli(str(tmp_path)).stdout.splitlines()[1]
    assert first.startswith("Estimated PrimeCut pages billed at current rates (not guaranteed): ")


def test_json_names_the_unit_and_its_rule(tmp_path, scan_json):
    (tmp_path / "a.txt").write_text("word " * 6000)
    d = scan_json(tmp_path)
    assert d["unit"] == "PrimeCut page" and d["unit_rule"] == UNIT_RULE and d["total_units"] >= 6
    assert d["primecut_pages_estimate"]["pages"] <= d["total_units"]
    assert d["index4ai"]["files"] == 1


def test_bytes_never_show_1000_of_a_unit():
    assert M._fmt_bytes(999_950_000) == "1.0 GB" and M._fmt_bytes(999_949_999) == "999.9 MB"
    assert M._fmt_bytes(999_960) == "1.0 MB" and M._fmt_bytes(1500) == "1.5 KB"


def test_misnamed_file_keeps_its_own_bytes(tmp_path):
    """A PDF named .zip next to a real zip: each group gets the bytes of its own files."""
    pdf = b"%PDF-1.4\n" + b"%" * 400 + b"\n%%EOF\n"
    (tmp_path / "renamed.zip").write_bytes(pdf)
    with zipfile.ZipFile(tmp_path / "real.zip", "w") as z:
        z.writestr("a.txt", "x" * 350)
    report, est = scan_progressive(tmp_path)
    want: dict = {}
    for r in report.results:
        g, _ = M.counts_for_result(r)
        want[g] = want.get(g, 0) + r.size_bytes
    assert {g: c["bytes"] for g, c in est.counts.items()} == want and len(want) == 2


def test_zip64_member_size_is_not_trusted(tmp_path):
    p = tmp_path / "big.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("events.log", "x" * 10)
    raw = bytearray(p.read_bytes())
    cd = raw.rfind(b"PK\x01\x02")
    raw[cd + 24:cd + 28] = b"\xff\xff\xff\xff"  # per-member ZIP64 sentinel: the real size lives in the extra field
    p.write_bytes(bytes(raw))
    report, est = scan_progressive(tmp_path)
    r = report.results[0]
    assert r.detail["archive_toc"] != "listed" and r.band.expected < 1000  # counted by its own size, not 4 GB


def test_zip_with_repeated_paths_counts_the_last_entry(tmp_path):
    p = tmp_path / "updated.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate name, which is the point
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("a.txt", "old " * 1000)
            z.writestr("a.txt", "new")
            z.writestr("b.md", "bb")
    report, _ = scan_progressive(tmp_path)
    d = report.results[0].detail
    assert (d["archive_supported_members"], d["archive_supported_bytes"]) == (2, 5)


def test_zip_legacy_names_are_not_merged(tmp_path):
    """Names without the UTF-8 flag are CP437: distinct names must stay distinct."""
    p = tmp_path / "legacy.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("\u00e9x.txt", "a" * 10)  # zipfile sets the UTF-8 flag for non-ASCII names...
        z.writestr("\u00e4x.txt", "b" * 100)
    raw = bytearray(p.read_bytes())
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):  # ...so rewrite them as a legacy CP437 archive
        i = raw.find(sig)
        while i >= 0:
            off = 6 if sig == b"PK\x03\x04" else 8
            flags = int.from_bytes(raw[i + off:i + off + 2], "little") & ~0x800
            raw[i + off:i + off + 2] = flags.to_bytes(2, "little")
            i = raw.find(sig, i + 4)
    raw = bytes(raw).replace("\u00e9".encode(), "\u00e9".encode("cp437") + b"_").replace("\u00e4".encode(), "\u00e4".encode("cp437") + b"_")
    p.write_bytes(raw)
    report, _ = scan_progressive(tmp_path)
    d = report.results[0].detail
    assert (d["archive_supported_members"], d["archive_supported_bytes"]) == (2, 110)


def test_unreadable_file_row_band_matches_its_units(tmp_path, scan_json):
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4\n" + b"\0" * 600_000)
    f = scan_json(tmp_path)["files"][0]
    b = f["units_raw"]
    assert f["error"] and b["low"] <= b["expected"] <= b["high"] and b["expected"] > 0


def test_unreadable_row_band_never_below_one_unit(tmp_path, scan_json):
    (tmp_path / "tiny.pdf").write_bytes(b"%PDF-1.4\n" + b"\0" * 2000)
    b = scan_json(tmp_path)["files"][0]["units_raw"]
    assert min(b.values()) >= 1


def test_low_text_pages_are_named_for_what_they_are():
    line = M.describe({"pdf": {"files": 1, "bytes": 9, "pages": 3, "scanned_pages": 2}})[0]
    assert "2 pages with under 200 characters of text" in line and "text layer" not in line


def _odp(path, slides, notes=False):
    """A real ODP (odfpy): each slide is ("text", words) or ("picture", None)."""
    from odf.draw import Frame, Image, Page, TextBox
    from odf.opendocument import OpenDocumentPresentation
    from odf.style import MasterPage, PageLayout
    from odf.text import P
    doc = OpenDocumentPresentation()
    layout = PageLayout(name="L")
    doc.automaticstyles.addElement(layout)
    master = MasterPage(name="M", pagelayoutname=layout)
    doc.masterstyles.addElement(master)
    for i, (kind, words) in enumerate(slides):
        page = Page(name=f"p{i}", masterpagename=master)
        frame = Frame(width="10cm", height="5cm", x="1cm", y="1cm")
        if kind == "text":
            box = TextBox()
            box.addElement(P(text=words))
            frame.addElement(box)
        else:
            frame.addElement(Image(href="Pictures/a.png"))
        page.addElement(frame)
        if notes:
            from odf.draw import PageThumbnail
            from odf.presentation import Notes
            n = Notes()
            n.addElement(PageThumbnail(pagenumber=i + 1))
            box = TextBox()
            box.addElement(P(text="speaker notes for this slide, long enough to read as text"))
            nf = Frame(width="10cm", height="5cm", x="1cm", y="1cm")
            nf.addElement(box)
            n.addElement(nf)
            page.addElement(n)
        doc.presentation.addElement(page)
    doc.save(str(path))



def test_odp_text_slides_are_not_visual(tmp_path, scan_json):
    text = ("text", "Quarterly figures and next steps " * 3)
    _odp(tmp_path / "deck.odp", [text, text, text, ("picture", None)])
    j = scan_json(tmp_path)
    assert j["counts"]["powerpoint"]["slides"] == 4 and j["counts"]["powerpoint"]["visual_slides"] == 1


def test_odp_speaker_notes_are_not_extra_slides(tmp_path, scan_json):
    text = ("text", "Quarterly figures and next steps " * 3)
    _odp(tmp_path / "deck.odp", [text, text, ("picture", None)], notes=True)
    j = scan_json(tmp_path)
    assert j["counts"]["powerpoint"]["slides"] == 3 and j["counts"]["powerpoint"]["visual_slides"] == 1


_ODF_NS = ('xmlns:{o}="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
           'xmlns:{d}="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
           'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
           'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
           'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"')


def _content(pages, o="office", d="draw"):
    body = "".join(f'<{d}:page {d}:name="p{i}">{x.format(d=d)}</{d}:page>' for i, x in enumerate(pages))
    return (f'<?xml version="1.0"?><{o}:document-content {_ODF_NS.format(o=o, d=d)}><{o}:body><{o}:presentation>'
            f'{body}</{o}:presentation></{o}:body></{o}:document-content>').encode()


_LONG = "<{d}:frame><{d}:text-box><text:p>" + "plain text slide with enough words " * 2 + "</text:p></{d}:text-box></{d}:frame>"


def test_odp_slides_are_read_from_the_parsed_xml():
    from poma_estimate.estimators.opendoc import _odp_slides
    pages = ["<{d}:frame><{d}:text-box><text:p>Hi</text:p></{d}:text-box></{d}:frame>",  # title only: visual
             '<{d}:custom-shape/>' + _LONG,  # drawing: visual
             _LONG,  # text: not visual
             "<{d}:frame><{d}:text-box><text:p>Sales &amp; Finance &amp; Operations</text:p></{d}:text-box></{d}:frame>",  # 28 visible chars
             _LONG + "<presentation:notes><{d}:page-thumbnail/><{d}:frame><{d}:image/></{d}:frame></presentation:notes>",  # notes ignored
             "<{d}:frame><table:table/></{d}:frame>" + _LONG]  # native table: visual
    want = (6, 4)
    assert _odp_slides(_content(pages)) == want
    assert _odp_slides(_content(pages, o="of", d="dr")) == want  # any namespace prefix


def test_pptx_picture_placeholder_is_visual(tmp_path, scan_json):
    from pptx import Presentation
    from PIL import Image
    img = tmp_path / "p.png"
    Image.new("RGB", (400, 300), (200, 30, 30)).save(img)
    prs = Presentation()
    layout = next(l for l in prs.slide_layouts if any(p.placeholder_format.type == 18 for p in l.placeholders))
    s = prs.slides.add_slide(layout)
    next(p for p in s.placeholders if p.placeholder_format.type == 18).insert_picture(str(img))
    for p in s.placeholders:
        if p.has_text_frame:
            p.text_frame.text = "A caption that is long enough to count as text on the slide"
    prs.save(tmp_path / "d.pptx")
    img.unlink()
    j = scan_json(tmp_path)
    assert j["counts"]["powerpoint"]["visual_slides"] == 1


def test_pptx_native_table_slide_is_visual(tmp_path, scan_json):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "A title long enough to count as real text on this slide"
    s.shapes.add_table(3, 3, Inches(1), Inches(2), Inches(6), Inches(2))
    prs.save(tmp_path / "t.pptx")
    j = scan_json(tmp_path)
    assert j["counts"]["powerpoint"]["visual_slides"] == 1


