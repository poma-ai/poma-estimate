"""Guard package imports and exercise readers with network operations forbidden."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest

import poma_estimate


NETWORK_MODULES = {
    "socket", "_socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx", "httpcore",
    "aiohttp", "ftplib", "smtplib", "imaplib", "poplib", "telnetlib", "xmlrpc", "websockets",
    "websocket", "asyncio", "aioftp", "paramiko", "boto3", "botocore", "grpc",
}


def network_imports(source):
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and node.args:
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name in ("__import__", "import_module"):
                assert isinstance(node.args[0], ast.Constant), "dynamic imports must be auditable"
                found.add(node.args[0].value.split(".")[0])
    return found & NETWORK_MODULES


def test_package_import_walk_has_no_network_modules():
    root = Path(poma_estimate.__file__).parent
    for path in root.rglob("*.py"):
        assert not network_imports(path.read_text()), path


@pytest.mark.parametrize("source", ["import socket", "from urllib.request import urlopen",
                                    "def f():\n import requests", "importlib.import_module('httpx')"])
def test_import_guard_detects_network_modules(source):
    assert network_imports(source)


def test_missing_or_damaged_vocabulary_never_downloads(tmp_path, monkeypatch):
    from poma_estimate import tokenizer
    tokenizer._encoder.cache_clear()
    monkeypatch.setattr(tokenizer, "_DATA", tmp_path)
    with pytest.raises(FileNotFoundError):
        tokenizer.count_tokens("hello")
    (tmp_path / "fb374d419588a4632f3f557e76b4b70aebbca790").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="damaged"):
        tokenizer.count_tokens("hello")
    tokenizer._encoder.cache_clear()


def test_readers_do_not_attempt_network(tmp_path):
    script = r'''
import sys
attempts = []
def audit(event, args):
    if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.sendto", "socket.bind"}:
        attempts.append(event)
        raise AssertionError("network access forbidden")
sys.addaudithook(audit)
from pathlib import Path
from poma_estimate.scan import estimate_one
root = Path(sys.argv[1])
(root / "text.txt").write_text("hello world")
(root / "page.html").write_text('<html><img src="https://example.invalid/image.png"><p>hello</p></html>')
(root / "page.xml").write_text('<!DOCTYPE doc SYSTEM "https://example.invalid/document.dtd"><doc>hello</doc>')
(root / "notes.md").write_text('![image](https://example.invalid/image.png) hello')
from docx import Document
word = Document(); word.add_paragraph("hello world"); word.save(root / "word.docx")
from pypdf import PdfWriter
pdf = PdfWriter(); pdf.add_blank_page(width=600, height=800); pdf.write(root / "document.pdf")
from ebooklib import epub
book = epub.EpubBook(); book.set_identifier("test"); book.set_title("Test"); book.set_language("en")
chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml", content="<html><body><p>hello</p></body></html>")
book.add_item(chapter); book.add_item(epub.EpubNcx()); book.spine = [chapter]; epub.write_epub(str(root / "book.epub"), book)
for path in root.iterdir():
    result = estimate_one(path)
    assert not result.error, result.error
assert not attempts, attempts
'''
    out = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr


def test_cloud_placeholders_are_skipped_even_with_legacy_flag(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from poma_estimate import progressive, scan
    source = tmp_path / "cloud.txt"
    source.write_text("hello")
    original_stat = Path.stat
    def stat(path, *args, **kwargs):
        s = original_stat(path, *args, **kwargs)
        return SimpleNamespace(st_mode=s.st_mode, st_size=s.st_size, st_flags=scan._UF_DATALESS)
    monkeypatch.setattr(Path, "stat", stat)
    report = scan.ScanReport()
    assert progressive.walk(source, True, True, report) == []
    assert report.icloud_skipped == [source]
    monkeypatch.setattr(scan, "_is_icloud_placeholder", lambda p: True)
    assert scan.scan_path(source, include_icloud_placeholders=True).icloud_skipped == [source]
