"""The files other systems read: CloudEvents 1.0, one event per line, in the order of recording.

``time`` is when it happened. The extension ``knownat`` is when this system recorded it, which is the
earliest moment a reader could have had it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from sindri.carriers import PAINT
from sindri.continuity import CHECK, READING
from sindri.genealogy import NUMBER
from sindri.journal import encode, replace_file
from sindri.plant import millis, stamp

FILES = {"occupancy": "occupancy.jsonl", "incident": "incidents.jsonl", "genealogy": "genealogy.jsonl",
         "permit": "permits.jsonl", "change": "changes.jsonl", "product": "products.jsonl", "order": "orders.jsonl", "attestation": "attestations.jsonl",
         "incident-check": "incident-checks.jsonl", "counter-break": "counter-breaks.jsonl"}
# What leads from a change to the commands made for it. These files exist once a change is recorded.
_OF_CHANGES = ("change", "product", "order", "attestation")
_SCHEMA = {"occupancy": "urn:forseti:schema:occupancy:1.0.0", "incident": "urn:forseti:schema:incident:1.0.0",
           "genealogy": "urn:sindri:schema:genealogy:1.1.0", "permit": "urn:bifrost:schema:work-permit:1.0.0", "change": "urn:sindri:schema:change:1.0.0",
           "incident-check": "urn:sindri:schema:incident-check:1.0.0", "counter-break": "urn:sindri:schema:counter-break:1.0.0"}
_LOCATED = "urn:sindri:schema:genealogy:1.2.0"  # only an event that says where it happened needs the newer version
_ASSEMBLED = "urn:sindri:schema:genealogy:1.3.0"  # and so do parts
_INSPECTED = "urn:sindri:schema:genealogy:1.4.0"  # and inspection, repair and shipping
_LAYERED = "urn:sindri:schema:genealogy:1.5.0"  # and a coat that names its layer
_MADE = "urn:sindri:schema:genealogy:1.6.0"  # and a part that was made here
_CHECKED = "urn:sindri:schema:genealogy:1.7.0"  # and the check of a tool
_READ = "urn:sindri:schema:genealogy:1.8.0"  # and one that says which component counted
_EVENT = {"permit": "work-permit"}


def _schema(kind: str, data: dict) -> str:
    if kind == "genealogy" and CHECK in data:
        return _READ if READING in data else _CHECKED
    if kind == "genealogy" and NUMBER in data.get("ilmd", {}):
        return _MADE
    if kind == "genealogy" and "layer" in data.get(PAINT, {}):
        return _LAYERED
    if kind == "genealogy" and data.get("bizStep") in ("inspecting", "repairing", "shipping"):
        return _INSPECTED
    if kind == "genealogy" and (data["type"] == "AssociationEvent" or NUMBER in data):
        return _ASSEMBLED
    return _LOCATED if kind == "genealogy" and "readPoint" in data else _SCHEMA[kind]


def _time(kind: str, data: dict, known: str) -> str:
    if kind in ("permit", "attestation"):
        return known
    if kind in _OF_CHANGES or kind in ("incident-check", "counter-break"):
        return stamp(data["at"])
    return data["eventTime"] if kind == "genealogy" else stamp(data["revisionEventTime" if kind == "incident" else "eventTime"])


def events(entries: list[dict], stream: str) -> Iterator[tuple[str, bytes]]:
    """Kind and bytes of every event. The same journal gives the same bytes, so a reader can hand them back to us."""
    for number, entry in enumerate(entries, 1):
        for part, record in enumerate(entry["records"], 1):
            kind, data = record["type"], record["data"]
            if kind not in FILES:
                continue
            known = stamp(millis(entry["command"]["receivedAt"]))
            yield kind, encode({
                "specversion": "1.0", "id": f"{number:08d}-{part}", "source": f"urn:sindri:{stream}", "type": f"sindri.{_EVENT.get(kind, kind)}.recorded",
                "time": _time(kind, data, known), "knownat": known, **({"dataschema": _schema(kind, data)} if kind in _SCHEMA else {}),
                "datacontenttype": "application/json", "data": data})


def export(entries: list[dict], stream: str, folder: Path) -> dict[str, int]:
    lines: dict[str, list[bytes]] = {kind: [] for kind in FILES if kind not in ("permit", "incident-check", *_OF_CHANGES)}  # these exist once there is one
    # counter-breaks.jsonl is always there: that nobody reported a break is something else than that the file got lost.
    for kind, event in events(entries, stream):
        lines.setdefault(kind, []).append(event + b"\n")
    if "change" not in lines:
        for kind in _OF_CHANGES:
            lines.pop(kind, None)
    folder.mkdir(parents=True, exist_ok=True)
    for kind in lines:
        replace_file(folder / FILES[kind], b"".join(lines[kind]))
    return {FILES[kind]: len(v) for kind, v in lines.items()}
