"""What Bifrost approved for the line: the equipment hierarchy and the two bindings.

Only files are read; no Bifrost code is used. The approval is a DSSE envelope with an in-toto statement
whose subjects are the SHA-256 of every approved file. It must be signed by the proposer and by the
approver, with keys the operator keeps in a separate file.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_der_public_key

PAYLOAD_TYPE = "application/vnd.in-toto+json"
APPROVAL = "https://github.com/yggdrasil-iiot/bifrost/attestation/mapping-approval/v1"
HIERARCHY = "payload/hierarchy/0.json"
OCCUPANCY_BINDING = "payload/data/occupancy-binding-0.json"
INCIDENT_BINDING = "payload/data/incident-binding-0.json"
STATION_LEVEL = "WORKCELL_6"  # ISA-95 equipment level in the hierarchy's vocabulary


class ApprovalError(Exception):
    """The approved files cannot be trusted. Nothing is recorded."""


@dataclass(frozen=True)
class Approved:
    approval_sha256: str
    stream: str
    equipment: frozenset[str]
    stations: frozenset[str]
    line: frozenset[str]  # the stations of the line the stream is named after: cars are scanned there and its tools take orders
    occupancy: dict
    incident: dict


def keys(path: Path) -> dict[str, list]:
    found: dict[str, list] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = json.loads(line)
            found.setdefault(entry["principal"], []).append(load_der_public_key(base64.b64decode(entry["publicKey"])))
    return found


def signed_by(principal: str, trusted: dict[str, list], envelope: dict, message: bytes) -> bytes:
    for key in trusted.get(principal, []):
        for signature in envelope["signatures"]:
            try:
                key.verify(base64.b64decode(signature["sig"]), message)
                return key.public_bytes_raw()
            except InvalidSignature:
                continue
    raise ApprovalError(f"no signature of {principal} verifies")


def _paths(nodes: list[dict]) -> dict[str, dict]:
    """ISA-95 path, from the site down, of every node."""
    by_id = {n["equipmentInstanceId"]: n for n in nodes}
    paths = {}
    for node in nodes:
        names, at = [], node
        while at is not None:
            if at["equipmentInstanceId"] in names:
                raise ApprovalError("the hierarchy has a cycle")
            names.append(at["equipmentInstanceId"])
            parent = at["parentEquipmentInstanceId"]
            at = by_id[parent] if parent is not None else None
        paths[":".join(reversed(names))] = node
    return paths


def load(release: Path, approval: Path, trusted_keys: Path) -> Approved:
    try:
        raw = approval.read_bytes()
        envelope = json.loads(raw)
        body = base64.b64decode(envelope["payload"])
        statement = json.loads(body)
        predicate = statement["predicate"]
        if envelope["payloadType"] != PAYLOAD_TYPE or statement["predicateType"] != APPROVAL:
            raise ApprovalError("not a Bifrost mapping approval")
        message = f"DSSEv1 {len(PAYLOAD_TYPE)} {PAYLOAD_TYPE} {len(body)} ".encode() + body
        trusted = keys(trusted_keys)
        if signed_by(predicate["proposedBy"], trusted, envelope, message) == \
                signed_by(predicate["approvedBy"], trusted, envelope, message):
            raise ApprovalError("one key signed as proposer and as approver")
        digests = {s["name"]: s["digest"]["sha256"] for s in statement["subject"]}

        def approved(name: str) -> dict:
            content = (release / name).read_bytes()
            if hashlib.sha256(content).hexdigest() != digests[name]:
                raise ApprovalError(f"{name} is not the approved file")
            return json.loads(content)

        paths = _paths(approved(HIERARCHY)["nodes"])
        stations = frozenset(p for p, n in paths.items() if n["equipmentLevel"] == STATION_LEVEL)
        return Approved(
            approval_sha256=hashlib.sha256(raw).hexdigest(), stream=predicate["streamId"], equipment=frozenset(paths),
            stations=stations, line=frozenset(p for p in stations if paths[p]["parentEquipmentInstanceId"] == predicate["streamId"]),
            occupancy=approved(OCCUPANCY_BINDING), incident=approved(INCIDENT_BINDING))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ApprovalError(f"cannot read the approved files: {e!r}") from e
