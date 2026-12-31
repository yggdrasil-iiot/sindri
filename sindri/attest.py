"""Co-signs a command that Bifrost's edge makes only for a work order.

A line controller proposes the command (Bifrost's command-proposal v3, a DSSE envelope) and puts the work
permit into it, byte for byte as ``permits.jsonl`` holds it. The signature given here says one thing: that
permit is ours and still stands. Whether the command reaches the machine is Bifrost's decision.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_der_private_key

from sindri import approved
from sindri.export import events
from sindri.journal import Journal
from sindri.plant import Plant, Refused, millis, need

PREDICATE = "https://github.com/yggdrasil-iiot/bifrost/attestation/command-proposal/v3"
MEDIA_TYPE = "application/cloudevents+json"


def signing_key(path: Path) -> Ed25519PrivateKey:
    try:
        key = load_der_private_key(base64.b64decode(path.read_text(encoding="ascii").strip(), validate=True), None)
    except (ValueError, TypeError) as e:
        raise approved.ApprovalError(f"{path.name} is not a private key") from e
    if not isinstance(key, Ed25519PrivateKey):
        raise approved.ApprovalError(f"{path.name} is not an Ed25519 key")
    return key


def _seconds(value: str) -> int:
    return millis(value[:-1] + ".000Z")  # the statement gives its window to the second


def attest(plant: Plant, journal: Journal, proposal: bytes, principal: str, key_file: Path, trusted_keys: Path, now: str) -> bytes:
    """The envelope with our signature added. The attestation is on disk before the signature leaves."""
    key = signing_key(key_file)
    try:
        envelope = json.loads(proposal)
        body = base64.b64decode(envelope["payload"], validate=True)
        statement = json.loads(body)
        predicate = statement["predicate"]
        need(envelope["payloadType"] == approved.PAYLOAD_TYPE and statement["predicateType"] == PREDICATE, "not a command that carries a work order")
        need(len(envelope["signatures"]) == 1, "the proposal carries exactly the proposer's signature")
        need(predicate["approvedBy"] == principal, f"the command names {predicate['approvedBy']!r} as co-signer")
        need(predicate["proposedBy"] != principal, "the proposer cannot co-sign")
        need(predicate["streamId"] == plant.approved.stream, "the command is for another stream")
        need(predicate["evidence"] is not None, "the command carries no work permit")
        need(predicate["evidence"]["mediaType"] == MEDIA_TYPE, "the evidence is not a CloudEvent")
        evidence = base64.b64decode(predicate["evidence"]["base64"], validate=True)
        target, process = predicate["target"]["device"], predicate["method"]["joiningProcessId"]
        start, end = _seconds(predicate["validity"]["notBefore"]), _seconds(predicate["validity"]["notAfter"])
        command_id = predicate["cmdId"]
        need(isinstance(command_id, str), "cmdId is a text")
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused(f"cannot read the proposal: {e!r}") from e
    message = f"DSSEv1 {len(approved.PAYLOAD_TYPE)} {approved.PAYLOAD_TYPE} {len(body)} ".encode() + body
    try:
        proposer = approved.signed_by(predicate["proposedBy"], approved.keys(trusted_keys), envelope, message)
    except (approved.ApprovalError, ValueError, KeyError, TypeError) as e:
        raise Refused(f"the proposer's signature: {e}") from e
    need(proposer != key.public_key().public_bytes_raw(), "the proposer signed with our key")

    need(evidence in (event for kind, event in events(journal.entries, plant.approved.stream) if kind == "permit"),
         "the work permit is not one of ours")
    permit = json.loads(evidence)["data"]
    need(permit["equipment"] == target, f"the permit is for {permit['equipment']}")
    need(permit["joiningProcessId"] == process, f"the permit is for {permit['joiningProcessId']}")
    need(start < end and millis(now) < end, "the command has expired")

    digest = hashlib.sha256(body).hexdigest()
    given = plant.attested.get((permit["arrivalEventId"], permit["equipment"]))
    if given is None or given["payloadSha256"] != digest:  # the very same proposal gets the very same signature again
        command = {"commandId": f"attest-{command_id}", "receivedAt": now, "op": "attest-command", "arrivalEventId": permit["arrivalEventId"],
                   "equipment": permit["equipment"], "payloadSha256": digest}
        need(not plant.seen(command), "already recorded")
        records = plant.decide(command)
        journal.append(command, records)
        plant.apply(command, records)
    signature = base64.b64encode(key.sign(message)).decode()
    return json.dumps({**envelope, "signatures": [*envelope["signatures"], {"keyid": principal, "sig": signature}]}).encode()
