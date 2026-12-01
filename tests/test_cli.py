"""The public CLI has one scan mode and keeps file details outside shared results."""
import io
import json
import sys
from pathlib import Path

import pytest

from poma_estimate import __version__, cli, progressive, result_file, scancode


REMOVED_FLAGS = [
    "--details", "--include-icloud", "--brief", "--no-file", "--out", "--scan-code",
    "--decode", "--no-recurse", "--json", "-v", "--verbose", "--workers", "--budget",
]
START = "----- copy from here -----"
END = "----- to here -----"


def test_parser_accepts_only_optional_path_help_and_version(capsys):
    parser = cli._build_parser()
    assert vars(parser.parse_args([])) == {"path": None}
    assert vars(parser.parse_args(["folder with spaces"])) == {"path": Path("folder with spaces")}
    assert {option for action in parser._actions for option in action.option_strings} == {
        "--help", "--version",
    }
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "[path]" in help_text and "asked for if omitted" in help_text
    for flag in REMOVED_FLAGS:
        assert flag not in help_text.split()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"poma-estimate {__version__}\n"


@pytest.mark.parametrize("args", [[flag] for flag in [*REMOVED_FLAGS, "--unknown", "--ver", "--he", "-h"]]
                         + [["one", "two"]])
def test_unknown_arguments_fail_with_short_usage(args, monkeypatch, capsys):
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: pytest.fail("started scanning"))
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err.splitlines() == [
        "usage: poma-estimate [--help] [--version] [path]",
        "poma-estimate: error: unrecognized arguments",
    ]


@pytest.mark.parametrize("option,value", [("--help", "--json"), ("--version", "--budget")])
def test_help_and_version_reject_values_without_echoing_them(option, value, monkeypatch, capsys):
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: pytest.fail("started scanning"))
    with pytest.raises(SystemExit) as exc:
        cli.main([f"{option}={value}"])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err.splitlines() == [
        "usage: poma-estimate [--help] [--version] [path]",
        f"poma-estimate: error: argument {option}: does not take a value",
    ]


@pytest.mark.parametrize("cpus,workers", [(None, 1), (1, 1), (4, 4), (32, 8)])
def test_fixed_scan_defaults_and_result_save(tmp_path, monkeypatch, capsys, saved_results, cpus, workers):
    report, est = progressive.scan_progressive(tmp_path)
    monkeypatch.setattr(cli.os, "cpu_count", lambda: cpus)

    def scan(root, **kwargs):
        assert root == tmp_path.resolve()
        assert kwargs["recursive"] is True
        assert kwargs["include_icloud"] is False
        assert kwargs["workers"] == workers
        assert kwargs["budget"] == 600
        assert kwargs["processes"] is True
        assert callable(kwargs["on_stage"])
        return report, est

    monkeypatch.setattr(cli, "scan_progressive", scan)
    assert cli.main([str(tmp_path)]) == 0
    saved, = saved_results.glob("poma-estimate-result-*.json")
    output = capsys.readouterr().out
    assert f"Result file: on your Desktop: {saved.name}" in output.split(END)[1]
    assert json.loads(saved.read_text())["poma_estimate_result"] is True


def test_default_recurses_shows_counts_and_always_saves(tmp_path, run_cli, saved_results):
    (tmp_path / "a.txt").write_text("hello")
    nested = tmp_path / "sub" / "nested"
    nested.mkdir(parents=True)
    (nested / "b.md").write_text("# hello")
    for run_number in (1, 2):
        output = run_cli(str(tmp_path))
        assert output.returncode == 0, output.stderr
        lines = output.stdout.splitlines()
        assert len(lines) == 8
        assert lines[0] == START and lines[-3] == END
        assert any(line.startswith("Markdown: 1 file,") for line in lines)
        assert any(line.startswith("Plain text and data (TXT, CSV, JSON, ...): 1 file,") for line in lines)
        assert lines[-2].startswith("Result file: on your Desktop:")
        assert lines[-1].endswith("nothing has been sent automatically.")
        files = list(saved_results.glob("*.json"))
        assert len(files) == run_number
        for saved in files:
            data = json.loads(saved.read_text())
            assert data["result_lines"] == lines[1:3]
            assert scancode.decode(data["scan_code"])["files_measured"] == 2


@pytest.mark.parametrize("count", [0, 1, 20, 23])
def test_unreadable_list_is_capped_and_stays_outside_shared_results(tmp_path, monkeypatch, saved_results, count):
    root = tmp_path / "private-folder"
    nested = root / "sub"
    nested.mkdir(parents=True)
    for number in range(count):
        (nested / f"private-file-{number:02}.txt").write_text("hello")
    report, est = progressive.scan_progressive(root)
    report.results.sort(key=lambda result: result.path)
    for number, result in enumerate(report.results):
        result.error = f"private-reason-{number:02}"
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    terminal = io.StringIO()
    monkeypatch.setattr(sys, "stdout", terminal)
    monkeypatch.setattr(sys, "stderr", terminal)
    assert cli.main([str(root)]) == 0
    before, remaining = terminal.getvalue().split(START + "\n")
    block, after = remaining.split(END + "\n")
    saved, = saved_results.glob("*.json")
    data = saved.read_text()
    shared = before + block + data + json.dumps(scancode.decode(json.loads(data)["scan_code"]))
    for private in ("private-folder", "private-file-", "private-reason-", str(root)):
        assert private not in shared
    assert str(root) not in after
    entries = [line for line in after.splitlines() if line.startswith("  sub")]
    assert len(entries) == min(count, 20)
    for number in range(count):
        expected = f"  {Path('sub') / f'private-file-{number:02}.txt'}: private-reason-{number:02}"
        assert (expected in entries) == (number < 20)
    assert ("and 3 more" in after) == (count == 23)
    if count <= 20:
        assert "more" not in after
    if count:
        summary = (f"{count} of the measured files could not be read "
                   "(for example password-protected or damaged); "
                   "they and the files they stand for are counted by size only.")
        assert summary in after
    else:
        assert "could not be read" not in after
    assert "--json" not in after and "-v" not in after


def test_omitted_path_is_prompted_and_saved(tmp_path, monkeypatch, capsys, saved_results):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: f'"{tmp_path}"')
    assert cli.main([]) == 0
    assert "Drag the folder" in capsys.readouterr().err
    assert len(list(saved_results.glob("*.json"))) == 1


def test_save_failure_keeps_copy_block_and_returns_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(result_file, "result_paths", lambda **kw: [tmp_path / "missing" / "result.json"])
    assert cli.main([str(tmp_path)]) == 1
    output = capsys.readouterr()
    assert START in output.out and END in output.out
    assert "Result file:" not in output.out
    assert "copy the text between the two lines and send it to POMA" in output.err


def test_time_limit_message_has_no_option_hint(tmp_path, monkeypatch, capsys, saved_results):
    report, est = progressive.scan_progressive(tmp_path)
    est.stopped = "time budget reached"
    est.elapsed = 600
    est.eta_all = 600
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    assert cli.main([str(tmp_path)]) == 0
    output = capsys.readouterr().err
    assert "The time limit (600 s) ended the scan" in output
    assert "about 20 min in total." in output
    assert "--budget" not in output
