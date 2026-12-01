"""Content access boundaries, online-only exclusions and incomplete walks."""
import builtins
import io
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from poma_estimate import cli, progressive as P, result_file as R, scan, scancode
from poma_estimate.output import products_lines


def test_walk_of_60000_small_files_opens_none(tmp_path, monkeypatch):
    extensions = ('txt', 'json', 'md', 'pdf', 'docx', 'dll', 'exe', 'bin', 'tmp', 'csv')
    for d in range(50):
        folder = tmp_path / str(d)
        folder.mkdir()
        for n in range(1200):
            (folder / f'{n}.{extensions[n % 10]}').write_bytes(b'x' * (200 + (d * 1200 + n) % 2801))
    opened = []
    for module in (builtins, io, os):
        original = module.open
        def counted(*args, _original=original, **kwargs):
            opened.append(args[0])
            return _original(*args, **kwargs)
        monkeypatch.setattr(module, 'open', counted)
    assert len(P.walk(tmp_path, True, False, scan.ScanReport())) == 36000
    assert len(list(scan.iter_files(tmp_path))) == 60000
    assert opened == []


@pytest.mark.parametrize('name', ['ordinary.json', 'poma-estimate-result-x.txt',
                                  'poma-estimate-result.json', 'POMA-ESTIMATE-RESULT-x.json',
                                  'poma-estimate-result-x.json'])
@pytest.mark.parametrize('size', [65536, 65537])
def test_only_small_matching_names_are_opened(tmp_path, monkeypatch, name, size):
    path = tmp_path / name
    marker = b'{"poma_estimate_result":true}'
    path.write_bytes(marker + b' ' * (size - len(marker)))
    original = io.open
    opened = []
    def counted(*args, **kwargs):
        opened.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(io, 'open', counted)
    expected = name == 'poma-estimate-result-x.json' and size <= 65536
    assert R.is_result_file(path) is expected
    assert len(opened) == int(expected)


@pytest.mark.parametrize('attribute', [0x400000, 0x400000 | 0x400, 0x400000 | 0x1000, 0x400000 | 0x40000])
@pytest.mark.parametrize('directory', [False, True])
def test_windows_recall_attributes_depend_on_entry_type(attribute, directory):
    metadata = SimpleNamespace(st_file_attributes=attribute,
                               st_mode=stat.S_IFDIR if directory else stat.S_IFREG)
    assert scan.is_cloud_placeholder(metadata) == (not directory or bool(attribute & (0x1000 | 0x40000)))


@pytest.mark.parametrize('nested', [False, True])
def test_partly_virtual_directory_walks_local_children(tmp_path, monkeypatch, nested):
    folder = tmp_path / 'synced'
    folder.mkdir()
    local, cloud = folder / 'local.txt', folder / 'cloud.txt'
    local.write_text('hello world ' * 3000)
    cloud.write_bytes(b'x' * 1000000)
    original_stat, original_scandir, original_open = Path.stat, os.scandir, io.open
    def metadata(path, *a, **kw):
        actual = original_stat(path, *a, **kw)
        return SimpleNamespace(st_mode=actual.st_mode, st_size=actual.st_size,
                               st_file_attributes=0x400000 if path in (folder, cloud) else 0)
    class Entries:
        def __init__(self, path):
            self.entries = original_scandir(path)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.entries.close()
        def __iter__(self):
            for e in self.entries:
                yield SimpleNamespace(name=e.name, path=e.path, is_symlink=e.is_symlink,
                                      is_dir=e.is_dir, is_file=e.is_file,
                                      stat=lambda _p=Path(e.path), **kw: metadata(_p, **kw))
    def opened(path, *a, **kw):
        assert Path(path) != cloud
        return original_open(path, *a, **kw)
    monkeypatch.setattr(Path, 'stat', metadata)
    monkeypatch.setattr(os, 'scandir', Entries)
    monkeypatch.setattr(io, 'open', opened)
    root = tmp_path if nested else folder
    report, est = P.scan_progressive(root, workers=1)
    assert est.total == est.measured == 1 and est.total_bytes == 36000
    assert report.icloud_skipped == [cloud]
    assert not report.cloud_dirs_skipped and not report.walk_incomplete
    assert [r.path for r in scan.scan_path(root).results] == [local]


