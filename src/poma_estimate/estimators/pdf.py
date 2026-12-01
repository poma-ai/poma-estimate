"""PDF estimator.

Page count: pypdf, with the platform's oversized-page split applied.
Token side: extracted text plus an estimated OCR allowance of ~850 tokens
for each page with under 200 characters after collapsing text whitespace.
No local OCR is performed.
When text extraction fails, every page gets the allowance for the estimate,
while measured text and scanned-page counts remain unavailable.

Significant image placements add description-band tokens. When placements
cannot be read, embedded-image references supply a fallback count.
"""

import io
from pathlib import Path

import shutil
import subprocess

from pdfminer.high_level import extract_text
from pdfminer.pdfparser import PDFSyntaxError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from poma_estimate.credit_math import (
    CreditBand,
    apply_fast_overhead,
    band_for,
    corner_max,
    credits_for,
    filesize_corner,
)
from poma_estimate.estimators.office import (
    SHORT_TOKENS_EXPECTED,
    SHORT_TOKENS_HIGH,
    SHORT_TOKENS_LOW,
)
from poma_estimate.tokenizer import count_tokens

# Poppler binaries (pdfinfo / pdftotext) extract page count and text
# roughly 5-50× faster than pypdf + pdfminer.six. We sniff for them at
# import time so the choice is made once per process.
_PDFTOTEXT = shutil.which("pdftotext")

# Tokens/page assumed for scans (no local OCR): 850 expected, with a band from sparse
# single scans (280) to image-heavy pages (1,800). The page floor still binds below 1,000.
_SCANNED_PAGE_TOKEN_FLOOR = 850
_SCANNED_LOW_TOK, _SCANNED_HIGH_TOK = 280, 1800

# Pages taller than 1000pt are split into 2000pt chunks before they are counted,
# as the platform does; page counts reflect that.
_PRESPLIT_THRESHOLD_PT = 1000
_PRESPLIT_TARGET_HEIGHT_PT = 2000


def _count_pages(data: bytes) -> tuple[int, int]:
    """Return (raw_pages, presplit_adjusted_pages).

    `raw_pages` is what pypdf reports verbatim. `presplit_adjusted_pages`
    expands oversized pages (height > 1000pt) into the chunks the platform
    would actually bill. For most documents the two are equal.
    """
    splits = _page_splits(data)
    return len(splits), sum(splits)


def _page_splits(data: bytes) -> list[int]:
    """Per source page, how many pages it becomes after the oversized-page presplit."""
    import math

    reader = PdfReader(io.BytesIO(data))
    out = []
    for page in reader.pages:
        h = float(page.mediabox.height)
        out.append(math.ceil(h / _PRESPLIT_TARGET_HEIGHT_PT) if h > _PRESPLIT_THRESHOLD_PT else 1)
    return out


SIGNIFICANT_PAGE_FRACTION = 0.05   # figures covering >= 5 % of the page get described
SIGNIFICANT_MIN_PIXELS = 10_000    # and embedded rasters of >= 100 x 100 px ...
SIGNIFICANT_MIN_BYTES = 5_120      # ... and >= 5 KB (the platform's rule)
_SIG_MAX_PAGES = 400               # content-stream walk is sampled beyond this many pages


