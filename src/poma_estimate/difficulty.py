"""Difficulty index per kind of document, 0 to 1; higher means more processing per page."""

from __future__ import annotations

INDEX: dict[str, float] = {
    "pdf_text_1": 0.85,     # PDF with a text layer, by the file's own page count: 1 page
    "pdf_text_2_3": 0.67,   # 2-3 pages
    "pdf_text_4_10": 0.49,  # 4-10 pages
    "pdf_text_11": 0.33,    # 11 pages or more (also: pages not known)
    "pdf_scan": 0.55,       # PDF without a text layer (80% or more of its pages)
    "image": 0.45,
    "converted": 0.45,      # formats that are converted before reading
    "presentation": 0.45,
    "document": 0.18,       # Word, spreadsheets, Markdown, HTML, text, XML
    "audio": 0.27,
    "video": 0.82,
    "other": 1.00,          # anything else or unknown
}

SCAN_PAGE_SHARE = 0.8  # a PDF counts as "without a text layer" at this part of its pages without text

# group (measures.GROUPS) -> (index row, distribution kind); PDFs are routed by their text layer
_ROUTES = {
    "converted_docs": ("other", "text_pdf"),
    "word": ("document", "office"),
    "excel": ("document", "office"),
    "powerpoint": ("presentation", "presentations"),
    "markdown": ("document", "text"),
    "html": ("document", "text"),
    "text": ("document", "text"),
    "xml": ("document", "text"),
    "image": ("image", "images"),
    "audio": ("audio", "audio_video"),
    "video": ("video", "audio_video"),
    "archive": ("pdf_text_11", "text_pdf"),  # an archive is read by its members; this is the unlisted fallback
    "other": ("other", "images"),
}


def _w(i: float) -> float:
    return 0.45 + 0.55 * i


def text_pdf_kind(units: float | None) -> str:
    """The text-PDF row for a file with this many pages (not known: the 11+ row)."""
    if units is None or units > 10:
        return "pdf_text_11"
    return "pdf_text_1" if units <= 1 else "pdf_text_2_3" if units <= 3 else "pdf_text_4_10"


def route(group: str, detail: dict | None = None, units: float | None = None,
          ext: str | None = None) -> tuple[str, str]:
    """(index row, distribution kind) of one file of a measures group; `units` is its page count.

    The one routing for both modules. A file in a format that is converted before reading
    (measures.FORMAT_CONVERSION_EXTS) has its
    own row whatever its kind, a multi-page TIFF included; its distribution kind is that of its
    group."""
    from poma_estimate import measures as M
    d = detail or {}
    if ext in M.FORMAT_CONVERSION_EXTS and group != "archive":
        return "converted", _ROUTES.get(group, _ROUTES["other"])[1]
    if group == "pdf":
        pages = float(d.get("pages") or 0)
        scan = d.get("ocr_pages_est")
        if scan is None:
            scan = pages if d.get("scanned") else 0.0
        return ("pdf_scan", "scanned_pdf") if pages > 0 and float(scan) >= SCAN_PAGE_SHARE * pages else (text_pdf_kind(units), "text_pdf")
    return _ROUTES.get(group, _ROUTES["other"])


def kind_of(ext: str, detail: dict | None = None, file_kind: str | None = None,
            units: float | None = None) -> str:
    """The INDEX row of one file (an archive is not a row: its members are)."""
    from poma_estimate import measures as M
    d = detail or {}
    return route(M.group_of(ext, file_kind or d.get("kind")), d, units, ext)[0]


def ext_file_kind(ext: str) -> str | None:
    """The scanner's kind of a file from its extension alone (audio and video split out of "media")."""
    from poma_estimate.estimators.media import AUDIO_EXTS, VIDEO_EXTS
    from poma_estimate.scan import _classify
    return "video" if ext in VIDEO_EXTS else "audio" if ext in AUDIO_EXTS else _classify(ext)


def member_kind(ext: str, units: float | None = None) -> str:
    """Row of an archive member or of a file not read: from the extension only (a PDF counts as
    having a text layer), and its pages when known."""
    return kind_of(ext, {}, ext_file_kind(ext), units)


def index_of(ext: str, detail: dict | None, units: float, file_kind: str | None = None) -> float:
    """The difficulty index of one file that is not an archive."""
    return INDEX[kind_of(ext, detail, file_kind, units)]


def pdf_estimate_method(detail: dict | None, unreadable: bool = False) -> dict:
    """Describe whether the PDF estimate has all inputs for the detailed calculation."""
    if unreadable:
        return {"method": "size_fallback", "fallback": "PDF could not be read; using the size estimate with difficulty weighting."}
    d = detail or {}
    inputs = {"pages": "page count", "ocr_pages_est": "scanned-page count",
              "body_tokens_extracted": "text tokens", "n_images_significant": "image count"}
    missing = [name for key, name in inputs.items() if d.get(key) is None]
    if missing:
        return {"method": "difficulty_fallback", "missing_inputs": missing,
                "fallback": "Missing " + ", ".join(missing) + "; using difficulty-weighted units from available counts."}
    return {"method": "detailed_pdf"}


def pages_for(ext: str, detail: dict | None, units: float, file_kind: str | None = None) -> float:
    """Line 1's pages: detailed PDF units when all inputs are available; otherwise difficulty
    weighting (an archive: by the rows of its members, `archive_rows` in its detail)."""
    d = detail or {}
    if d.get("kind") == "archive" or file_kind == "archive":
        rows = d.get("archive_rows") or {"pdf_text_11": 1.0}
        total = sum(rows.values())
        return units * sum(p * _w(INDEX[k]) for k, p in rows.items()) / total if total else 0.0
    if ext == "pdf" and pdf_estimate_method(d)["method"] == "detailed_pdf":
        return units
    return units * _w(index_of(ext, d, units, file_kind))


def pages_unread(ext: str, units: float) -> float:
    """Same for a file that was not (or could not be) read: its row comes from its extension."""
    from poma_estimate.scan import _classify
    if _classify(ext) == "archive":
        return pages_for(ext, {"kind": "archive"}, units)
    return units * _w(INDEX[member_kind(ext, units)])
