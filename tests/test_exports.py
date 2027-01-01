"""The files of the examples, byte for byte. A new rule or a new schema version must not change what older commands give."""

import hashlib

import pytest

from tests.line import LINE2, MATERIALS, ROOT, sindri

PAINT = [ROOT / "examples/paint.jsonl", ROOT / "examples/paint-correction.jsonl"]


@pytest.mark.parametrize("commands, sha256", [
    (LINE2, "51e48b5ff568ffd51d17978c8f7b91181383a75deb0f133e9422eb3ca189dfb6"),
    ([MATERIALS], "e76c5f625963f783b4bd0ef33a5fc47d0613ceb4fb6929db6ca816df97ef0e92"),
    (PAINT[:1], "d377654ff29ee6cc4e3503e8857251f1000d7961fd1d9cca235e15954b344052"),
    (PAINT, "ac8f5d8fcef42556696016ee94df44da626446bc8e80b6bb4ff3879dfcebf036")])
def test_the_exported_bytes(tmp_path, commands, sha256):
    assert sindri(tmp_path / "data", "apply", *commands) == 0
    assert sindri(tmp_path / "data", "export", "--out", tmp_path / "out") == 0
    assert (tmp_path / "out/counter-breaks.jsonl").read_bytes() == b"", "newer than these sums, and there although nobody reported a break"
    files = b"".join(p.name.encode() + b"\n" + p.read_bytes() for p in sorted((tmp_path / "out").iterdir()) if p.name != "counter-breaks.jsonl")
    assert hashlib.sha256(files).hexdigest() == sha256
