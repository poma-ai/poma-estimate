"""CLI behavior with scratch homes, Desktops and working folders."""
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from poma_estimate import cli, progressive as P, result_file as R, scancode
from poma_estimate.output import render_table
from rich.console import Console


DESKTOP_DIRECTORY = R.desktop_directory


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    home = tmp_path / 'jane-distinctive'
    desktop = home / 'Desktop'
    desktop.mkdir(parents=True)
    cwd = tmp_path / 'working'
    cwd.mkdir()
    for key in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(key, str(home))
    for key in ('USER', 'USERNAME'):
        monkeypatch.setenv(key, home.name)
    monkeypatch.setenv('HOSTNAME', 'host-distinctive')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / '.config'))
    monkeypatch.setattr(R, 'desktop_directory', lambda: desktop)
    monkeypatch.chdir(cwd)
    root = home / 'Clients' / 'Acme-merger-distinctive'
    root.mkdir(parents=True)
    (root / 'secret-distinctive.txt').write_text('hello world ' * 3000)
    return home, desktop, cwd, root


def test_default_cli_privacy(scratch, run_cli):
    home, desktop, _, root = scratch
    run = run_cli(str(root), desktop=desktop)
    assert run.returncode == 0, run.stderr
    result = next(desktop.glob('*.json')).read_text()
    blob = run.stdout + run.stderr + result + json.dumps(scancode.decode(json.loads(result)['scan_code']))
    for marker in (home.name, root.name, 'secret-distinctive', 'host-distinctive', str(root)):
        assert marker not in blob
    assert run.stdout.splitlines()[1:3] == [
        'Estimated PrimeCut pages billed at current rates (not guaranteed): 4',
        'Estimated index4.ai distribution/difficulty index (submit this for custom pricing): 1 file, 36.0 KB; Text 100%/.18',
    ]


@pytest.mark.parametrize('target', ['folder', 'file', 'bold'])
@pytest.mark.parametrize('padding', [0, 17, 38])
def test_markup_cli(scratch, capsys, monkeypatch, target, padding):
    root = scratch[3]
    if padding:
        root = root / ('x' * padding)
        root.mkdir()
    # A slash is a path separator: run the exact report[/v2].txt input as a nested path.
    odd = root / 'report[' / 'v2].txt'
    odd.parent.mkdir()
    odd.write_text('hello')
    bold = root / '[bold]x'
    bold.mkdir()
    (bold / '[bold]x.txt').write_text('hello')
    path = {'folder': root, 'file': odd, 'bold': bold}[target]
    report, est = P.scan_progressive(path)
    for result in report.results:
        result.error = 'cannot read'
    monkeypatch.setattr(cli, 'scan_progressive', lambda *a, **kw: (report, est))
    assert cli.main([str(path)]) == 0
    out = capsys.readouterr()
    paths = [line.strip().removesuffix(": cannot read") for line in out.err.splitlines()]
    expected = {'bold': '[bold]x.txt', 'file': 'v2].txt',
                'folder': str(Path('report[') / 'v2].txt')}[target]
    assert expected in paths


def test_markup_error_cells_and_messages(scratch, capsys):
    report, est = P.scan_progressive(scratch[3])
    report.results[0].error = 'cannot read [/v2] [bold]x'
    report.results[0].detail['kind'] = '[bold]x'
    est.stopped = 'reader [/v2]'
    render_table(report, est, scratch[3], Console(width=200))
    output = capsys.readouterr().out
    assert 'cannot read [/v2] [bold]x' in output and 'reader [/v2]' in output


