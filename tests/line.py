"""The approved line 2 and the example commands, for the tests."""

import json
import subprocess
import sys
from pathlib import Path

from sindri import approved
from sindri.__main__ import main

ROOT = Path(__file__).parent.parent
RELEASE = ROOT / "fixtures/line2"
LINE2 = [ROOT / "examples/line2" / f"{name}.jsonl" for name in ("orders", "scans", "quality")]
MATERIALS = ROOT / "examples/materials.jsonl"
STATION = "synthetic-site:line2:station"


def arguments(data: Path, *verb: object) -> list[str]:
    return ["--data", str(data), "--release", str(RELEASE), "--approval", str(RELEASE / "approval.dsse.json"),
            "--trusted-keys", str(RELEASE / "trusted-keys.jsonl"), *map(str, verb)]


def sindri(data: Path, *verb: object) -> int:
    return main(arguments(data, *verb))


def process(data: Path, *verb: object) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "sindri", *arguments(data, *verb)], cwd=ROOT, capture_output=True, text=True, timeout=60)


def rules() -> approved.Approved:
    return approved.load(RELEASE, RELEASE / "approval.dsse.json", RELEASE / "trusted-keys.jsonl")


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def folder(path: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in path.iterdir() if p.suffix == ".jsonl"}
