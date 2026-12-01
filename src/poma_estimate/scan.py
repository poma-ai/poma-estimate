"""Folder walker + dispatch."""

import os
import stat
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from poma_estimate.credit_math import CreditBand
from poma_estimate.magic import detect_real_ext
from poma_estimate.result_file import is_result_file, is_result_name
from poma_estimate.estimators import (
    EPUB_EXTS,
    HTML_EXTS,
    IMAGE_EXTS,
    LEGACY_OFFICE_EXTS,
    LEGACY_WORD_EXTS,
    OFFICE_EXTS,
    OPENDOC_EXTS,
    RTF_EXTS,
    TEXT_EXTS,
    estimate_epub,
    estimate_html,
    estimate_image,
    estimate_legacy_office,
    estimate_legacy_word,
    estimate_office,
    estimate_opendoc,
    estimate_pdf,
    estimate_rtf,
    estimate_text,
)
from poma_estimate.estimators.archive import ARCHIVE_EXTS, estimate_archive
from poma_estimate.estimators.media import MEDIA_EXTS, estimate_media


@dataclass
class FileResult:
    path: Path
    ext: str
    size_bytes: int
    band: CreditBand
    detail: dict
    error: str | None = None


@dataclass
class ScanReport:
    """Summary of a folder scan beyond the per-file results."""

    results: list[FileResult] = field(default_factory=list)
    icloud_skipped: list[Path] = field(default_factory=list)
    unsupported: int = 0
    unreadable_dirs: int = 0
    walk_incomplete: bool = False
    cloud_sizes: dict[Path, tuple[str, int]] = field(default_factory=dict)
    cloud_dirs_skipped: int = 0
    result_files_skipped: int = 0

    @property
    def cloud_skipped_bytes(self) -> int:
        return sum(size for _, size in self.cloud_sizes.values())


_SKIPPED_EXTS = {"ds_store"}

# macOS marks iCloud Drive placeholder files (data not on disk) with
# the BSD UF_DATALESS flag. Opening such a file triggers a network
# download — which on a 2k-file Downloads folder means hammering iCloud
# for hundreds of MB. Always skip these; the customer can make them
# available locally before starting a scan.
_UF_DATALESS = 0x40000000


def is_cloud_placeholder(st) -> bool:
    """Metadata only: never open a file or enumerate a directory to decide.

    Windows cloud reparse tags survive hydration; only offline/recall
    attributes indicate unavailable content. Pinned/unpinned flags express
    intent, not current availability. Linux os.stat
    exposes no portable offline/recall attribute; mounted storage remains
    the user's choice. Sparse files alone are not cloud placeholders.
    """
    mask = 0x1000 | 0x40000
    if not stat.S_ISDIR(getattr(st, "st_mode", 0)):
        mask |= 0x400000
    return bool(getattr(st, "st_flags", 0) & _UF_DATALESS
                # FILE_ATTRIBUTE_OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS
                or getattr(st, "st_file_attributes", 0) & mask)


def record_cloud(report: ScanReport, path: Path, st) -> None:
    if stat.S_ISDIR(st.st_mode):
        report.cloud_dirs_skipped += 1
        report.walk_incomplete = True  # contents and their sizes cannot be known without listing
    else:
        record_cloud_file(report, path, path.suffix.lstrip(".").lower(), st.st_size)


def record_cloud_file(report: ScanReport, path: Path, ext: str, size: int) -> None:
    if path not in report.cloud_sizes:
        report.icloud_skipped.append(path)  # retain the existing JSON/schema field
    report.cloud_sizes[path] = (ext, size)