def _significant_images(data: bytes) -> tuple[int | None, int | None]:
    """(images visible at >= 5 % of their page's area, placements of >= 100x100 px and >= 5 KB).
    Track transformations and convex clipping paths, including page and form bounds. Images inside
    form XObjects are followed eight levels deep. Pages beyond _SIG_MAX_PAGES are extrapolated from
    the walked ones. Unreadable placements, unsupported image clipping or image tiling patterns
    return None."""
    from pypdf.generic import ContentStream, NameObject

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = list(reader.pages)
    except Exception:
        return None, None
    if not pages:
        return 0, 0
    if len(pages) > _SIG_MAX_PAGES:  # random sample, not a stride (a stride aliases with alternating layouts)
        import random
        walked = [pages[i] for i in sorted(random.Random(len(pages)).sample(range(len(pages)), _SIG_MAX_PAGES))]
    else:
        walked = pages
    by_area = by_pixels = 0
    complete = True
    seen_streams: list = []

    def mul(m, n):
        a, b, c, d, e, f = m; A, B, C, D, E, F = n
        return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D, e * A + f * C + E, e * B + f * D + F)

    def point(x, y, m):
        return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])

    def area(polygon):
        return sum(p[0] * q[1] - p[1] * q[0] for p, q in zip(polygon, polygon[1:] + polygon[:1])) / 2

    def side(a, b, p):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

    def convex(polygon):
        signed_area = area(polygon)
        if signed_area < 0:
            polygon = polygon[::-1]
        # Every vertex must lie inside every edge. Local turns alone also accept
        # self-intersecting stars, which cannot be used as convex clipping regions.
        if any(side(a, b, p) < 0 for a, b in zip(polygon, polygon[1:] + polygon[:1]) for p in polygon):
            return None
        return polygon if signed_area else []

    def rectangle(box, m):
        x0, y0, x1, y1 = map(float, box)
        return convex([point(x0, y0, m), point(x1, y0, m), point(x1, y1, m), point(x0, y1, m)])

    def intersect(polygon, clip):
        # Both polygons are convex and counterclockwise. None means the visible area is unknown.
        if polygon is None or clip is None:
            return None
        if not clip:
            return []
        for a, b in zip(clip, clip[1:] + clip[:1]):
            if not polygon:
                break
            output = []
            previous = polygon[-1]
            previous_side = side(a, b, previous)
            for current in polygon:
                current_side = side(a, b, current)
                if (current_side >= 0) != (previous_side >= 0):
                    t = previous_side / (previous_side - current_side)
                    output.append((previous[0] + t * (current[0] - previous[0]),
                                   previous[1] + t * (current[1] - previous[1])))
                if current_side >= 0:
                    output.append(current)
                previous, previous_side = current, current_side
            polygon = output
        return polygon

    def count_visible_image(ctm, clip, page_area):
        nonlocal by_area, complete
        visible = intersect(rectangle((0, 0, 1, 1), ctm), clip)
        if visible is None:
            complete = False
        elif page_area and abs(area(visible)) >= SIGNIFICANT_PAGE_FRACTION * page_area:
            by_area += 1

    def paint_pattern(selection, ctm, clip, page_area, depth):
        nonlocal complete
        if selection is None or clip == []:
            return
        resources, name = selection
        pattern = resources["/Pattern"][name].get_object()
        if pattern.get("/PatternType") == 1:
            if depth >= 8 or any(pattern is s for s in seen_streams):
                complete = False
                return
            # Tile repetitions and their painted areas are not measured. An unknown
            # clip makes images in the tile unavailable, while vector tiles add none.
            seen_streams.append(pattern)
            walk(pattern, pattern.get("/Resources"), ctm, None, page_area, depth + 1)
            seen_streams.pop()
        elif pattern.get("/PatternType") != 2:  # shading patterns contain no image placements
            complete = False

    def walk(stream_owner, resources, ctm, clip, page_area, depth, text_render_mode=0,
             fill_pattern=None, stroke_pattern=None):
        nonlocal by_area, by_pixels, seen_streams, complete
        try:
            content = ContentStream(stream_owner, reader) if depth else stream_owner.get_contents()
        except Exception:
            complete = False
            return
        if content is None:
            return
        xobjs = (resources or {}).get("/XObject") if resources else None
        xobjs = xobjs.get_object() if hasattr(xobjs, "get_object") else xobjs
        stack = []
        path = []
        path_supported = True
        path_closed = False
        path_has_segments = False
        pending_clip = False
        pending_text_clip = False
        try:
            ops = content.operations
        except Exception:
            complete = False
            return
        for operands, op in ops:
            if op == b"q":
                stack.append((ctm, clip, text_render_mode, fill_pattern, stroke_pattern))
            elif op == b"Q":
                if stack:
                    ctm, clip, text_render_mode, fill_pattern, stroke_pattern = stack.pop()
            elif op == b"cm":
                try:
                    if len(operands) != 6:
                        raise ValueError("invalid transformation matrix")
                    ctm = mul(tuple(float(x) for x in operands), ctm)
                except Exception:
                    complete = False
            elif op in (b"scn", b"SCN"):
                # Selection changes color state; only painting uses the pattern contents.
                selection = (resources, operands[-1]) if operands and isinstance(operands[-1], NameObject) else None
                if op == b"scn":
                    fill_pattern = selection
                else:
                    stroke_pattern = selection
            elif op in (b"cs", b"g", b"rg", b"k", b"sc"):
                fill_pattern = None
            elif op in (b"CS", b"G", b"RG", b"K", b"SC"):
                stroke_pattern = None
            elif op == b"re":
                x, y, w, h = map(float, operands)
                if path:
                    path_supported = False  # multiple subpaths can contain holes or disjoint regions
                path = rectangle((x, y, x + w, y + h), ctm)
                path_closed = True
                path_has_segments = True
            elif op == b"m":
                if path:
                    path_supported = False
                path = [point(*map(float, operands), ctm)]
                path_closed = False
            elif op == b"l":
                if not path or path_closed:
                    path_supported = False
                path.append(point(*map(float, operands), ctm))
                path_has_segments = True
            elif op == b"h":
                path_closed = True
            elif op in (b"c", b"v", b"y"):
                path_supported = False  # curved clipping needs more than polygon intersection
                path_has_segments = True
            elif op in (b"W", b"W*"):
                pending_clip = True
            elif op in (b"n", b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
                if path_has_segments:
                    if op in (b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
                        paint_pattern(fill_pattern, ctm, clip, page_area, depth)
                    if op in (b"S", b"s", b"B", b"B*", b"b", b"b*"):
                        paint_pattern(stroke_pattern, ctm, clip, page_area, depth)
                if pending_clip:
                    clip = intersect(clip, convex(path)) if path_supported else None
                path = []
                path_supported = True
                path_closed = path_has_segments = pending_clip = False
            elif op == b"Tr":
                text_render_mode = int(operands[0])
            elif op in (b"Tj", b"TJ", b"'", b'"'):
                if text_render_mode in (0, 2, 4, 6):
                    paint_pattern(fill_pattern, ctm, clip, page_area, depth)
                if text_render_mode in (1, 2, 5, 6):
                    paint_pattern(stroke_pattern, ctm, clip, page_area, depth)
                if text_render_mode in (4, 5, 6, 7):
                    pending_text_clip = True
            elif op == b"ET":
                # Text outlines join the clip at the end of the text object. Without glyph
                # geometry, later images need the missing-input fallback until Q restores it.
                if pending_text_clip:
                    clip = None
                pending_text_clip = False
            elif op == b"INLINE IMAGE":  # BI ... ID ... EI: drawn into the current transformation
                count_visible_image(ctm, clip, page_area)
                st = operands.get("settings", {}) if isinstance(operands, dict) else {}
                if getattr(st.get("/IM", st.get("/ImageMask")), "value", False):
                    paint_pattern(fill_pattern, ctm, clip, page_area, depth)
                try:
                    w = int(st.get("/W", st.get("/Width", 0)) or 0); h = int(st.get("/H", st.get("/Height", 0)) or 0)
                    nbytes = len(operands.get("data", b"") or b"") if isinstance(operands, dict) else 0
                except Exception:
                    w = h = nbytes = 0
                if w * h >= SIGNIFICANT_MIN_PIXELS and nbytes >= SIGNIFICANT_MIN_BYTES:
                    by_pixels += 1
            elif op == b"Do":
                if not xobjs or not operands:
                    complete = False
                    continue
                try:
                    x = xobjs[operands[0]].get_object()
                except Exception:
                    complete = False
                    continue
                sub = x.get("/Subtype")
                if sub == "/Image":
                    count_visible_image(ctm, clip, page_area)
                    if getattr(x.get("/ImageMask"), "value", False):
                        paint_pattern(fill_pattern, ctm, clip, page_area, depth)
                    try:
                        val = lambda k: x.get(k).get_object() if hasattr(x.get(k), "get_object") else x.get(k, 0)
                        w, h = int(val("/Width") or 0), int(val("/Height") or 0)
                        nbytes = int(val("/Length") or 0) or len(getattr(x, "_data", b"") or b"")
                    except Exception:
                        w = h = nbytes = 0
                    if w * h >= SIGNIFICANT_MIN_PIXELS and nbytes >= SIGNIFICANT_MIN_BYTES:
                        by_pixels += 1
                elif sub == "/Form" and depth < 8 and not any(x is s for s in seen_streams):  # cycle guard: active path only
                    m = x.get("/Matrix")
                    try:
                        fm = tuple(float(v) for v in m) if m else (1, 0, 0, 1, 0, 0)
                    except Exception:
                        complete = False
                        fm = (1, 0, 0, 1, 0, 0)
                    form_ctm = mul(fm, ctm)
                    bbox = x.get("/BBox")
                    form_clip = intersect(clip, rectangle(bbox, form_ctm)) if bbox is not None else None
                    seen_streams.append(x)
                    walk(x, x.get("/Resources") or resources, form_ctm, form_clip, page_area, depth + 1,
                         text_render_mode, fill_pattern, stroke_pattern)
                    seen_streams.pop()
                elif sub == "/Form":
                    complete = False

    for page in walked:
        try:
            identity = (1, 0, 0, 1, 0, 0)
            clip = intersect(rectangle(page.mediabox, identity), rectangle(page.cropbox, identity))
            page_area = abs(area(clip))
            seen_streams = []
            walk(page, page.get("/Resources"), identity, clip, page_area, 0)
        except Exception:
            complete = False
            continue
    if not complete:
        return None, None
    scale = len(pages) / len(walked)
    return round(by_area * scale), round(by_pixels * scale)


def _count_embedded_images(data: bytes) -> tuple[int | None, int | None]:
    """Count XObject images referenced from page, nested form and tiling pattern resources.

    Returns (total_refs, unique_objects), visiting each resource dictionary
    once per page. Unique tracks distinct PDF
    indirect-object references, a coarse stand-in for the platform's
    de-duplication of visually identical images: a logo embedded once and
    referenced by every page counts as one unique object, while the
    same visual logo re-encoded per page counts as N. The fallback uses
    `unique` when significant placements cannot be measured.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
    except (PdfReadError, PDFSyntaxError):
        return None, None
    total = 0
    seen_object_ids: set[tuple[int, int]] = set()
    for page in reader.pages:
        try:
            pending = [page.get("/Resources")]
            seen_resources: set[int] = set()
            while pending:
                resources = pending.pop()
                if resources is None:
                    continue
                resources = resources.get_object() if hasattr(resources, "get_object") else resources
                # Forms and patterns can share resources or reference each other cyclically.
                if id(resources) in seen_resources:
                    continue
                seen_resources.add(id(resources))
                for kind in ("/XObject", "/Pattern"):
                    objects = resources.get(kind)
                    if objects is None:
                        continue
                    objects = objects.get_object() if hasattr(objects, "get_object") else objects
                    for name in objects:
                        obj = objects.raw_get(name) if hasattr(objects, "raw_get") else objects[name]
                        target = obj.get_object() if hasattr(obj, "get_object") else obj
                        if target.get("/Subtype") == "/Form" or target.get("/PatternType") == 1:
                            pending.append(target.get("/Resources"))
                        elif target.get("/Subtype") == "/Image":
                            total += 1
                            # IndirectObject exposes (idnum, generation); fall back
                            # to id() for non-indirect refs.
                            if hasattr(obj, "idnum") and hasattr(obj, "generation"):
                                key = (obj.idnum, obj.generation)
                            else:
                                key = (id(target), 0)
                            seen_object_ids.add(key)
        except Exception:
            return None, None
    return total, len(seen_object_ids)


def _extract_text_fast(path: Path, data: bytes) -> str | None:
    """Use pdftotext (Poppler) if available, fall back to pdfminer.

    pdftotext is C-compiled and processes ~100 pages/sec on digital
    PDFs; pdfminer.six processes ~5-10 pages/sec. On a multi-MB
    text-dense PDF that's a 10-20× speedup, which is the difference
    between a usable corpus scan and a multi-day one.
    """
    if _PDFTOTEXT:
        try:
            result = subprocess.run(
                [_PDFTOTEXT, "-q", "-layout", "-enc", "UTF-8", str(path), "-"],
                capture_output=True,
                timeout=60,
                check=False,
            )
            if result.returncode == 0 and result.stdout:
                return result.stdout.decode("utf-8", errors="replace")
        except (subprocess.TimeoutExpired, OSError):
            pass
    try:
        return extract_text(io.BytesIO(data)) or ""
    except Exception:
        return None


def estimate_pdf(path: Path, fast: bool = False) -> tuple[CreditBand, dict]:
    """Estimate a PDF's unit count.

    fast=False (default): full per-file analysis — page count,
        per-page text extraction, embedded-image enumeration. Most
        accurate, but ~1-3 sec per file.

    fast=True: skip text extraction and embedded-image enumeration.
        Use file-size as a corner alongside page count. ~10-50× faster
        per file. Still uses pdftotext when available, but only for
        cheap header reads, not full extraction.
    """
    data = path.read_bytes()
    # A PDF that cannot be parsed (encrypted, damaged) raises: the scanner then counts it by size only
    # and reports it, instead of inventing pages and tokens.
    raw_pages, pages = _count_pages(data)

    if fast:
        # Fast path: page count (cheap via pypdf trailer) + pdftotext
        # for the token side if Poppler is available. Skip
        # embedded-image enumeration (the slow part). Skip filesize
        # corner for PDFs — PDF filesize is dominated by embedded
        # image bytes, NOT by text-dense content, so it produces
        # wildly wrong estimates on image-heavy decks. Page count is
        # the only consistently-meaningful PDF signal.
        if _PDFTOTEXT:
            try:
                result = subprocess.run(
                    [_PDFTOTEXT, "-q", "-enc", "UTF-8", str(path), "-"],
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                text = result.stdout.decode("utf-8", errors="replace") if result.returncode == 0 else ""
            except (subprocess.TimeoutExpired, OSError):
                text = ""
        else:
            text = ""
        raw_tokens = count_tokens(text) if text else pages * _SCANNED_PAGE_TOKEN_FLOOR
        body_tokens = apply_fast_overhead(raw_tokens, "pdf")
        band = band_for(
            pages=pages,
            tokens_low=body_tokens,
            tokens_expected=body_tokens,
            tokens_high=body_tokens,
        )
        return band, {
            "kind": "pdf",
            "pages": pages,
            "pages_raw": raw_pages,
            "presplit_adjusted": pages != raw_pages,
            "fast_mode": True,
            "pdftotext_used": _PDFTOTEXT is not None and bool(text),
            "ocr_pages_est": None,
            "scanned": None,
            "body_tokens_extracted": raw_tokens if text else None,
            "body_tokens_with_overhead": body_tokens,
            "tokens_low": body_tokens,
            "tokens_expected": body_tokens,
            "tokens_high": body_tokens,
        }

    text = _extract_text_fast(path, data)
    body_tokens = count_tokens(text) if text and text.strip() else 0
    # Pages without a usable text layer go through OCR in the platform. pdftotext and
    # pdfminer both separate pages with form feeds; count the near-empty ones. When the
    # split does not line up with the page count, fall back to the document-wide verdict.
    # Collapse layout padding before the character threshold, preserving word separators.
    page_texts = (text or "").split("\x0c")
    try:
        splits = _page_splits(data)  # oversized pages are split before OCR: count pages per source page
    except Exception:
        splits = [1] * raw_pages
    if text is None:
        ocr_pages_est = None
    elif len(page_texts) >= max(1, raw_pages // 2):
        ocr_pages_est = sum(splits[i] for i in range(min(raw_pages, len(splits)))
                            if i >= len(page_texts) or len(" ".join(page_texts[i].split())) < 200)
    else:
        ocr_pages_est = pages if body_tokens < raw_pages * 50 else 0
    if ocr_pages_est is not None:
        ocr_pages_est = min(ocr_pages_est, pages)

    n_images_total, n_images_unique = _count_embedded_images(data)
    n_images_significant, n_images_sig_pixels = _significant_images(data)
    # description text is counted for images that get described: those drawn at >= 5 % of the page
    # When placement data cannot be read, use the available embedded-image references.
    image_count = n_images_significant if n_images_significant is not None else (n_images_unique or 0)
    img_low = image_count * SHORT_TOKENS_LOW
    img_exp = image_count * SHORT_TOKENS_EXPECTED
    img_high = image_count * SHORT_TOKENS_HIGH

    is_scanned = ocr_pages_est == pages if ocr_pages_est is not None else None
    # Use the same scanned-page count for every band. Missing text uses a per-page
    # token allowance for the estimate without reporting measured scan or text counts.
    ocr_token_pages = ocr_pages_est if ocr_pages_est is not None else pages
    body_low = body_tokens + ocr_token_pages * _SCANNED_LOW_TOK
    body_exp = body_tokens + ocr_token_pages * _SCANNED_PAGE_TOKEN_FLOOR
    body_high = body_tokens + ocr_token_pages * _SCANNED_HIGH_TOK

    band = band_for(
        pages=pages,
        tokens_low=body_low + img_low,
        tokens_expected=body_exp + img_exp,
        tokens_high=body_high + img_high,
    )
    detail = {
        "kind": "pdf",
        "pages": pages,
        "pages_raw": raw_pages,
        "presplit_adjusted": pages != raw_pages,
        "scanned": is_scanned,
        "approx": bool(ocr_pages_est) or text is None or n_images_significant is None,
        "ocr_pages_est": ocr_pages_est,
        "body_tokens_extracted": body_tokens if text is not None else None,
        "n_images_total": n_images_total,
        "n_images_unique": n_images_unique,
        "n_images_significant": n_images_significant,  # drawn at >= 5 % of the page (the ones that get described)
        "n_images_sig_pixels": n_images_sig_pixels,    # >= 100x100 px and >= 5 KB
        "pdftotext_used": _PDFTOTEXT is not None,
        "tokens_low": body_low + img_low,
        "tokens_expected": body_exp + img_exp,
        "tokens_high": body_high + img_high,
    }
    if n_images_significant is None:
        detail["image_count_fallback"] = ("Using embedded-image references; image placements could not be read."
                                          if n_images_unique is not None else
                                          "Image counts unavailable; image-description tokens omitted.")
    return band, detail