@pytest.mark.parametrize('platform_attribute', ['st_flags', 'st_file_attributes'])
def test_online_only_files_excluded_from_lines_and_saved_in_payload(tmp_path, monkeypatch, platform_attribute, saved_results):
    local = tmp_path / 'local.txt'
    local.write_text('hello a b ' * 3600)
    baseline_report, baseline_est = P.scan_progressive(tmp_path)
    expected = [
        'Estimated PrimeCut pages billed at current rates (not guaranteed): 6',
        'Estimated index4.ai distribution/difficulty index (submit this for custom pricing): '
        '1 file, 36.0 KB; Text 100%/.18',
    ]
    assert products_lines(baseline_report, baseline_est) == expected
    cloud = [tmp_path / 'cloud.pdf', tmp_path / 'cloud.txt']
    for path, size in zip(cloud, (5000000, 1000000)):
        path.write_bytes(b'x' * size)
    real_walk = P.walk
    def walk(root, recursive, include, report, deadline, out):
        real_walk(local, recursive, include, report, deadline, out)
        for path in cloud:
            st = SimpleNamespace(st_mode=stat.S_IFREG, st_size=path.stat().st_size,
                                 **{platform_attribute: 0x40000000 if platform_attribute == 'st_flags' else 0x400000})
            assert scan.is_cloud_placeholder(st)
            scan.record_cloud(report, path, st)
        return out
    monkeypatch.setattr(P, 'walk', walk)
    report, est = P.scan_progressive(tmp_path)
    assert products_lines(report, est) == expected
    destination = R.write_result([tmp_path / 'saved.json'], report, est)
    payload = scancode.decode(json.loads(destination.read_text())['scan_code'])
    assert payload['icloud_skipped'] == 2 and payload['cloud_skipped_bytes'] == 6000000
    assert payload['files_counted'] == 1 and payload['bytes_counted'] == 36000
    monkeypatch.setattr(cli, 'scan_progressive', lambda *a, **kw: (report, est))
    terminal = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', terminal)
    monkeypatch.setattr(sys, 'stderr', terminal)
    assert cli.main([str(tmp_path)]) == 0
    after = terminal.getvalue().split('----- to here -----\n')[1]
    assert '2 files (6.0 MB) are stored online only and were not counted. Make them available offline and run again to include them.\n' in after


@pytest.mark.parametrize('engine', ['progressive', 'serial', 'threads'])
def test_file_becomes_online_only_before_measurement(tmp_path, monkeypatch, engine):
    local, cloud = tmp_path / 'local.txt', tmp_path / 'cloud.txt'
    local.write_text('hello')
    cloud.write_text('hello')
    expected = products_lines(*P.scan_progressive(local))
    original = scan.estimate_one
    def estimate(path, *a, **kw):
        if path == cloud:
            return scan.FileResult(path, 'txt', 5, scan.CreditBand(0, 0, 0),
                                   {'kind': 'text', 'cloud_placeholder': True}, 'stored online only')
        return original(path, *a, **kw)
    monkeypatch.setattr(P, 'estimate_one', estimate)
    monkeypatch.setattr(scan, 'estimate_one', estimate)
    if engine == 'progressive':
        report, est = P.scan_progressive(tmp_path, workers=1)
        assert products_lines(report, est) == expected
    else:
        report = scan.scan_path(tmp_path, workers=1 if engine == 'serial' else 2)
    assert [r.path for r in report.results] == [local]
    assert report.icloud_skipped == [cloud]
    assert report.cloud_sizes[cloud] == ('txt', 5)


@pytest.mark.parametrize('has_entries', [False, True])
def test_time_limit_during_walk_is_explained_after_copy_block(tmp_path, monkeypatch, has_entries, saved_results):
    source = tmp_path / 'local.txt'
    source.write_text('hello')
    def walk(root, recursive, include, report, deadline, out):
        report.walk_incomplete = True
        if has_entries:
            out.append(P.Entry(source, 'txt', 5))
        return out
    monkeypatch.setattr(P, 'walk', walk)
    monkeypatch.setattr(P.time, 'monotonic', lambda: 1.0)
    report, est = P.scan_progressive(tmp_path, budget=0)
    assert est.stopped == 'time budget reached'
    monkeypatch.setattr(cli, 'scan_progressive', lambda *a, **kw: (report, est))
    terminal = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', terminal)
    monkeypatch.setattr(sys, 'stderr', terminal)
    assert cli.main([str(tmp_path)]) == 0
    after = terminal.getvalue().split('----- to here -----\n')[1]
    assert 'The time limit ended the folder walk; only discovered files are included.\n' in after
