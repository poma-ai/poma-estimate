"""Shareable output, Desktop discovery and exclusive writes, all in scratch folders."""
import json
import getpass
import os
import platform
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from poma_estimate import cli, result_file as R, scancode
from poma_estimate.progressive import scan_progressive


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    home = tmp_path / "person-marker"
    desktop = home / "Desktop"
    desktop.mkdir(parents=True)
    cwd = tmp_path / "working"
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("USER", "person-marker")
    monkeypatch.setenv("USERNAME", "person-marker")
    monkeypatch.setenv("HOSTNAME", "host-marker")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(R, "desktop_directory", lambda: desktop)
    return home, desktop, cwd


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_desktop_default(platform, tmp_path, monkeypatch):
    monkeypatch.setattr(R.sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "missing"))
    if platform == "win32":
        def missing(*args):
            raise FileNotFoundError
        monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(HKEY_CURRENT_USER=0, OpenKey=missing))
    assert R.desktop_directory() == tmp_path / "Desktop"


@pytest.mark.parametrize("redirect", ["OneDrive/Desktop", "redirected/My Desktop"])
def test_windows_redirected_desktop(redirect, tmp_path, monkeypatch):
    monkeypatch.setattr(R.sys, "platform", "win32")
    target = tmp_path / redirect
    registry = SimpleNamespace(HKEY_CURRENT_USER=0, OpenKey=lambda *a: nullcontext(1),
                               QueryValueEx=lambda *a: ("%USERPROFILE%/" + redirect, 2),
                               ExpandEnvironmentStrings=lambda s: s.replace("%USERPROFILE%", str(tmp_path)))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert R.desktop_directory() == target


