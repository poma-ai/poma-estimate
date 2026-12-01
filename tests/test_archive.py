import io
import tarfile
import zipfile

from poma_estimate.measures import measures_for
from poma_estimate.scan import estimate_one


def _zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)


def test_zip_counts_its_contents_and_lists_them(tmp_path):
    p = tmp_path / "bundle.zip"
    _zip(p, {"a.txt": "word " * 4000, "docs/b.md": "x" * 8192, "__MACOSX/._a.txt": "x",
             "inner.zip": b"PK\x05\x06" + b"\0" * 18, "c.unknownext": "x"})
    r = estimate_one(p)
    assert r.error is None
    d = r.detail
    assert r.band.expected == max(1, round(d["unpacked_units_est"]))  # contents, not the container
    assert d["kind"] == "archive" and d["archive_toc"] == "listed"
    assert d["archive_supported_members"] == 3  # a.txt, b.md and the nested inner.zip (counted by its size)
    assert d["archive_nested_archives"] == 1
    assert d["unpacked_units_est"] >= 2 and d["archive_supported_bytes"] > 0
    g, m = measures_for(d, r.ext, r.size_bytes)
    assert g == "archive" and (m["files"], m["bytes"], m["contained_files"]) == (1, r.size_bytes, 3) and m["contained_bytes"] > 0


def test_zip_bomb_is_never_decompressed(tmp_path):
    p = tmp_path / "bomb.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.txt", b"\0" * 50_000_000)  # 50 MB of zeros, ~50 KB compressed
    r = estimate_one(p)
    assert r.detail["archive_member_bytes"] == 50_000_000  # read from the directory, not by inflating
    assert r.band.expected > 1000  # 50 MB of text, as declared


def test_tar_is_counted_but_not_listed(tmp_path):
    data = b"hello " * 1000
    for name, mode in (("x.tar", "w"), ("x.tar.gz", "w:gz")):
        with tarfile.open(tmp_path / name, mode) as t:
            ti = tarfile.TarInfo("notes.txt"); ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
        r = estimate_one(tmp_path / name)
        assert r.detail["archive_toc"] == "not listable" and r.error is None
        assert r.detail["contents_from"] == "size guess" and r.band.expected >= 1


def test_zip_with_too_many_entries_is_not_parsed(tmp_path, monkeypatch):
    from poma_estimate.estimators import archive
    p = tmp_path / "many.zip"
    _zip(p, {f"f{i}.txt": "x" for i in range(50)})
    monkeypatch.setattr(archive, "MAX_MEMBERS", 10)
    r = estimate_one(p)
    assert r.detail["archive_toc"] == "too large to list" and r.detail["archive_declared_entries"] == 50


def test_zip_lying_about_its_directory_is_bounded(tmp_path):
    import struct
    p = tmp_path / "liar.zip"
    _zip(p, {"a.txt": "x" * 100})
    data = bytearray(p.read_bytes())
    i = data.rfind(b"PK\x05\x06")
    data[i + 10:i + 12] = struct.pack("<H", 0xFFFF)  # ZIP64 marker in the plain record
    p.write_bytes(bytes(data))
    assert estimate_one(p).detail["archive_toc"] == "too large to list"
    data[i + 10:i + 12] = struct.pack("<H", 1)
    data[i + 12:i + 16] = struct.pack("<I", 10_000_000)  # directory claims to run past the file end
    p.write_bytes(bytes(data))
    r = estimate_one(p)
    assert r.detail["archive_toc"] == "unreadable" and r.band.expected >= 1


def test_nested_archive_counts_by_size_unpacked(tmp_path):
    inner = tmp_path / "inner.zip"
    _zip(inner, {"a.txt": "x"})
    outer = tmp_path / "outer.zip"
    _zip(outer, {"inner.zip": inner.read_bytes()})
    d = estimate_one(outer).detail
    assert d["archive_nested_archives"] == 1 and d["unpacked_units_est"] >= 1.0


def test_unreadable_archive_still_one_unit(tmp_path):
    p = tmp_path / "broken.zip"
    p.write_bytes(b"not a zip at all")
    r = estimate_one(p)
    assert r.error is None and r.band.expected >= 1
    assert r.detail["archive_toc"] == "unreadable"


def test_rar_has_no_toc_but_counts(tmp_path):
    p = tmp_path / "x.rar"
    p.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\0" * 64)
    r = estimate_one(p)
    assert r.band.expected >= 1 and r.detail["archive_members"] == 0 and r.detail["archive_toc"] == "not listable"


def test_unlisted_archive_is_counted_by_size_not_as_one_unit(tmp_path):
    p = tmp_path / "big.rar"
    p.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\0" * 20_000_000)
    r = estimate_one(p)
    assert r.band.expected > 100
    g, m = measures_for(r.detail, r.ext, r.size_bytes)
    assert g == "archive" and m["unlisted_files"] == 1 and m["bytes"] == r.size_bytes  # counted by size only


def test_zip_members_each_round_up_to_whole_pages(tmp_path):
    """Each member is a file of its own: its size guess rounds up per member, like an unpacked file
    (1.5625 pages each -> 2 each), never summed as fractions and rounded once."""
    p = tmp_path / "many.zip"
    _zip(p, {f"t{i}.txt": "a" * 4800 for i in range(100)})  # 4,800 B = 1.5625 blocks by the size model
    r = estimate_one(p)
    assert r.band.expected == 200


def test_mixed_zip_rounds_each_member(tmp_path):
    import io as _io
    inner = _io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_STORED) as z:
        z.writestr("pad.bin", b"\0" * 40_000)
    p = tmp_path / "mixed.zip"
    _zip(p, {"a.txt": "a" * 4800, "b.md": "x" * 100, "inner.zip": inner.getvalue(), "c.unknownext": "x"})
    r = estimate_one(p)
    # a.txt 1.5625 -> 2, b.md tiny -> 1, inner.zip as a PDF of ~40 KB (~1.3) -> 2, unknown ignored
    assert r.band.expected == 5


def test_listed_zip_with_no_supported_members_counts_zero(tmp_path):
    p = tmp_path / "cad.zip"
    _zip(p, {"a.dwg": "x" * 5000, "b.dwg": "y" * 5000})
    r = estimate_one(p)
    assert r.detail["archive_toc"] == "listed" and r.band.expected == r.band.low == r.band.high == 0


def test_unlisted_zip_keeps_its_size_guess(tmp_path):
    p = tmp_path / "bad.zip"
    p.write_bytes(b"PK\x03\x04garbage")
    assert estimate_one(p).band.expected >= 1


def test_dot_slash_member_paths_are_not_hidden(tmp_path):
    """tar -a writes zips with ./name members; ./ is the archive root, not a hidden folder."""
    p = tmp_path / "bundle.zip"
    _zip(p, {"./a.txt": "a" * 4800, "./sub/b.md": "x" * 100, "./.hidden.txt": "h" * 4800, "./": ""})
    r = estimate_one(p)
    d = r.detail
    assert d["archive_supported_members"] == 2 and r.band.expected == 3  # a.txt 2 + b.md 1; .hidden skipped
