"""The append-only file that holds everything the system knows.

One accepted command is one line: the command and the records it produced. The line is synced to disk
before the command is acknowledged, so a command and its records are either all there or not at all.
Each line carries the SHA-256 of the line before it. After a crash the last line may lack its newline.
Such a line was never acknowledged and is cut off; any other damage stops the program.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class JournalError(Exception):
    """The journal is damaged, in use, or belongs to another approval."""


def encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _sync_folder(folder: Path) -> None:
    if os.name != "nt":  # Windows cannot sync a folder
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data):]


def replace_file(path: Path, data: bytes) -> None:
    """The file is the old one or the new one, never a part of either."""
    pending = path.with_name(path.name + ".pending")
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0))
    try:
        write_all(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(pending, path)
    _sync_folder(path.parent)


def _lock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        raise JournalError("another process is using the journal") from e


class Journal:
    """Opens the journal for one process at a time. ``entries`` are the lines after the first."""

    def __init__(self, folder: Path, header: dict):
        folder.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        self._lock_fd = os.open(folder / "journal.lock", flags)
        self._fd = -1
        try:
            _lock(self._lock_fd)
            self._fd = os.open(folder / "journal.jsonl", flags)
            _sync_folder(folder)
            lines = self._whole_lines()
            self._last = hashlib.sha256(b"").hexdigest()
            if not lines:
                self._append({"header": header})
            self.entries = [self._read(n, line) for n, line in enumerate(lines, 1)][1:]
            if lines and json.loads(lines[0])["header"] != header:
                raise JournalError("the journal was started under another approval")
        except BaseException:
            self.close()
            raise

    def _whole_lines(self) -> list[bytes]:
        data = b""
        while chunk := os.read(self._fd, 1 << 20):
            data += chunk
        whole = data[:data.rfind(b"\n") + 1]
        if len(whole) < len(data):
            os.ftruncate(self._fd, len(whole))
            os.fsync(self._fd)
        os.lseek(self._fd, len(whole), os.SEEK_SET)
        return whole.split(b"\n")[:-1]

    def _read(self, number: int, line: bytes) -> dict:
        try:
            entry = json.loads(line)
            if entry["prev"] != self._last:
                raise ValueError("it does not follow the line before it")
        except (ValueError, KeyError, TypeError) as e:
            raise JournalError(f"journal line {number} is damaged: {e}") from e
        self._last = hashlib.sha256(line).hexdigest()
        return entry

    def _append(self, entry: dict) -> None:
        line = encode({"prev": self._last, **entry})
        write_all(self._fd, line + b"\n")
        os.fsync(self._fd)
        self._last = hashlib.sha256(line).hexdigest()

    def append(self, command: dict, records: list[dict]) -> None:
        self._append({"command": command, "records": records})

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
        os.close(self._lock_fd)
