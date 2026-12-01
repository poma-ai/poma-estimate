"""Output formatting: human-readable table + JSON.

Display intent: report a single rounded unit count per file and per
total. Internal low/expected/high bands stay in the JSON output for
power users who want to see uncertainty, but the human table reads as
"~25 units" — honest about the precision the underlying heuristics
actually have. See credit_math.round_estimate for the rounding ladder.
"""

import json
import math
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from poma_estimate import distribution
from poma_estimate import measures as M
from poma_estimate.credit_math import CreditBand, round_estimate
from poma_estimate.difficulty import pdf_estimate_method
from poma_estimate.scan import FileResult, ScanReport
from poma_estimate.terminal import visible



def _approx(n: int) -> str:
    """Render a credit count with the ~ prefix and locale grouping."""
    rounded = round_estimate(n)
    if rounded == 0:
        return "0"
    return f"~{rounded:,}"


def _fmt_tokens(d: dict) -> str:
    exp = d.get("tokens_expected", 0)
    return f"{exp:,}"


def headline(est) -> str:
    """'~740,000 units'; '(±3%)' while it is still a sample; '(rough guess)' first."""
    n = _approx(int(est.expected))
    if est.measured == 0:
        return f"{n} units (rough guess)"
    if est.complete or est.rel_err < 0.005:
        return f"{n} units"
    return f"{n} units (±{max(1, round(est.rel_err * 100))}%)"


def stage_line(est) -> str:
    """One progress line per stage, printed as the estimate homes in."""
    if est.measured == 0:
        what = "walked, size-based guess"
    elif est.complete and not est.unreadable_files:
        what = "all files measured"
    elif est.complete:
        what = f"all files visited ({est.unreadable_files:,} could not be read)"
    else:  # the share actually measured, not the stage's target share
        what = f"{100 * est.measured / max(1, est.total):.1f}% measured ({est.measured:,}/{est.total:,} files)"
    if est.stopped:
        what += f" ({est.stopped})"
    ahead = []
    if est.rel_err_at_budget is not None and est.rel_err_at_budget < est.rel_err - 0.005:
        ahead.append(f"~±{max(1, round(est.rel_err_at_budget * 100))}% by the time limit")
    if est.eta_all is not None:
        ahead.append(f"all files in ~{_duration(est.eta_all)}")
    return f"  {est.elapsed:6.1f}s  {what:<44} {headline(est):<30} {' · '.join(ahead)}".rstrip()


def _duration(s: float) -> str:
    if s < 90:
        return f"{max(1, round(s))} s"
    if s < 5400:
        return f"{round(s / 60)} min"
    return f"{s / 3600:.1f} h"


COUNTS_SCHEMA = "counts-2"  # version of the per-group count fields
UNIT_RULE = ("per file, the largest of: its pages, its started minutes of audio or video, its 1,000-token "
             "blocks of delivered text, and 1; an archive counts the supported files inside it (0 if none); "
             "summed over the files")


def index4ai_figure(report: ScanReport, est) -> dict:
    """index4.ai files and bytes from the per-group counts. Exact only when the walk finished, every
    archive was measured and listed, and no file dropped out; other files' counts and sizes are known
    from the walk itself, measured or not."""
    i4 = dict(getattr(est, "index4ai", None) or M.index4ai_totals(est.counts or {}))  # unrounded sums
    i4["exact"] = bool(i4["exact"] and not report.walk_incomplete and not report.unreadable_dirs
                       and not getattr(est, "archives_pending", 0) and not getattr(est, "files_dropped", 0))
    return i4


def pages_figure(est) -> dict:
    """Line 1's per-file sum as a plain integer (half rounds up), never above the unit count."""
    p = getattr(est, "pages_estimate", None)
    p = est.expected if p is None else p
    n = min(int(math.floor(p + 0.5)), int(math.floor(est.expected + 0.5)))
    return {"pages": n, "display": n}


def primecut_line(est) -> str:
    return f"Estimated PrimeCut pages billed at current rates (not guaranteed): {pages_figure(est)['display']:,}"


def index4ai_index(report: ScanReport, est) -> dict:
    """The index4.ai figure plus the distribution over the seven kinds (distribution.py)."""
    i4 = index4ai_figure(report, est)
    rows = distribution.shares(getattr(est, "index_kinds", None) or {})
    return {"files": i4["files"], "bytes": i4["bytes"], "exact": i4["exact"],
            "kinds": [{"kind": r["kind"], "share_pct": r["share_pct"], "difficulty": round(r["difficulty"], 2)}
                      for r in rows], "_rows": rows}


def index4ai_line(report: ScanReport, est) -> str:
    x = index4ai_index(report, est)
    approx = "" if x["exact"] else "~"
    line = ("Estimated index4.ai distribution/difficulty index (submit this for custom pricing): "
            f"{approx}{M._n(x['files'], 'file', 'files')}, {approx}{M._fmt_bytes(x['bytes'])}")
    if x["_rows"]:
        line += "; " + ", ".join(f"{r['kind']} {r['share_text']}/{distribution.fmt_index(r['difficulty'])}"
                                 for r in x["_rows"])
    return line


