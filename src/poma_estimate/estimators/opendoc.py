"""OpenDocument formats: .odt, .ods, .odp.

ODF is a zip with content.xml + meta.xml. We pull text via odfpy and
count embedded images by scanning the Pictures/ folder in the zip.
"""

import re
import zipfile
from pathlib import Path

from poma_estimate.credit_math import CreditBand, band_for
from poma_estimate.estimators.office import (
    SHORT_TOKENS_EXPECTED,
    SHORT_TOKENS_HIGH,
    SHORT_TOKENS_LOW,
)
from poma_estimate.tokenizer import count_tokens

OPENDOC_EXTS = {"odt", "ods", "odp"}

_CHARS_PER_PAGE_FALLBACK = 3000


_NS = {k: f"urn:oasis:names:tc:opendocument:xmlns:{v}" for k, v in (
    ("office", "office:1.0"), ("draw", "drawing:1.0"), ("presentation", "presentation:1.0"),
    ("table", "table:1.0"), ("chart", "chart:1.0"))}
_DRAWN = {"image", "object", "object-ole", "plugin", "custom-shape", "rect", "ellipse", "circle", "line",
          "polyline", "polygon", "path", "connector", "measure", "regular-polygon"}


def _odp_slides(content: bytes) -> tuple[int, int]:
    """(slides, slides read visually) from an ODP's content.xml, parsed by namespace. Like PPTX, a
    slide is read visually when it holds a picture, chart, embedded object, table or drawing shape,
    or hardly any visible text (30 characters or fewer). Speaker notes are not part of the slide."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(content)
    q = lambda ns, local: f"{{{_NS[ns]}}}{local}"
    pres = root.find(f"{q('office', 'body')}/{q('office', 'presentation')}")
    pages = pres.findall(q("draw", "page")) if pres is not None else []
    notes, drawn = q("presentation", "notes"), {q("draw", n) for n in _DRAWN} | {q("table", "table")}
    visual = 0
    for page in pages:
        chars, is_visual, stack = 0, False, [page]
        while stack and not is_visual:
            el = stack.pop()
            if el.tag == notes:
                continue
            if el.tag in drawn or str(el.tag).startswith(f"{{{_NS['chart']}}}"):
                is_visual = True
                break
            chars += len((el.text or "").strip()) + (len((el.tail or "").strip()) if el is not page else 0)
            stack.extend(el)
        visual += is_visual or chars <= 30
    return len(pages), visual


def _read_text_via_odfpy(path: Path) -> str:
    """Try odfpy's text walker, fall back to raw XML strip if unavailable."""
    try:
        from odf.opendocument import load  # type: ignore[import-untyped]
        from odf.element import Element  # type: ignore[import-untyped]
        from odf import text as odf_text  # type: ignore[import-untyped]
    except ImportError:
        # Fallback: extract content.xml and strip tags.
        with zipfile.ZipFile(path) as zf:
            content = zf.read("content.xml").decode("utf-8", errors="replace")
        import re
        return re.sub(r"<[^>]+>", " ", content)

    doc = load(str(path))
    chunks: list[str] = []

    _REPEAT_CAP = 10_000  # bound the expansion of repeated rows/cells
    _EXPAND_BUDGET = 2_000_000  # characters added by repetition, whole document
    expanded, truncated = [0], [False]

    def _repeat(node) -> int:
        for (_, local), v in getattr(node, "attributes", {}).items():  # odfpy keys are (namespace, local name)
            if local in ("number-rows-repeated", "number-columns-repeated") and v:
                try:
                    return max(1, min(int(v), _REPEAT_CAP))
                except ValueError:
                    return 1
        return 1

    def _walk(node: object) -> None:
        if isinstance(node, Element):
            n = _repeat(node) if getattr(node, "qname", (None, ""))[1] in ("table-row", "table-cell") else 1
            if n > 1:
                start = len(chunks)
                for child in node.childNodes:
                    _walk(child)
                block = chunks[start:]
                if block:
                    size = sum(len(b) for b in block)
                    room = max(0, _EXPAND_BUDGET - expanded[0])  # bound total expansion across the document
                    reps = min(n - 1, room // max(1, size))
                    chunks.extend(block * reps)
                    expanded[0] += reps * size
                    if reps < n - 1:
                        truncated[0] = True
                return
            for child in node.childNodes:
                _walk(child)
        else:
            data = getattr(node, "data", None)
            if data:
                chunks.append(str(data))

    # doc.text exists for .odt only; .ods/.odp keep their content under spreadsheet/presentation
    _walk(doc.body)
    return "\n".join(chunks)


def _count_pictures(path: Path) -> int:
    with zipfile.ZipFile(path) as zf:
        return sum(1 for n in zf.namelist() if n.startswith("Pictures/") and not n.endswith("/"))


def estimate_opendoc(path: Path) -> tuple[CreditBand, dict]:
    ext = path.suffix.lstrip(".").lower()
    text = _read_text_via_odfpy(path)
    body_tokens = count_tokens(text)
    from poma_estimate.estimators.office import _media_images
    n_images = _count_pictures(path)
    n_images_significant = _media_images(path, "Pictures/")[1]

    if ext == "odt":
        # paginated text doc — heuristic chars-per-page
        pages = max(1, (len(text) + _CHARS_PER_PAGE_FALLBACK - 1) // _CHARS_PER_PAGE_FALLBACK)
    elif ext == "odp":
        # presentation: slides are the draw:page elements of office:presentation
        with zipfile.ZipFile(path) as zf:
            n_slides, visual_slides = _odp_slides(zf.read("content.xml"))
        pages = max(1, n_slides)
    else:
        # spreadsheet — 1 page like xlsx
        pages = 1

    img_low = n_images_significant * SHORT_TOKENS_LOW  # only described images produce text
    img_exp = n_images_significant * SHORT_TOKENS_EXPECTED
    img_high = n_images_significant * SHORT_TOKENS_HIGH
    band = band_for(
        pages=pages,
        tokens_low=body_tokens + img_low,
        tokens_expected=body_tokens + img_exp,
        tokens_high=body_tokens + img_high,
    )
    return band, {
        "kind": ext,
        "pages": pages,
        **({"visual_slides": visual_slides} if ext == "odp" else {}),
        "body_tokens": body_tokens,
        "n_images_total": n_images,
        "n_images_unique": n_images,
        "n_images_significant": n_images_significant,
        "tokens_low": body_tokens + img_low,
        "tokens_expected": body_tokens + img_exp,
        "tokens_high": body_tokens + img_high,
    }
