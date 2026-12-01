"""poma-estimate CLI entrypoint."""

import argparse
import logging
import os
import re
import sys
import warnings
from pathlib import Path

from rich.console import Console

# pdfminer + pypdf are noisy by default on malformed/encrypted PDFs.
# Their warnings are diagnostic, not actionable for a credit estimate.
logging.getLogger("pdfminer").setLevel(logging.ERROR)
logging.getLogger("pypdf").setLevel(logging.ERROR)
warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")
warnings.filterwarnings("ignore", module="PIL")  # large-image and corrupt-EXIF notices: noise for an estimate

from poma_estimate import __version__
from poma_estimate.output import archive_summary, render_two_numbers, stage_line
from poma_estimate.progressive import scan_progressive
from poma_estimate.terminal import safe_terminal_output, visible


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        if message.startswith("unrecognized arguments:"):
            message = "unrecognized arguments"
        elif ": ignored explicit argument " in message:
            message = message.partition(": ignored explicit argument ")[0] + ": does not take a value"
        super().error(visible(message))


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="poma-estimate",
        add_help=False,
        allow_abbrev=False,
        description=(
            "Scan a folder (or single file) and print two lines: the estimated PrimeCut pages and "
            "the index4.ai files, storage and distribution to send for a custom quote. Hidden files and symlinks are skipped."
        ),
    )
    p.add_argument("path", type=Path, nargs="?", help="folder or file to scan (asked for if omitted)")
    p.add_argument("--help", action="help", help="show this help message and exit")
    p.add_argument(
        "--version",
        action="version",
        version=f"poma-estimate {__version__}",
    )
    return p