def scan_payload(report: ScanReport, est) -> dict:
    """What a scan code carries: the per-group counts and how much of the folder was walked and
    measured. No file names or paths, and no figure computed from the counts (no pages total, no
    estimate, no index4.ai figure)."""
    from poma_estimate import __version__, scancode
    from poma_estimate.detail_counts import measured_distributions
    return {
        "schema": scancode.SCHEMA,
        "tool": __version__,
        "counts_schema": COUNTS_SCHEMA,
        "counts": est.counts or {},
        "measured_distributions": measured_distributions(report),
        "files_counted": est.total,
        "files_measured": est.measured,
        "bytes_counted": est.total_bytes,
        "bytes_measured": est.measured_bytes,
        "complete": est.complete,
        "archives_not_measured": int(getattr(est, "archives_pending", 0) or 0),
        "files_dropped": int(getattr(est, "files_dropped", 0) or 0),
        "unreadable_folders": report.unreadable_dirs,
        "walk_incomplete": report.walk_incomplete,
        "ignored_files": report.unsupported,
        "icloud_skipped": len(report.icloud_skipped),
        "cloud_skipped_bytes": report.cloud_skipped_bytes,
    }


def scan_code(report: ScanReport, est) -> str:
    from poma_estimate import scancode
    return scancode.encode(scan_payload(report, est))


def products_lines(report: ScanReport, est) -> list[str]:
    return [primecut_line(est), index4ai_line(report, est)]


def render_two_numbers(report: ScanReport, est, console: Console | None = None, details: bool = True) -> None:
    """Default output on stdout: two result lines followed by per-file-type counts. Plain writes, not Rich, so a narrow
    terminal cannot wrap them."""
    lines = products_lines(report, est) + (M.describe(est.counts or {}) if details else [])
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def render_summary(report: ScanReport, est, root: Path, console: Console) -> None:
    """Headline numbers plus context lines for package callers."""
    errored = est.unreadable_files

    console.print()
    console.print(headline(est), style="bold", markup=False)
    console.print()

    bits = [f"{est.total:,} files counted"]
    if not est.complete:
        bits.append(
            f"estimated from a random sample of {est.measured:,} "
            f"({est.measured_bytes / max(1, est.total_bytes):.0%} of the data)"
        )
    if est.approx_files:
        bits.append(f"{est.approx_files:,} large or media files estimated from partial reads")
    if report.unsupported:
        bits.append(f"{report.unsupported:,} ignored (other file types)")
    if errored:
        bits.append(f"{errored:,} unreadable")
    if report.unreadable_dirs:
        bits.append(f"{report.unreadable_dirs:,} folders or files could not be inspected, so the total is incomplete")
    if report.walk_incomplete:
        bits.append("folder listing stopped early, so the total is incomplete")
    if report.icloud_skipped:
        bits.append(
            f"{len(report.icloud_skipped):,} online-only files skipped and not counted"
        )
    console.print(", ".join(bits), style="dim", markup=False)
    if est.stopped:
        console.print(f"stopped early ({visible(est.stopped)}); the figure is the best estimate so far", style="dim", markup=False)
    lo, hi = _approx(int(est.low)), _approx(int(est.high))
    if est.expected and lo != hi and (est.high - est.low) > 0.03 * est.expected:
        console.print(f"likely range: {lo} to {hi} units", style="dim", markup=False)


def render_table(report: ScanReport, est, root: Path, console: Console) -> None:
    """Per-file table for package callers."""
    results = report.results
    table = Table(title=Text(f"Estimate — {visible(root)}"), show_lines=False)
    table.add_column("File", overflow="fold")
    table.add_column("Type", justify="left")
    table.add_column("Pages", justify="right")
    table.add_column("Tokens", justify="right")
    table.add_column("Units (est.)", justify="right", style="bold")
    table.add_column("Notes", overflow="fold")

    for r in results:
        notes_parts = []
        if r.ext == "pdf":
            method = pdf_estimate_method(r.detail, unreadable=bool(r.error))
            notes_parts.append(method.get("fallback", "detailed PDF estimate"))
            if r.detail.get("image_count_fallback"):
                notes_parts.append(r.detail["image_count_fallback"])
        if r.detail.get("scanned"):
            notes_parts.append("scanned")
        if r.detail.get("presplit_adjusted"):
            raw = r.detail.get("pages_raw")
            if raw is not None:
                notes_parts.append(f"presplit {raw}→{r.detail['pages']}")
        n_total = r.detail.get("n_images_total")
        n_unique = r.detail.get("n_images_unique")
        if n_total:
            if n_unique is not None and n_unique != n_total:
                notes_parts.append(f"{n_unique}u/{n_total} img")
            else:
                notes_parts.append(f"{n_total} img")
        elif r.detail.get("n_images"):
            notes_parts.append(f"{r.detail['n_images']} img")
        if r.detail.get("real_ext") and r.detail.get("claimed_ext"):
            notes_parts.append(
                f"misnamed (.{r.detail['claimed_ext']} → .{r.detail['real_ext']})"
            )
        if r.error:
            notes_parts.append(f"err: {r.error}")
        # Text renderables keep every cell literal, including reader diagnostics and metadata.
        table.add_row(*(Text(visible(cell)) for cell in (
            str(r.path.relative_to(root) if r.path != root else r.path.name),
            r.detail.get("kind", r.ext or "?"),
            str(r.detail.get("pages", "?")),
            _fmt_tokens(r.detail),
            _approx(r.band.expected),
            ", ".join(notes_parts) or "",
        )))

    console.print(table)
    render_summary(report, est, root, console)


