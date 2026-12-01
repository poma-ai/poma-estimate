"""Local cloud content and output locations; Windows metadata is simulated."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from poma_estimate import cli, progressive as P, result_file as R, scan


@pytest.mark.parametrize("tag", [0x9000001A + (n << 12) for n in range(16)])
@pytest.mark.parametrize("attributes", [0x20 | 0x400, 0x20 | 0x400 | 0x80000,
                                        0x20 | 0x400 | 0x100000])
def test_cloud_tag_and_pin_intent_do_not_mean_online_only(tag, attributes):
    assert not scan.is_cloud_placeholder(SimpleNamespace(
        st_file_attributes=attributes, st_reparse_tag=tag))


@pytest.mark.parametrize("attributes,tag", [
    (0x20 | 0x400, 0x9000601A),  # hydrated, still a cloud placeholder
    (0x20 | 0x400 | 0x80000, 0x9000601A),  # pinned
    (0x20 | 0x400 | 0x100000, 0x9000601A),  # unpinned but still local
    (0x80, 0),  # ordinary NTFS file
], ids=["hydrated", "pinned", "unpinned-local", "ordinary"])
@pytest.mark.parametrize("directory", [False, True], ids=["file", "directory"])
@pytest.mark.parametrize("nested", [False, True], ids=["root", "entry"])
def test_local_windows_content_is_read(tmp_path, monkeypatch, attributes, tag, directory, nested):
    target = tmp_path / ("synced" if directory else "local.txt")
    if directory:
        target.mkdir()
    source = target / "local.txt" if directory else target
    source.write_text("hello world " * 3000)
    real_stat, real_lstat = Path.stat, os.lstat
    real_scandir, real_open = os.scandir, Path.open

    def metadata(path, original, *args, **kwargs):
        actual = original(path, *args, **kwargs)
        if Path(path) not in (target, source):
            return actual
        return SimpleNamespace(st_mode=actual.st_mode, st_size=actual.st_size,
                               st_file_attributes=attributes, st_reparse_tag=tag)

    monkeypatch.setattr(Path, "stat", lambda p, *a, **kw: metadata(p, real_stat, *a, **kw))
    monkeypatch.setattr(os, "lstat", lambda p, *a, **kw: metadata(p, real_lstat, *a, **kw))
    listed, opened = [], []

    class Entries:
        def __init__(self, path):
            self.entries = real_scandir(path)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.entries.close()

        def __iter__(self):
            for entry in self.entries:
                yield SimpleNamespace(name=entry.name, path=entry.path,
                                      is_symlink=entry.is_symlink, is_dir=entry.is_dir,
                                      is_file=entry.is_file,
                                      stat=lambda **kw: Path(entry.path).stat(**kw))

    def scandir(path):
        listed.append(Path(path))
        return Entries(path)

    def open_file(path, *args, **kwargs):
        opened.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(Path, "open", open_file)
    root = tmp_path if nested else target
    for run in (lambda: P.scan_progressive(root, workers=1), lambda: (scan.scan_path(root), None)):
        listed.clear()
        opened.clear()
        report, est = run()
        assert source in opened
        assert not report.icloud_skipped and not report.cloud_dirs_skipped
        assert not report.walk_incomplete
        assert len(report.results) == 1 and not report.results[0].error
        assert report.results[0].detail["body_tokens"] > 1000
        if directory:
            assert target in listed
        if est is not None:
            assert est.total == est.measured == 1 and est.complete


@pytest.mark.parametrize("unreadable", [0, 1])
def test_cloud_directory_warning_is_not_an_unreadable_directory(tmp_path, monkeypatch, capsys, unreadable, saved_results):
    report, est = P.scan_progressive(tmp_path)
    report.cloud_dirs_skipped = 1
    report.walk_incomplete = True
    report.unreadable_dirs = unreadable
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    assert cli.main([str(tmp_path)]) == 0
    output = capsys.readouterr().err
    assert "1 online-only folder(s) were not listed; their contents are not counted." in output
    assert "0 folder(s) could not be read" not in output
    assert ("1 folder(s) could not be read" in output) == bool(unreadable)


def test_desktop_configured_as_home_is_named_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(R, "desktop_directory", lambda: tmp_path)
    assert R.display_location(tmp_path / "result.json") == "in your home folder: result.json"
