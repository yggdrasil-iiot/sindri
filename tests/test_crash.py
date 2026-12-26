"""Killed at 106 named moments, the system loses no acknowledged command and records none twice."""

import shutil
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest

from sindri.journal import Journal, JournalError
from tests.line import LINE2, MATERIALS, ROOT, arguments, folder, process, read

FILES = [*LINE2, MATERIALS]
COMMANDS = 75
# While recording: at the first line (the header) and at 21 of the commands after it. While exporting: at each file.
RECORDING = [(point, n) for point in ("before-write", "half-written", "written", "synced") for n in (1, 2, 3, *range(4, COMMANDS, 4), COMMANDS)]
EXPORTING = [(point, n) for point in ("before-write", "half-written", "written", "synced", "before-replace", "replaced") for n in (1, 2, 3)]


def kill_at(point, n, *argv):
    """Runs until the point is reached, kills the process with the operating system's kill, returns what it had acknowledged."""
    with subprocess.Popen([sys.executable, "-m", "tests.crash_child", point, str(n), *argv], cwd=ROOT, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        assert child.stderr.readline() == "REACHED\n", f"{point} {n} was not reached"
        child.kill()
        out, _ = child.communicate(timeout=30)
        assert child.returncode != 0
        return out.split()


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    """The same work without a crash."""
    base = tmp_path_factory.mktemp("whole")
    for step in (("apply", *FILES), ("export", "--out", base / "out")):
        done = process(base / "data", *step)
        assert done.returncode == 0, done.stderr
    assert len(read(base / "data/journal.jsonl")) == COMMANDS + 1
    return base


def test_killed_while_recording(whole, tmp_path):
    def trial(case):
        point, n = case
        data = tmp_path / f"{point}-{n}"
        acknowledged = kill_at(point, n, *arguments(data, "apply", *FILES))
        raw = (data / "journal.jsonl").read_bytes()
        recorded = [line["command"]["commandId"] for line in read_whole(raw)[1:]]
        assert recorded[:len(acknowledged)] == acknowledged and len(recorded) - len(acknowledged) in (0, 1)
        again = process(data, "apply", *FILES)
        assert again.returncode == 0, again.stderr
        assert again.stdout.split() == [line["command"]["commandId"] for line in read(whole / "data/journal.jsonl")[1:]][len(recorded):]
        assert folder(data) == folder(whole / "data")
        return point

    with ThreadPoolExecutor(6) as pool:
        reached = Counter(pool.map(trial, RECORDING))
    assert reached == dict.fromkeys(("before-write", "half-written", "written", "synced"), 22)


def read_whole(raw):
    import json
    return [json.loads(line) for line in raw[:raw.rfind(b"\n") + 1].splitlines()]


def test_killed_while_exporting(whole, tmp_path):
    expected = folder(whole / "out")

    def trial(case):
        point, n = case
        data, out = tmp_path / f"data-{point}-{n}", tmp_path / f"out-{point}-{n}"
        shutil.copytree(whole / "data", data)
        out.mkdir()
        for name in expected:
            (out / name).write_bytes(b"old")
        kill_at(point, n, *arguments(data, "export", "--out", out))
        left = folder(out)
        assert all(left[name] in (b"old", expected[name]) for name in expected), "a reader sees the old file or the new one"
        assert process(data, "export", "--out", out).returncode == 0
        assert folder(out) == expected
        assert folder(data) == folder(whole / "data")

    with ThreadPoolExecutor(6) as pool:
        assert len(list(pool.map(trial, EXPORTING))) == 18


@pytest.mark.parametrize("damage", [
    lambda lines: [*lines[:5], *lines[6:]],
    lambda lines: [*lines[:5], lines[5].replace(b"WO-", b"WX-"), *lines[6:]],
    lambda lines: [*lines[:5], b"{}\n", *lines[6:]],
    lambda lines: [*lines[:5], lines[6], lines[5], *lines[7:]],
])
def test_a_damaged_journal_is_not_used(whole, tmp_path, damage):
    data = shutil.copytree(whole / "data", tmp_path / "data")
    path = data / "journal.jsonl"
    raw = b"".join(damage(path.read_bytes().splitlines(keepends=True)))
    path.write_bytes(raw)
    done = process(data, "export", "--out", tmp_path / "out")
    assert done.returncode == 2 and "is damaged" in done.stderr
    assert path.read_bytes() == raw and not (tmp_path / "out").exists()


def test_one_process_at_a_time_and_one_approval(tmp_path):
    first = Journal(tmp_path, {"approval": "a"})
    with pytest.raises(JournalError, match="another process"):
        Journal(tmp_path, {"approval": "a"})
    first.close()
    with pytest.raises(JournalError, match="another approval"):
        Journal(tmp_path, {"approval": "b"})
