"""Reads command files and records what they ask for."""

from __future__ import annotations

import heapq
import json
from collections.abc import Iterator
from pathlib import Path

from sindri.journal import Journal
from sindri.plant import Refused, millis


def _unique(pairs: list[tuple[str, object]]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a field is given twice")
    return dict(pairs)


def _commands(path: Path) -> Iterator[tuple[int, str, dict]]:
    with open(path, "rb") as lines:
        for number, line in enumerate(lines, 1):
            where = f"{path.name}:{number}"
            try:
                command = json.loads(line, object_pairs_hook=_unique)
                if not isinstance(command, dict):
                    raise ValueError("not an object")
                yield millis(command.get("receivedAt")), where, command
            except (ValueError, Refused) as e:
                raise Refused(f"{where}: {e}") from e


def record(plant, journal: Journal, files: list[Path]) -> int:
    """Commands of all files in the order they were received; those received together in the order of the files."""
    recorded = 0
    for _, where, command in heapq.merge(*map(_commands, files), key=lambda c: c[0]):
        try:
            if plant.seen(command):
                continue
            records = plant.decide(command)
        except Refused as e:
            raise Refused(f"{where}: {e}") from e
        journal.append(command, records)
        plant.apply(command, records)
        recorded += 1
        print(command["commandId"], flush=True)
    return recorded