@pytest.mark.parametrize('phase', ['walk-empty', 'walk', 'discovery', 'pool', 'measuring', 'sample'])
def test_interrupt_keeps_results(scratch, monkeypatch, capsys, phase):
    root = scratch[3]
    for n in range(20):
        (root / f'{n}.txt').write_text('hello world ' * 3000)
    real_scan = P.scan_progressive
    def scan(*args, **kwargs):
        kwargs['processes'] = False
        kwargs['workers'] = 1
        return real_scan(*args, **kwargs)
    monkeypatch.setattr(cli, 'scan_progressive', scan)
    if phase.startswith('walk'):
        def walk(root, recursive, cloud, report, deadline, out):
            if phase == 'walk':
                p = root / '0.txt'
                out.append(P.Entry(p, 'txt', p.stat().st_size))
            raise KeyboardInterrupt
        monkeypatch.setattr(P, 'walk', walk)
    elif phase == 'pool':
        def pool(*a, **kw):
            raise KeyboardInterrupt
        monkeypatch.setattr(P, 'ThreadPoolExecutor', pool)
    elif phase in ('discovery', 'sample'):
        original = cli.stage_line
        interrupted = False
        def stage(est):
            nonlocal interrupted
            if not interrupted and ((phase == 'discovery' and est.measured == 0) or (phase == 'sample' and 0 < est.measured < est.total)):
                interrupted = True
                raise KeyboardInterrupt
            return original(est)
        monkeypatch.setattr(cli, 'stage_line', stage)
        monkeypatch.setattr(P, 'EMIT_INTERVAL', 0)
    else:
        def wait(*a, **kw):
            raise KeyboardInterrupt
        monkeypatch.setattr(P, 'wait', wait)
    try:
        rc = cli.main([str(root)])
    except KeyboardInterrupt:
        pytest.fail('interrupt escaped without a result')
    assert rc == 0
    out = capsys.readouterr()
    data = json.loads(next(scratch[1].glob('*.json')).read_text())
    assert data['result_lines'] == out.out.splitlines()[1:3]
    assert 'Stopped early by Ctrl+C' in out.err
    assert data['stopped'] == 'stopped by user'
    assert data['complete'] is False
    decoded = scancode.decode(data['scan_code'])
    assert decoded['walk_incomplete'] == phase.startswith('walk')
    if phase == 'sample':
        assert 0 < decoded['files_measured'] < decoded['files_counted']
    elif phase != 'walk-empty':
        assert 'Plain text and data' in out.out


@pytest.mark.parametrize('desktop_state', ['missing', 'symlink'])
def test_prefer_defaults_outside_scan(scratch, monkeypatch, capsys, desktop_state):
    home, desktop, _, root = scratch
    desktop.rmdir()
    monkeypatch.chdir(root)
    if desktop_state == 'symlink':
        try:
            desktop.symlink_to(root, target_is_directory=True)
        except OSError:
            pytest.skip('symlink privilege unavailable')
    assert cli.main([str(root)]) == 0
    out = capsys.readouterr()
    assert 'Result file: on your Desktop' not in out.out
    assert not list(root.glob('*.json'))
    assert list(home.glob('*.json'))
    assert 'in your home folder:' in out.out


@pytest.mark.parametrize('case', ['readonly', 'dangling', 'unicode', 'write-failure'])
def test_destination_banner(scratch, monkeypatch, capsys, case):
    home, desktop, cwd, root = scratch
    if case == 'unicode':
        desktop = home / 'Büro 資料 with spaces'
        desktop.mkdir()
        monkeypatch.setattr(R, 'desktop_directory', lambda: desktop)
    elif case == 'dangling':
        desktop.rmdir()
        try:
            desktop.symlink_to(home / 'missing', target_is_directory=True)
        except OSError:
            pytest.skip('symlink privilege unavailable')
    elif case == 'readonly':
        desktop.rmdir()
        if os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0):
            pytest.skip('requires POSIX permissions')
        cwd.chmod(0o555)
    else:
        original = Path.open
        def open_file(path, mode='r', *a, **kw):
            if mode == 'x' and path.parent == desktop:
                raise PermissionError('simulated Desktop write failure')
            return original(path, mode, *a, **kw)
        monkeypatch.setattr(Path, 'open', open_file)
    try:
        assert cli.main([str(root)]) == 0
    finally:
        cwd.chmod(0o755)
    out = capsys.readouterr()
    actual = desktop if case == 'unicode' else home
    assert len(list(actual.glob('*.json'))) == 1
    if actual == desktop:
        assert 'on your Desktop:' in out.out
    else:
        assert 'on your Desktop:' not in out.out
    # Pre-scan placement is tentative: the actual write can still fail.
    assert 'When it finishes, look for the result file' not in out.err
    assert home.name not in out.out + out.err