@pytest.mark.parametrize("value", ['$HOME/Bureau', '${HOME}/Desk top', 'absolute'])
def test_linux_xdg(value, tmp_path, monkeypatch):
    monkeypatch.setattr(R.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if value == "absolute":
        value = str(tmp_path / "absolute-desktop")
    config = tmp_path / "custom-config"
    config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    (config / "user-dirs.dirs").write_text(f'XDG_DESKTOP_DIR="{value}"\n')
    assert R.desktop_directory() == Path(value.replace("${HOME}", str(tmp_path)).replace("$HOME", str(tmp_path)))


def test_linux_default_config_and_invalid_relative_value(tmp_path, monkeypatch):
    monkeypatch.setattr(R.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    config = tmp_path / ".config"
    config.mkdir()
    dirs = config / "user-dirs.dirs"
    dirs.write_text('XDG_DESKTOP_DIR="$HOME/Bureau"\n')
    assert R.desktop_directory() == tmp_path / "Bureau"
    dirs.write_text('XDG_DESKTOP_DIR="relative"\n')
    assert R.desktop_directory() == tmp_path / "Desktop"


def test_default_file_banner_privacy_and_decode(scratch, tmp_path, monkeypatch, capsys):
    home, desktop, cwd = scratch
    root = tmp_path / "private-folder-marker"
    root.mkdir()
    (root / "private-file-marker.txt").write_text("private-content-marker " * 200)
    real_scan = cli.scan_progressive
    def scan(*args, **kwargs):
        banner = capsys.readouterr().err
        assert "works on this computer" in banner
        assert "opens no network connection itself" in banner
        assert "switch off the internet" in banner
        assert ("The tool will try to save a result file, normally on your Desktop; "
                "the exact place is printed at the end.") in banner
        assert "Send the result file, or copy the text between the two lines, to POMA." in banner
        assert len(banner.splitlines()) <= 5
        assert home.name not in banner and root.name not in banner
        return real_scan(*args, **kwargs)
    monkeypatch.setattr(cli, "scan_progressive", scan)
    assert cli.main([str(root)]) == 0
    out = capsys.readouterr()
    files = list(desktop.glob("poma-estimate-result-????????-??????.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text())
    assert set(data) == {"poma_estimate_result", "format_version", "tool_version", "created_at", "result_lines", "scan_code", "complete", "stopped"}
    assert data["format_version"] == 1 and data["tool_version"] == "0.4.0"
    assert data["result_lines"] == out.out.splitlines()[1:3]
    assert "Plain text and data" in out.out
    assert out.out.splitlines()[-2] == f"Result file: on your Desktop: {files[0].name}"
    assert out.out.endswith("nothing has been sent automatically.\n")
    decoded = scancode.decode(data["scan_code"])
    blob = files[0].read_text() + json.dumps(decoded)
    for marker in (str(root), root.name, "private-file-marker", "private-content-marker", home.name, "host-marker", getpass.getuser(), platform.node()):
        assert marker not in blob
    assert decoded["measured_distributions"]["text"]["files"] == 1


def test_never_overwrite_and_existing_out_directory(scratch, tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("hello world")
    out = tmp_path / "chosen.json"
    out.write_text("keep this")
    report, est = scan_progressive(source)
    R.write_result(R.result_paths(out, source), report, est)
    assert out.read_text() == "keep this"
    assert out.with_name("chosen-1.json").exists()
    R.write_result(R.result_paths(scratch[2], source), report, est)
    assert len(list(scratch[2].glob("poma-estimate-result-*.json"))) == 1


def test_exclusive_create_retries_race(scratch, monkeypatch):
    paths = R.result_paths()
    report, est = scan_progressive(scratch[2])
    original = Path.open
    raced = False
    def open_file(path, mode="r", *args, **kwargs):
        nonlocal raced
        if mode == "x" and not raced:
            raced = True
            with original(path, "w") as f:
                f.write("another run")
        return original(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, "open", open_file)
    written = R.write_result(paths, report, est)
    assert paths[0].read_text() == "another run" and written != paths[0]
    assert json.loads(written.read_text())["scan_code"].startswith("PE1.")


@pytest.mark.parametrize("stem", ["x" * 250, "界" * 83 + "x"], ids=["ascii", "multibyte"])
def test_existing_maximum_length_output_name(scratch, stem):
    cwd = scratch[2]
    (cwd / "a.txt").write_text("hello")
    name = stem + ".json"
    existing = cwd / name
    existing.write_text("KEEP")
    report, est = scan_progressive(cwd / "a.txt")
    for number in (1, 2):
        R.write_result([existing], report, est)
        saved, = cwd.glob(f"*-{number}.json")
        assert len(os.fsencode(saved.name)) <= 255
        assert stem.startswith(saved.stem.rsplit("-", 1)[0])
        assert json.loads(saved.read_text())["poma_estimate_result"] is True
        assert existing.read_text() == "KEEP"


@pytest.mark.parametrize("name", ["x" * 250 + ".json", "界" * 83 + "x.json", "x." + "y" * 253])
def test_numbered_output_names_fit_through_all_digit_counts(tmp_path, name):
    original = tmp_path / name
    alternatives = R.available_path(original)
    assert next(alternatives) == original
    checked = []
    for number, path in enumerate(alternatives, 1):
        if number in (1, 9, 10, 99, 100, 999, 1000, 9999, 10000, 99999):
            assert len(os.fsencode(path.name)) <= 255
            assert f"-{number}" in path.name
            path.write_text("KEEP", encoding="utf-8")
            checked.append(path)
    assert len(checked) == 10 and len(set(checked)) == 10


def test_numbered_output_names_use_destination_limit(tmp_path, monkeypatch):
    def pathconf(parent, key):
        assert parent == tmp_path and key == "PC_NAME_MAX"
        return 32
    monkeypatch.setattr(R.os, "pathconf", pathconf, raising=False)
    alternatives = R.available_path(tmp_path / ("界" * 9 + ".json"))
    next(alternatives)
    assert next(alternatives).name == "界" * 8 + "-1.json"


@pytest.mark.parametrize("missing,denied", [(True, 0), (False, 1), (False, 2), (False, 3)])
def test_fallbacks(scratch, monkeypatch, missing, denied):
    home, desktop, cwd = scratch
    if missing:
        desktop.rmdir()
    original = Path.open
    def open_file(path, mode="r", *args, **kwargs):
        if mode == "x" and path.parent in (desktop, home, cwd)[:denied]:
            raise PermissionError("not writable")
        return original(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, "open", open_file)
    report, est = scan_progressive(cwd)
    if denied == 3:
        with pytest.raises(OSError, match="could not write"):
            R.write_result(R.result_paths(), report, est)
    else:
        written = R.write_result(R.result_paths(), report, est)
        assert written.parent == (cwd if denied == 2 else home)


def test_banner_line_limit(scratch, tmp_path, monkeypatch, capsys):
    source = tmp_path / 'source.txt'
    source.write_text('hello world')
    report, est = scan_progressive(source)
    def scan(*args, **kwargs):
        banner = capsys.readouterr().err
        assert len(banner.splitlines()) <= 5
        assert str(scratch[0]) not in banner
        assert 'works on this computer' in banner
        assert 'opens no network connection itself' in banner
        assert 'switch off the internet' in banner
        assert 'POMA' in banner
        return report, est
    monkeypatch.setattr(cli, 'scan_progressive', scan)
    assert cli.main([str(source)]) == 0
