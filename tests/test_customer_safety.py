"""Regressions for cloud storage and restricted/customer-controlled terminals."""
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from poma_estimate import cli, progressive as P, scan


@pytest.mark.parametrize('single_file', [False, True])
def test_result_files_skipped_unless_explicitly_selected(tmp_path, single_file):
    result = tmp_path / 'poma-estimate-result-20261128-120000-1.json'
    result.write_text('{"poma_estimate_result": true}')
    normal = tmp_path / 'report.json'
    normal.write_text('{"hello": "world"}')
    root = result if single_file else tmp_path
    expected = [result] if single_file else [normal]
    report = scan.ScanReport()
    assert [entry.path for entry in P.walk(root, True, False, report)] == expected
    assert list(scan.iter_files(root)) == expected


@pytest.mark.parametrize('attribute', [0x400000, 0x40000, 0x1000])
def test_windows_placeholder_helper(tmp_path, monkeypatch, attribute):
    monkeypatch.setattr(os, 'lstat', lambda *a, **kw: SimpleNamespace(st_file_attributes=attribute))
    assert scan._is_icloud_placeholder(tmp_path / 'OneDrive.txt')


@pytest.mark.skipif(os.name == 'nt', reason='Windows forbids controls in file names')
def test_exact_terminal_control_filenames(tmp_path, capsys, monkeypatch, saved_results):
    for name in ('a\x1b]0;PWNED-TITLE\x07b.txt', 'c\x1b[31mRED\x1b[0m.txt'):
        (tmp_path / name).write_text('hello')
    report, est = P.scan_progressive(tmp_path)
    for result in report.results:
        result.error = 'cannot read'
    monkeypatch.setattr(cli, 'scan_progressive', lambda *a, **kw: (report, est))
    assert cli.main([str(tmp_path)]) == 0
    output = capsys.readouterr()
    assert '\x1b' not in output.err and '\x07' not in output.err
    assert r'a\x1b]0;PWNED-TITLE\x07b.txt' in output.err
    assert r'c\x1b[31mRED\x1b[0m.txt' in output.err
from poma_estimate.output import render_table


CLOUD_STATS = [
    {"st_flags": 0x40000000},
    *({"st_file_attributes": attr} for attr in (0x1000, 0x40000, 0x400000)),
    *({"st_file_attributes": 0x400000, "st_reparse_tag": 0x9000001A + (n << 12)} for n in range(16)),
    {"st_file_attributes": 0x40000, "st_reparse_tag": 0x80000015},  # another provider
    {"st_file_attributes": 0x401000, "st_reparse_tag": 0x9000001A},
]


@pytest.mark.parametrize("attributes", CLOUD_STATS)
@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
@pytest.mark.parametrize("nested", [False, True], ids=["root", "entry"])
def test_cloud_walk_never_opens_or_lists(tmp_path, monkeypatch, attributes, directory, nested):
    target = tmp_path / "cloud.txt"
    target.mkdir() if directory else target.write_text("hello")
    original = Path.stat
    actual = original(target)
    cloud = SimpleNamespace(st_size=actual.st_size, st_mode=actual.st_mode, **attributes)

    def stat(path, *args, **kwargs):
        return cloud if path == target else original(path, *args, **kwargs)

    entry = SimpleNamespace(name=target.name, path=str(target), is_symlink=lambda: False,
                            is_dir=lambda **kw: directory, is_file=lambda **kw: not directory,
                            stat=lambda **kw: cloud)
    listed = []
    partial = directory and attributes.get("st_file_attributes", 0) == 0x400000

    class Entries:
        def __init__(self, entries):
            self.entries = entries

        def __iter__(self):
            return iter(self.entries)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def scandir(path):
        listed.append(Path(path))
        assert Path(path) != target or partial, "listing hydrated the cloud folder"
        return Entries([] if Path(path) == target else [entry])

    def opened(*args, **kwargs):
        pytest.fail("opened a cloud file")

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(Path, "open", opened)
    monkeypatch.setattr(scan, "detect_real_ext", opened)
    report, est = P.scan_progressive(tmp_path if nested else target)
    assert listed == ([tmp_path] if nested else []) + ([target] if partial else [])
    if partial:
        assert not report.walk_incomplete and not report.cloud_dirs_skipped
        assert est.total == 0 and est.complete
    elif directory:
        assert report.walk_incomplete
        assert report.cloud_dirs_skipped == 1 and not est.complete
        assert est.total == 0
    else:
        assert report.icloud_skipped == [target]
        assert est.total == est.measured == est.total_bytes == 0
        assert not est.counts
    # The older walker must respect the same cached directory-entry metadata.
    listed.clear()
    legacy = scan.scan_path(tmp_path if nested else target)
    assert listed == ([tmp_path] if nested else []) + ([target] if partial else [])
    assert legacy.walk_incomplete == (directory and not partial)
    assert legacy.icloud_skipped == ([] if directory else [target])
    assert legacy.cloud_sizes == ({} if directory else {target: ("txt", actual.st_size)})


@pytest.mark.parametrize("attributes", CLOUD_STATS)
@pytest.mark.parametrize("extension", ["txt", "zip", "pdf"])
def test_direct_reader_checks_before_magic_or_archive(tmp_path, monkeypatch, attributes, extension):
    path = tmp_path / ("cloud." + extension)
    monkeypatch.setattr(Path, "stat", lambda *a, **kw: SimpleNamespace(st_size=8192, **attributes))

    def opened(*args):
        pytest.fail("sniffed or opened cloud content")

    monkeypatch.setattr(scan, "detect_real_ext", opened)
    result = scan.estimate_one(path)
    assert result.size_bytes == 8192
    assert result.detail["cloud_placeholder"]
    assert result.error == "stored online only; not counted"


