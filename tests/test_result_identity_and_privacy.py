"""Result recognition, copy-block privacy and temporary output cleanup."""
import io
import json
import sys
from pathlib import Path

import pytest

from poma_estimate import cli, progressive as P, result_file as R, scan
from poma_estimate.output import products_lines


START = "----- copy from here -----"
END = "----- to here -----"
# Both the text file and the customer ledger contribute to these totals.
EXPECTED_LINES = [
    "Estimated PrimeCut pages billed at current rates (not guaranteed): 4",
    "Estimated index4.ai distribution/difficulty index (submit this for custom pricing): "
    "2 files, 36.0 KB; Text 100%/.18",
]
LEGACY = {"format_version": 1, "tool_version": "0.4.0", "result_lines": [], "scan_code": "PE1.example"}


def test_customer_ledger_with_result_like_name_is_counted(tmp_path):
    (tmp_path / "normal.txt").write_text("hello")
    (tmp_path / "poma-estimate-result-customer-ledger.json").write_text(
        '{"records": "' + "hello world " * 3000 + '"}')
    report, est = P.scan_progressive(tmp_path)
    assert products_lines(report, est) == EXPECTED_LINES


@pytest.mark.parametrize("name", ["poma-estimate-result-20261128.json", "renamed.txt"])
@pytest.mark.parametrize("data,own", [
    ({"poma_estimate_result": True}, True), (LEGACY, True),
    ({"poma_estimate_result": 1}, False), ({"result_lines": []}, False),
    ([LEGACY], False), (None, False),
])
def test_result_identity_requires_name_and_content(tmp_path, name, data, own):
    own = own and name.startswith("poma-estimate-result-")
    path = tmp_path / name
    path.write_text(json.dumps(data))
    assert R.is_result_file(path) is own
    for walker in (lambda report: [e.path for e in P.walk(tmp_path, True, False, report)],
                   lambda report: list(scan.iter_files(tmp_path, report=report))):
        report = scan.ScanReport()
        assert walker(report) == ([] if own else [path])
        assert report.result_files_skipped == int(own)
    # Selecting even a real result explicitly means count this file.
    assert [e.path for e in P.walk(path, True, False, scan.ScanReport())] == [path]
    assert list(scan.iter_files(path)) == [path]


@pytest.mark.parametrize("missing", list(LEGACY))
def test_partial_legacy_shape_is_customer_data(tmp_path, missing):
    path = tmp_path / "poma-estimate-result-customer.json"
    path.write_text(json.dumps({k: v for k, v in LEGACY.items() if k != missing}))
    assert not R.is_result_file(path)


@pytest.mark.parametrize("payload", [b'{"poma_estimate_result": true} trailing',
                                     b'{"poma_estimate_result": true, "x": "\xff"}',
                                     b'{"poma_estimate_result": true}' + b' ' * 65536])
def test_invalid_or_large_result_is_customer_data(tmp_path, payload):
    path = tmp_path / "poma-estimate-result-customer.json"
    path.write_bytes(payload)
    assert not R.is_result_file(path)


def test_result_detection_caps_reads(tmp_path, monkeypatch):
    path = tmp_path / "poma-estimate-result-growing.json"
    path.write_text("{}")
    reads = []

    class GrowingFile(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            assert 0 < size <= 65537
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda *a, **kw: GrowingFile(
        b'{"poma_estimate_result":true}' + b' ' * 70000))
    assert not R.is_result_file(path)
    assert reads


@pytest.mark.parametrize("name", ["poma-estimate-result-one.json", "poma-estimate-result-two.json"])
def test_skipped_reports_are_reported(tmp_path, capsys, name, saved_results):
    (tmp_path / name).write_text(json.dumps(LEGACY))
    (tmp_path / "poma-estimate-result-another.json").write_text('{"poma_estimate_result": true}')
    (tmp_path / "normal.txt").write_text("hello")
    assert cli.main([str(tmp_path)]) == 0
    output = capsys.readouterr()
    assert "2 earlier poma-estimate result files in this folder were not counted" in output.err
    assert "1 file, 5 B" in output.out


def test_copy_block_excludes_private_names(tmp_path, monkeypatch, saved_results):
    home = tmp_path / "Jane-distinctive-private-user"
    root = home / "distinctive-customer-folder"
    root.mkdir(parents=True)
    source = root / "distinctive-private-document.txt"
    source.write_text("hello")
    desktop = home / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(R, "desktop_directory", lambda: desktop)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("USER", home.name)
    monkeypatch.setenv("USERNAME", home.name)
    report, est = P.scan_progressive(root)
    report.results[0].error = "Cannot read " + str(source)
    monkeypatch.setattr(cli, "scan_progressive", lambda *a, **kw: (report, est))
    # A single stream captures actual ordering across stdout and stderr.
    terminal = io.StringIO()
    monkeypatch.setattr(sys, "stdout", terminal)
    monkeypatch.setattr(sys, "stderr", terminal)
    assert cli.main([str(root)]) == 0
    target, = desktop.glob("*.json")
    text = terminal.getvalue()
    assert text.count(START) == text.count(END) == 1
    before, rest = text.split(START + "\n")
    block, after = rest.split(END + "\n")
    assert block.splitlines()[:2] == products_lines(report, est)
    assert len(block.splitlines()) == 3
    for name in (home.name, root.name, source.name, target.name):
        assert name not in block and name not in before
    assert target.name in after
    assert source.name in after
    handoff = "Send the result file, or copy the text between the two lines, to POMA"
    assert handoff in before and handoff in after
    assert json.loads(target.read_text())["poma_estimate_result"] is True
    for name in (home.name, root.name, source.name):
        assert name not in target.read_text()


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize("deny_cleanup", [False, True])
def test_output_probe_cleanup(tmp_path, monkeypatch, capsys, interrupt, deny_cleanup):
    target = tmp_path / "probe-interrupted.json"
    original_open = Path.open
    created = []

    def open_probe(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if mode == "x":
            created.append(path)
            if interrupt:
                stream.close()
                raise KeyboardInterrupt
        return stream

    monkeypatch.setattr(Path, "open", open_probe)
    if deny_cleanup:
        def denied(path, *args, **kwargs):
            raise PermissionError("delete denied")
        monkeypatch.setattr(Path, "unlink", denied)
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            R.validate_output(target)
    elif deny_cleanup:
        with pytest.raises(OSError):
            R.validate_output(target)
    else:
        R.validate_output(target)
    assert created and all(p.name.startswith(".poma-estimate-output-check-") and p.suffix == ".tmp"
                           for p in created)
    assert not list(tmp_path.glob("*.json"))
    if deny_cleanup:
        message = capsys.readouterr().err
        assert "could not remove the temporary output check file" in message
        assert created[0].name in message
    else:
        assert not list(tmp_path.iterdir())