def archive_summary(report: ScanReport) -> dict:
    """Archives found among the measured files: they count by their estimated contents (POMA
    does not unpack them, so upload them unpacked); `unpacked_*` is that size-based guess."""
    arch = [r.detail for r in report.results if (r.detail or {}).get("kind") == "archive"]
    states = {}
    for d in arch:
        s = d.get("archive_toc", "unreadable")
        states[s] = states.get(s, 0) + 1
    return {
        "measured": len(arch),
        "listed": states.get("listed", 0),
        "not_listed": len(arch) - states.get("listed", 0),  # unreadable, too large, compressed tar, rar/7z, truncated
        "listing_states": states,
        "members": sum(d.get("archive_members", 0) for d in arch),
        "member_bytes": sum(d.get("archive_member_bytes", 0) for d in arch),
        "supported_members": sum(d.get("archive_supported_members", 0) for d in arch),
        "unpacked_units_est": round(sum(d.get("unpacked_units_est", 0) for d in arch)),
        "estimated_from_size": len(arch) - states.get("listed", 0),
    }


def render_json(report: ScanReport, est, root: Path, with_scan_code: bool = False) -> str:
    """JSON output keeps raw low/expected/high (`files` lists the measured files only) so downstream code can do
    its own rounding or uncertainty propagation.
    """
    from poma_estimate.progressive import rough_units
    rows = []
    for r in report.results:
        group, counts = M.counts_for_result(r)
        if r.error:  # counted by its size, like in the totals (combine: 0.5x / 1x / 2x the size guess)
            y = rough_units(r.ext, r.size_bytes)
            band = {"low": max(1, round(0.5 * y)), "expected": max(1, round(y)), "high": max(1, round(2 * y))}
        else:
            band = {"low": r.band.low, "expected": r.band.expected, "high": r.band.high}
        u = round_estimate(band["expected"])
        rows.append({
            "path": str(r.path),
            "ext": r.ext,
            "size_bytes": r.size_bytes,
            "units": u,  # an unreadable file is counted by its size, like in the totals
            "units_raw": band,
            "group": group,
            "counts": counts,
            "detail": ({**r.detail, "page_estimate": pdf_estimate_method(r.detail, unreadable=bool(r.error))}
                       if r.ext == "pdf" else r.detail),
            "error": r.error,
        })
    i4 = index4ai_figure(report, est)
    payload = {
        "root": str(root),
        "unit": "PrimeCut page",
        "unit_rule": UNIT_RULE,
        "archives": archive_summary(report),
        "total_units": round_estimate(int(est.expected)),
        "primecut_pages_estimate": pages_figure(est),
        "index4ai_index": {k: v for k, v in index4ai_index(report, est).items() if k != "_rows"},
        "index4ai": {"files": i4["files"], "bytes": i4["bytes"], "exact": i4["exact"],
                     "archives_counted_as_one_file": i4["archives_counted_as_one_file"]},
        "total_units_raw": {
            "low": round(est.low),
            "expected": round(est.expected),
            "high": round(est.high),
        },
        "counts_schema": COUNTS_SCHEMA,
        "counts": est.counts or {},
        "complete": est.complete,
        "stopped": est.stopped,
        "exact": est.exact,
        "approximate_files": est.approx_files,
        "unreadable_folders": report.unreadable_dirs,
        "relative_error_95": round(est.rel_err, 4),
        "files_counted": est.total,
        "files_measured": est.measured,
        "bytes_counted": est.total_bytes,
        "bytes_measured": est.measured_bytes,
        "walk_incomplete": report.walk_incomplete,
        "files": rows,
        "icloud_skipped": [str(p) for p in report.icloud_skipped],
        "cloud_skipped_bytes": report.cloud_skipped_bytes,
        "ignored_files": report.unsupported,
    }
    if with_scan_code:
        payload["scan_code"] = scan_code(report, est)
    return json.dumps(payload, indent=2, ensure_ascii=True)  # safe on any console encoding (e.g. Windows cp1252)