def test_cp1252_saved_location_and_handoff(tmp_path, monkeypatch, saved_results):
    source = tmp_path / "input.txt"
    source.write_text("hello world")
    report, est = P.scan_progressive(source)
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    directory = tmp_path / "Büro 資料"
    directory.mkdir()
    target = directory / "資料.json"
    from poma_estimate import result_file
    monkeypatch.setattr(result_file, "result_paths", lambda **kw: [target])
    buffers = [io.BytesIO(), io.BytesIO()]
    streams = [io.TextIOWrapper(b, encoding="cp1252", errors="strict", write_through=True) for b in buffers]
    monkeypatch.setattr(sys, "stdout", streams[0])
    monkeypatch.setattr(sys, "stderr", streams[1])
    assert cli.main([str(source)]) == 0
    assert json.loads(target.read_text())["result_lines"]
    text = "\n".join(b.getvalue().decode("cp1252") for b in buffers)
    assert "Result file:" in text and r"\u8cc7\u6599.json" in text
    assert "Send the result file, or copy the text between the two lines, to POMA; nothing has been sent automatically." in text
    assert "copy the text above" not in text


def test_verbose_controls_are_visible_in_names_title_and_diagnostics(tmp_path):
    source = tmp_path / "input.txt"
    source.write_text("hello")
    report, est = P.scan_progressive(source)
    bad = "secret\n\r\x1b[31m\t\x00\x7f\x85\u2028\u202e"
    root = Path(bad)
    report.results[0].path = root / (bad + ".txt")
    report.results[0].error = bad
    report.results[0].detail["kind"] = bad
    est.stopped = bad
    stream = io.StringIO()
    render_table(report, est, root, Console(file=stream, width=1000, color_system=None))
    text = stream.getvalue()
    assert bad not in text
    for raw in ("\r", "\x1b", "\t", "\x00", "\x7f", "\x85", "\u2028", "\u202e"):
        assert raw not in text
    assert r"secret\n\r\x1b[31m\t\x00\x7f\x85\u2028\u202e" in text


def test_controls_in_result_location(tmp_path, monkeypatch, capsys, saved_results):
    from poma_estimate import result_file
    source = tmp_path / "input.txt"
    source.write_text("hello")
    report, est = P.scan_progressive(source)
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    monkeypatch.setattr(result_file, "display_location", lambda p: "chosen\n\r\x1b[31m.json")
    assert cli.main([str(source)]) == 0
    text = capsys.readouterr().out
    assert "Result file: chosen\\n\\r\\x1b[31m.json" in text


def test_cloud_end_summary(tmp_path, monkeypatch, capsys, saved_results):
    source = tmp_path / "input.txt"
    source.write_text("hello")
    report, est = P.scan_progressive(source)
    other = tmp_path / "other.txt"
    report.icloud_skipped = [source, other]
    report.cloud_sizes = {source: ("txt", 5), other: ("txt", 5)}
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    assert cli.main([str(source)]) == 0
    text = capsys.readouterr().err
    assert ("2 files (10 B) are stored online only and were not counted. "
            "Make them available offline and run again to include them.") in text


@pytest.mark.parametrize("attributes", [
    {}, {"st_blocks": 0}, {"st_file_attributes": 0x200},  # sparse is not offline
    {"st_file_attributes": 0x80000},  # pinned, without any cloud/recall marker
    {"st_reparse_tag": 0xA0000003}, {"st_reparse_tag": 0x9000001B},
])
def test_local_or_unrelated_metadata_does_not_skip(attributes):
    assert not scan.is_cloud_placeholder(SimpleNamespace(**attributes))


def test_cloud_size_excluded_from_local_totals(tmp_path, monkeypatch):
    local = tmp_path / "local.txt"
    local.write_text("hello")
    cloud = tmp_path / "cloud.txt"
    real_walk = P.walk

    def walk(root, recursive, include_icloud, report, *args):
        entries = real_walk(root, recursive, include_icloud, report, *args)
        report.icloud_skipped.append(cloud)
        report.cloud_sizes[cloud] = ("txt", 8192)
        return entries

    monkeypatch.setattr(P, "walk", walk)
    report, est = P.scan_progressive(tmp_path)
    assert est.total == est.measured == 1 and est.exact
    assert est.total_bytes == 5
    assert not est.counts["text"].get("unmeasured_files")
    assert not est.counts["text"].get("unmeasured_bytes")
    assert est.counts["text"]["tokens"] == 1


@pytest.mark.parametrize("newline", [None, "\n", "\r\n"], ids=["native", "lf", "crlf"])
def test_argument_error_omits_controls_and_unencodable_input(monkeypatch, saved_results, newline):
    data = io.BytesIO()
    stream = io.TextIOWrapper(data, encoding="cp1252", errors="strict", newline=newline, write_through=True)
    monkeypatch.setattr(sys, "stderr", stream)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--bad\n\x1b資料"])
    assert exc.value.code == 2
    text = data.getvalue().decode("cp1252")
    # Compare exact output, including native line endings, without hiding controls.
    eol = os.linesep if newline is None else newline
    assert text == (
        f"usage: poma-estimate [--help] [--version] [path]{eol}"
        f"poma-estimate: error: unrecognized arguments{eol}"
    )