def _is_icloud_placeholder(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return is_cloud_placeholder(st)


def _classify(ext: str) -> str | None:
    if ext == "pdf":
        return "pdf"
    if ext in MEDIA_EXTS:
        return "media"
    if ext in OFFICE_EXTS:
        return "office"
    if ext in LEGACY_OFFICE_EXTS:
        return "legacy_office"
    if ext in LEGACY_WORD_EXTS:
        return "legacy_word"
    if ext in OPENDOC_EXTS:
        return "opendoc"
    if ext in RTF_EXTS:
        return "rtf"
    if ext in EPUB_EXTS:
        return "epub"
    if ext in HTML_EXTS:
        return "html"
    if ext in TEXT_EXTS:
        return "text"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in ARCHIVE_EXTS:
        return "archive"
    return None


def iter_files(root: Path, recursive: bool = True, report: ScanReport | None = None) -> Iterator[Path]:
    """Yield regular files; skip hidden entries and never follow symlinks."""
    st = root.stat(follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode):
        return
    if stat.S_ISDIR(st.st_mode) and is_cloud_placeholder(st):
        if report is not None:
            record_cloud(report, root, st)
        return
    if stat.S_ISREG(st.st_mode):
        if is_cloud_placeholder(st):
            if report is not None and _classify(root.suffix.lstrip(".").lower()) is not None:
                record_cloud(report, root, st)
            return
        yield root
        return
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        if is_cloud_placeholder(st):
                            if report is not None:
                                record_cloud(report, Path(e.path), st)
                            continue
                        if recursive:
                            stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        if is_cloud_placeholder(st):
                            if report is not None and _classify(Path(e.path).suffix.lstrip(".").lower()) is not None:
                                record_cloud(report, Path(e.path), st)
                            continue
                        if is_result_name(e.name) and is_result_file(Path(e.path), st.st_size):
                            if report is not None:
                                report.result_files_skipped += 1
                            continue
                        yield Path(e.path)
                except OSError:
                    continue


def estimate_one(path: Path, fast: bool = False) -> FileResult:
    claimed_ext = path.suffix.lstrip(".").lower()
    st = path.stat(follow_symlinks=False)
    size = st.st_size
    # Recheck at dispatch, before even the magic sniff: cloud state can change
    # after discovery, and callers can also invoke this reader directly.
    if is_cloud_placeholder(st):
        return FileResult(path, claimed_ext, size, CreditBand(0, 0, 0),
                          {"kind": _classify(claimed_ext), "cloud_placeholder": True},
                          "stored online only; not counted")

    # Magic-byte sniff in case the extension lies. detect_real_ext
    # returns None when there's no mismatch, so the hot path is just
    # one tiny read.
    real_ext = detect_real_ext(path, claimed_ext)
    if real_ext is not None and real_ext not in ("zip", "ole"):
        # zip/ole are ambiguous — could be any OOXML/ODF or
        # doc/xls/ppt. Trust the user's extension in those cases; the
        # estimator's own zip+xml fallback handles content-type quirks.
        ext = real_ext
    else:
        ext = claimed_ext

    kind = _classify(ext)
    if kind is None:
        # Unsupported extension: skip with zero band. Caller filters.
        from poma_estimate.credit_math import CreditBand as _CB
        return FileResult(
            path=path, ext=ext, size_bytes=size,
            band=_CB(0, 0, 0), detail={"kind": "skipped"},
            error="unsupported extension",
        )
    try:
        if kind == "archive":
            band, detail = estimate_archive(path, ext)
        elif kind == "media":
            band, detail = estimate_media(path, ext, size)
        elif kind == "pdf":
            band, detail = estimate_pdf(path, fast=fast)
        elif kind == "office":
            band, detail = estimate_office(path, fast=fast)
        elif kind == "legacy_office":
            band, detail = estimate_legacy_office(path)
        elif kind == "legacy_word":
            band, detail = estimate_legacy_word(path)
        elif kind == "opendoc":
            band, detail = estimate_opendoc(path)
        elif kind == "rtf":
            band, detail = estimate_rtf(path)
        elif kind == "epub":
            band, detail = estimate_epub(path)
        elif kind == "html":
            band, detail = estimate_html(path)
        elif kind == "text":
            band, detail = estimate_text(path)
        else:
            band, detail = estimate_image(path)
        if kind == "image":  # the decoded format decides the count, whatever the file is called
            decoded = {"jpeg": "jpg", "mpo": "jpg", "tiff": "tiff", "png": "png", "gif": "gif", "webp": "webp",
                       "bmp": "bmp", "heif": "heic", "ico": "ico"}.get(detail.get("image_format") or "")
            if decoded and not (decoded == ext or {decoded, ext} <= {"tif", "tiff"} or {decoded, ext} <= {"jpg", "jpeg"}):
                ext = decoded
        if real_ext is not None and real_ext != claimed_ext:
            detail["claimed_ext"] = claimed_ext
            detail["real_ext"] = real_ext
        return FileResult(path=path, ext=ext, size_bytes=size, band=band, detail=detail)
    except Exception as exc:
        from poma_estimate.credit_math import CreditBand as _CB
        return FileResult(
            path=path, ext=ext, size_bytes=size,
            band=_CB(0, 0, 0), detail={"kind": kind, "error": str(exc)},
            error=f"{exc.__class__.__name__}: {exc}",
        )


def scan_path(
    root: Path,
    recursive: bool = True,
    include_icloud_placeholders: bool = False,
    fast: bool = False,
    workers: int = 1,
    progress=None,
) -> ScanReport:
    """Walk root, dispatch each file to its estimator.

    workers > 1 uses a ThreadPoolExecutor — most per-file work is I/O
    (disk reads, pdftotext subprocess) where the GIL is released, so
    threads scale well even though the CPU steps are GIL-held. For a
    corpus of millions of files, set workers to cpu_count() or higher.
    """
    report = ScanReport()

    def candidates() -> Iterator[Path]:
        for p in iter_files(root, recursive, report):
            if _classify(p.suffix.lstrip(".").lower()) is None:
                report.unsupported += 1
                continue
            if _is_icloud_placeholder(p):
                record_cloud(report, p, p.stat(follow_symlinks=False))
                continue
            yield p

    def tick() -> None:
        if progress and len(report.results) % 500 == 0:
            progress(len(report.results))

    def accept(result: FileResult) -> None:
        if result.detail.get("cloud_placeholder"):
            record_cloud_file(report, result.path, result.ext, result.size_bytes)
        else:
            report.results.append(result)

    if workers <= 1:
        for p in candidates():
            accept(estimate_one(p, fast=fast))
            tick()
    else:
        # Bounded in-flight window keeps memory flat on huge trees.
        from concurrent.futures import FIRST_COMPLETED, wait
        pending: set = set()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for p in candidates():
                pending.add(pool.submit(estimate_one, p, fast))
                if len(pending) >= workers * 8:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for f in done:
                        accept(f.result())
                    tick()
            for f in as_completed(pending):
                accept(f.result())
        report.results.sort(key=lambda r: str(r.path))
    return report
