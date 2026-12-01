"""Locate and write the small, shareable result without replacing existing files."""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


RESULT_MAX_BYTES = 64 * 1024


def _invalid_constant(value):
    raise ValueError("not a JSON constant")


def is_result_name(name: str) -> bool:
    return name.startswith("poma-estimate-result-") and name.endswith(".json")


def is_result_file(path: Path, size: int | None = None) -> bool:
    """Check the content marker only for small files with the tool's name pattern."""
    if not is_result_name(path.name):
        return False
    try:
        if (path.stat().st_size if size is None else size) > RESULT_MAX_BYTES:
            return False
        with path.open("rb") as stream:
            raw = stream.read(RESULT_MAX_BYTES + 1)
        if len(raw) > RESULT_MAX_BYTES:
            return False
        data = json.loads(raw, parse_constant=_invalid_constant)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return False
    return isinstance(data, dict) and (
        data.get("poma_estimate_result") is True
        or (data.get("format_version") == 1 and data.get("tool_version") == "0.4.0"
            and isinstance(data.get("result_lines"), list) and isinstance(data.get("scan_code"), str)))


def desktop_directory() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                value, _ = winreg.QueryValueEx(key, "Desktop")
            value = winreg.ExpandEnvironmentStrings(value)
            path = Path(value)
            if path.is_absolute():
                return path
        except OSError:
            pass
    elif sys.platform.startswith("linux"):
        config = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))
        if not config.is_absolute():
            config = home / ".config"
        try:
            for line in (config / "user-dirs.dirs").read_text(encoding="utf-8").splitlines():
                match = re.fullmatch(r'\s*XDG_DESKTOP_DIR="((?:\\.|[^"\\])*)"\s*(?:#.*)?', line)
                if match:
                    value = match[1].replace("${HOME}", str(home)).replace("$HOME", str(home))
                    value = re.sub(r'\\([\\"$`])', r'\1', value)
                    path = Path(value)
                    if path.is_absolute():
                        return path
        except (OSError, UnicodeError):
            pass
    return home / "Desktop"


def result_paths(out: Path | None = None, root: Path | None = None) -> list[Path]:
    name = f"poma-estimate-result-{datetime.now():%Y%m%d-%H%M%S}.json"
    if out is not None:
        try:
            out = out.expanduser().absolute()
        except RuntimeError as exc:
            raise OSError("the output home directory could not be resolved") from exc
        paths = [out / name if out.is_dir() else out]
    else:
        paths = list(dict.fromkeys(directory.absolute() / name
                                  for directory in (desktop_directory(), Path.home(), Path.cwd())))
    # Prefer locations outside the scan; scanning HOME from HOME must still run.
    return sorted(paths, key=lambda path: not outside_scan(path, root))


def outside_scan(path: Path, root: Path | None) -> bool:
    # Resolve aliases as well: a symlink must not bypass the folder boundary.
    return root is None or not root.is_dir() or not path.resolve().is_relative_to(root.resolve())


def display_location(path: Path) -> str:
    """Locate the saved file; this message belongs outside the copy block."""
    parent = path.parent.resolve()
    if parent == Path.home().resolve():
        return f"in your home folder: {path.name}"
    if parent == desktop_directory().resolve():
        return f"on your Desktop: {path.name}"
    if parent == Path.cwd().resolve():
        return f"in the current folder: {path.name}"
    if path.resolve().is_relative_to(Path.home().resolve()):
        return str(Path("~") / path.resolve().relative_to(Path.home().resolve()))
    # A destination outside Desktop, home and the current folder needs its full path:
    # otherwise the user could not find the file they explicitly asked us to save.
    return str(path)


def available_path(path: Path):
    """Yield the requested name, then numbered alternatives; creation is still exclusive."""
    yield path
    try:
        name_max = os.pathconf(path.parent, "PC_NAME_MAX")
    except (AttributeError, OSError, ValueError):
        name_max = 255
    if name_max < 0:
        name_max = 255
    # Count encoded bytes, retaining whole characters. The 255-byte fallback
    # also fits Windows' 255 UTF-16 code-unit component limit.
    def shorten(text, budget):
        while len(os.fsencode(text)) > budget:
            text = text[:-1]
        return text

    for n in range(1, 100_000):
        number = f"-{n}"
        budget = name_max - len(os.fsencode(number))
        if budget < 0:
            return
        suffix = shorten(path.suffix, budget)
        stem = shorten(path.stem, budget - len(os.fsencode(suffix)))
        yield path.with_name(f"{stem}{number}{suffix}")


def validate_output(path: Path) -> None:
    """Check the destination using an unmistakably temporary sibling file."""
    if not path.parent.is_dir():
        raise OSError("the result file needs an existing folder")
    # stat also rejects invalid/overlong names without creating the final file.
    try:
        path.stat()
    except FileNotFoundError:
        pass
    if (path.exists() or path.is_symlink()) and not path.is_file():
        raise OSError("the result file needs a regular file name")
    probe = path.parent / f".poma-estimate-output-check-{uuid4().hex}.tmp"
    collision = False
    try:
        with probe.open("x", encoding="utf-8"):
            pass
    except FileExistsError:
        collision = True  # Never delete a file another process created.
        raise
    finally:
        if not collision:
            interrupted = sys.exc_info()[0] is not None
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                from poma_estimate.terminal import visible
                print(f"warning: could not remove the temporary output check file: {visible(probe)}; "
                      "remove it manually. It is not a result file.", file=sys.stderr, flush=True)
                if not interrupted:
                    raise


def write_result(paths: list[Path], report, est, root: Path | None = None) -> Path:
    from poma_estimate import __version__
    from poma_estimate.output import products_lines, scan_code

    data = json.dumps({
        "poma_estimate_result": True,
        "format_version": 1,
        "tool_version": __version__,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result_lines": products_lines(report, est),
        "complete": est.complete,
        "stopped": est.stopped,
        "scan_code": scan_code(report, est),
    }, indent=2, ensure_ascii=True) + "\n"
    last_error = None
    for path in paths:
        for candidate in available_path(path):
            try:
                stream = candidate.open("x", encoding="utf-8")
            except FileExistsError:
                continue
            except OSError as exc:
                last_error = exc
                break
            try:
                with stream:
                    stream.write(data)
                return candidate
            except OSError as exc:
                candidate.unlink(missing_ok=True)
                last_error = exc
                break
    raise OSError("could not write a result file in any requested location") from last_error