@pytest.mark.parametrize('value', ['', 'relative/Desktop'])
def test_invalid_windows_desktop_values(scratch, monkeypatch, value):
    monkeypatch.setattr(R, 'desktop_directory', DESKTOP_DIRECTORY)
    monkeypatch.setattr(R.sys, 'platform', 'win32')
    monkeypatch.setitem(sys.modules, 'winreg', SimpleNamespace(
        HKEY_CURRENT_USER=0, OpenKey=lambda *a: nullcontext(1),
        QueryValueEx=lambda *a: (value, 2), ExpandEnvironmentStrings=lambda s: s))
    assert R.desktop_directory() == scratch[0] / 'Desktop'


def test_missing_input_does_not_disclose_path(scratch, capsys):
    assert cli.main([str(scratch[3] / 'private-missing')]) == 2
    output = capsys.readouterr()
    assert scratch[0].name not in output.err and scratch[3].name not in output.err


@pytest.mark.parametrize('phase', ['scan', 'save'])
def test_unexpected_error_does_not_disclose_path(scratch, monkeypatch, capsys, phase):
    def broken(*args, **kwargs):
        raise ValueError(f'internal failure {scratch[3] / "secret-distinctive.txt"}')
    def exit_process(status):
        raise SystemExit(status)
    monkeypatch.setattr(cli if phase == 'scan' else R,
                        'scan_progressive' if phase == 'scan' else 'write_result', broken)
    monkeypatch.setattr(sys, 'argv', ['poma-estimate', str(scratch[3])])
    monkeypatch.setattr(cli, '_reap_children', lambda: None)
    monkeypatch.setattr(os, '_exit', exit_process)
    with pytest.raises(SystemExit) as exc:
        cli.run()
    assert exc.value.code == 1
    out = capsys.readouterr()
    assert 'Something went wrong inside the tool.' in out.err
    assert 'Nothing was sent.' in out.err
    assert 'results already printed still stand' in out.err
    assert 'copy only the text between the two lines to POMA' in out.err
    assert 'selected location' not in out.err
    assert ('Estimated PrimeCut' in out.out) == (phase == 'save')
    for marker in ('ValueError', scratch[0].name, scratch[3].name, 'secret-distinctive.txt'):
        assert marker not in out.err


@pytest.mark.parametrize('desktop_state', ['available', 'missing', 'denied'])
def test_scan_home_from_home_twice(scratch, monkeypatch, capsys, desktop_state):
    home, desktop, _, _ = scratch
    monkeypatch.chdir(home)
    if desktop_state == 'missing':
        desktop.rmdir()
    elif desktop_state == 'denied':
        original = Path.open
        def open_file(path, mode='r', *args, **kwargs):
            if path.parent == desktop and mode == 'x':
                raise PermissionError('Desktop is not writable')
            return original(path, mode, *args, **kwargs)
        monkeypatch.setattr(Path, 'open', open_file)
    outputs = []
    for _ in range(2):
        assert cli.main([str(home)]) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0].splitlines()[1:3] == outputs[1].splitlines()[1:3]
    destination = desktop if desktop_state == 'available' else home
    files = list(destination.glob('poma-estimate-result-*.json'))
    assert len(files) == 2
    for path in files:
        assert scancode.decode(json.loads(path.read_text())['scan_code'])['files_counted'] == 1
    assert ('on your Desktop:' if desktop_state == 'available' else 'in your home folder:') in outputs[1]


@pytest.mark.parametrize('destination', ['desktop', 'home-child', 'outside'])
def test_destination_display(scratch, tmp_path, destination):
    home, desktop, _, root = scratch
    directory = {'desktop': desktop, 'home-child': home / 'Shared reports',
                 'outside': tmp_path / 'Shared reports'}[destination]
    directory.mkdir(exist_ok=True)
    location = {'desktop': 'on your Desktop: chosen.json', 'home-child': '~/Shared reports/chosen.json',
                'outside': str(directory / 'chosen.json')}[destination]
    if os.name == 'nt' and destination == 'home-child':
        location = str(Path('~') / 'Shared reports' / 'chosen.json')
    assert R.display_location(directory / 'chosen.json') == location