@safe_terminal_output
def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.path is None:
        if not sys.stdin.isatty():
            print("error: no folder given. Usage: poma-estimate <folder>", file=sys.stderr)
            return 2
        print("Drag the folder to scan into this window, then press Enter: ", end="", file=sys.stderr, flush=True)
        raw = input()
        raw = raw.strip().strip("'\"")
        if os.name != "nt":  # POSIX drag-and-drop escapes spaces etc.; Windows paths use backslashes as separators
            raw = re.sub(r"\\(.)", r"\1", raw)
        args.path = Path(raw).expanduser()
    root: Path = args.path.resolve()
    if not root.exists() and str(args.path).strip() != str(args.path):
        root = Path(str(args.path).strip()).expanduser().resolve()  # a dragged path carries a trailing space
    if not root.exists():
        print("error: the selected path does not exist; check the folder or file you selected.", file=sys.stderr)
        return 2

    from poma_estimate.result_file import display_location, result_paths, write_result
    paths = result_paths(root=root)
    print("This tool works on this computer and opens no network connection itself.\n"
          "You may switch off the internet while it runs.",
          file=sys.stderr, flush=True)
    print("The tool will try to save a result file, normally on your Desktop; "
          "the exact place is printed at the end.", file=sys.stderr, flush=True)
    handoff = "Send the result file, or copy the text between the two lines, to POMA"
    print(handoff + ".", file=sys.stderr, flush=True)

    err = Console(stderr=True, highlight=False, width=200)
    err.print("Scanning… (press Ctrl+C to stop and keep the estimate so far)",
              style="dim", markup=False)

    def on_stage(est) -> None:
        err.print(visible(stage_line(est)), style="dim", markup=False)

    report, est = scan_progressive(
        root,
        recursive=True,
        include_icloud=False,
        workers=min(8, os.cpu_count() or 1),
        budget=600.0,
        on_stage=on_stage,
        processes=True,
    )

    if est.stopped == "stopped by user":
        err.print("Stopped early by Ctrl+C; the results below keep the estimate so far."
                  + (" The folder walk is incomplete; only discovered files are included."
                     if report.walk_incomplete else "")
                  + (" No files were measured; this is a size-based guess." if not est.measured else
                     " Unmeasured files are estimated from samples or size."),
                  markup=False)

    print("----- copy from here -----", flush=True)
    render_two_numbers(report, est)
    print("----- to here -----", flush=True)
    if est.stopped == "time budget reached" and report.walk_incomplete:
        print("The time limit ended the folder walk; only discovered files are included.",
              file=sys.stderr, flush=True)
    if est.stopped == "time budget reached" and est.eta_all:
        total = est.elapsed + est.eta_all
        err.print(f"The time limit (600 s) ended the scan with {est.measured:,} of {est.total:,} files "
                  f"measured. Measuring every file would take about {max(1, round(total / 60))} min in total.",
                  markup=False)
    if report.unreadable_dirs:
        err.print(f"warning: {report.unreadable_dirs:,} folder(s) could not be read"
                  + (" and the folder walk was cut short" if report.walk_incomplete else "")
                  + "; files in them are not counted.", markup=False)
    if report.cloud_dirs_skipped:
        err.print(f"{report.cloud_dirs_skipped:,} online-only folder(s) were not listed; their contents are not counted.",
                  markup=False)
    if report.result_files_skipped:
        err.print(f"{report.result_files_skipped:,} earlier poma-estimate result files in this folder were not counted.",
                  markup=False)
    if report.icloud_skipped:
        from poma_estimate.measures import _fmt_bytes
        print(f"{len(report.icloud_skipped):,} files ({_fmt_bytes(report.cloud_skipped_bytes)}) "
              "are stored online only and were not counted. "
              "Make them available offline and run again to include them.", file=sys.stderr, flush=True)
    failed = [r for r in report.results if r.error]
    if failed:
        err.print(f"{len(failed):,} of the measured files could not be read (for example password-protected or damaged); "
                  "they and the files they stand for are counted by size only.",
                  markup=False)
        for result in failed[:20]:
            path = result.path.relative_to(root) if result.path != root else result.path.name
            print(f"  {visible(path)}: {visible(result.error)}", file=sys.stderr, flush=True)
        if len(failed) > 20:
            print(f"  and {len(failed) - 20:,} more", file=sys.stderr, flush=True)
    a = archive_summary(report)
    if a["measured"]:
        msg = (f"Archives are counted by their estimated contents (the {a['measured']:,} measured ones hold "
               f"~{a['unpacked_units_est']:,} units); POMA does not unpack archives, so unpack them before upload")
        if a["not_listed"]:
            msg += f"; {a['not_listed']:,} of the measured ones could not be listed and are estimated from their size"
        err.print(msg + ".", style="dim", markup=False)
    try:
        destination = write_result(paths, report, est, root)
    except OSError as exc:
        print(f"error: {visible(exc)}; copy the text between the two lines and send it to POMA. "
              "Nothing has been sent automatically.",
              file=sys.stderr)
        return 1
    location = display_location(destination)
    print(f"Result file: {visible(location)}", flush=True)
    print(handoff + "; nothing has been sent automatically.", flush=True)
    return 0


def _reap_children() -> None:
    """SIGTERM direct children (e.g. a stuck pdftotext) so none outlive us."""
    if os.name != "posix":
        return
    import signal
    import subprocess
    try:
        out = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return
    for line in out.split():
        try:
            os.kill(int(line), signal.SIGTERM)
        except (ValueError, OSError):
            pass


@safe_terminal_output
def run() -> None:
    """Entry point: exit hard after flushing, so a worker thread stuck in a
    broken file can never keep the process alive past the time budget."""
    import multiprocessing
    multiprocessing.freeze_support()  # the frozen binary re-runs itself as each worker process
    rc = 1
    try:
        try:
            rc = main()
        except SystemExit as e:  # argparse --help / --version / usage errors
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except KeyboardInterrupt:
            rc = 130
        except BrokenPipeError:
            rc = 141
        except Exception:
            print("Something went wrong inside the tool. Nothing was sent. Any results already printed still stand. "
                  "If a complete copy block was printed, copy only the text between the two lines to POMA.",
                  file=sys.stderr)
            rc = 1
        for f in (sys.stdout, sys.stderr):
            try:
                f.flush()
            except Exception:
                pass
        _reap_children()
    finally:
        os._exit(rc)


if __name__ == "__main__":
    run()
