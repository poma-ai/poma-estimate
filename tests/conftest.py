"""Keep default CLI result files in temporary folders."""
import json
import subprocess
import sys

import pytest

from poma_estimate import result_file
from poma_estimate.output import render_json
from poma_estimate.progressive import scan_progressive


@pytest.fixture
def saved_results(tmp_path_factory, monkeypatch):
    desktop = tmp_path_factory.mktemp("results")
    monkeypatch.setattr(result_file, "desktop_directory", lambda: desktop)
    return desktop


@pytest.fixture
def run_cli(saved_results):
    def run(*args, desktop=saved_results, **kwargs):
        script = """
import sys
from pathlib import Path
from poma_estimate import cli, result_file
desktop = Path(sys.argv.pop(1))
result_file.desktop_directory = lambda: desktop
cli.run()
"""
        return subprocess.run([sys.executable, "-c", script, str(desktop), *args],
                              capture_output=True, timeout=120, **{"text": True, **kwargs})
    return run


@pytest.fixture
def scan_json():
    def scan(root):
        report, est = scan_progressive(root, processes=True)
        return json.loads(render_json(report, est, root))
    return scan
