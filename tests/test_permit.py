"""A work permit for the tool a unit stands at, and the one signature it is good for."""

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from sindri.__main__ import main
from sindri.attest import MEDIA_TYPE, PREDICATE
from tests.line import RELEASE, STATION, arguments, read, sindri

TOOL, UNIT = STATION + "1:nutrunner1", "UNIT0000000000001"
KEYS = {who: Ed25519PrivateKey.generate() for who in ("line-controller", "sindri", "stranger")}


def at(second):
    return f"2026-11-09T00:10:{second:02d}.000Z"


@pytest.fixture
def data(tmp_path):
    """The unit has stood in station 1 since second 0; the order names a process for nutrunner 1 alone."""
    trusted = (RELEASE / "trusted-keys.jsonl").read_text(encoding="utf-8").rstrip("\n") + "\n"
    for who, key in KEYS.items():
        (tmp_path / f"{who}.key").write_text(base64.b64encode(key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())).decode())
        if who != "stranger":
            public = base64.b64encode(key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()
            trusted += json.dumps({"principal": who, "publicKey": public}) + "\n"
    (tmp_path / "trusted-keys.jsonl").write_text(trusted, encoding="utf-8")
    assert give(tmp_path, 1, "create-order", orderId="WO-1", unitId=UNIT, operations=[{"equipment": TOOL, "joiningProcessId": "TP-10"}]) == 0
    assert give(tmp_path, 1, "release-order", orderId="WO-1") == 0
    assert give(tmp_path, 1, "arrive", unitId=UNIT, station=STATION + "1", scannedAt=at(0)) == 0
    return tmp_path


def give(base, second, op, **fields):
    command = {"commandId": f"{op}-{second}", "receivedAt": at(second), "op": op, **fields}
    (base / "command.jsonl").write_text(json.dumps(command) + "\n", encoding="utf-8")
    return sindri(base / "data", "apply", base / "command.jsonl")


def permit(base, second=2):
    assert give(base, second, "issue-permit", unitId=UNIT, equipment=TOOL) == 0
    assert sindri(base / "data", "export", "--out", base / "out") == 0
    return (base / "out/permits.jsonl").read_bytes().splitlines()[-1]


def propose(evidence, signer="line-controller", **changed):
    predicate = {"cmdId": "0f0e8f43-6a43-4d0e-9a3a-2b6f1f5f0c11", "streamId": "line2", "target": {"group": "G", "edge": "E", "device": TOOL},
                 "method": {"objectNodeId": "o", "methodNodeId": "m", "joiningProcessId": "TP-10"}, "visitId": "7",
                 "validity": {"notBefore": "2026-11-09T00:10:03Z", "notAfter": "2026-11-09T00:10:33Z"}, "proposedBy": "line-controller",
                 "approvedBy": "sindri", "evidence": evidence and {"mediaType": MEDIA_TYPE, "base64": base64.b64encode(evidence).decode()}} | changed
    body = json.dumps({"_type": "https://in-toto.io/Statement/v1", "subject": [], "predicateType": PREDICATE, "predicate": predicate}).encode()
    return {"payloadType": "application/vnd.in-toto+json", "payload": base64.b64encode(body).decode(),
            "signatures": [{"keyid": "line-controller", "sig": base64.b64encode(KEYS[signer].sign(pae(body))).decode()}]}


def pae(body):
    return b"DSSEv1 28 application/vnd.in-toto+json %d " % len(body) + body


def attest(base, proposal, second=4, who="sindri", key="sindri"):
    (base / "proposal.json").write_text(json.dumps(proposal), encoding="utf-8")
    argv = arguments(base / "data", "attest", base / "proposal.json", "--as", who, "--key", base / f"{key}.key", "--at", at(second), "--out", base / "signed.json")
    argv[argv.index("--trusted-keys") + 1] = str(base / "trusted-keys.jsonl")
    return main(argv)


def test_the_permit_is_the_event_bifrost_reads(data):
    event = json.loads(permit(data))
    assert event == {"specversion": "1.0", "id": "00000004-1", "source": "urn:sindri:line2", "type": "sindri.work-permit.recorded", "time": at(2),
                     "knownat": at(2), "dataschema": "urn:bifrost:schema:work-permit:1.0.0", "datacontenttype": "application/json",
                     "data": {"orderId": "WO-1", "unitId": UNIT, "equipment": TOOL, "joiningProcessId": "TP-10", "arrivalEventId": "mes-line2-00000001"}}


def test_a_permit_needs_an_operation_and_the_unit_at_the_tool(data, capsys):
    for second, unit, tool, why in ((2, UNIT, STATION + "1:nutrunner2", "has no operation"), (3, "UNIT0000000000009", TOOL, "has no order")):
        assert give(data, second, "issue-permit", unitId=unit, equipment=tool) == 1
        assert why in capsys.readouterr().err
    permit(data, 4)
    assert give(data, 5, "issue-permit", unitId=UNIT, equipment=TOOL) == 1
    assert "already has a permit" in capsys.readouterr().err
    assert give(data, 6, "depart", unitId=UNIT, station=STATION + "1", scannedAt=at(6)) == 0
    assert give(data, 7, "issue-permit", unitId=UNIT, equipment=TOOL) == 1
    assert "is not at" in capsys.readouterr().err


def test_the_signature_covers_the_same_bytes_and_is_given_once(data, capsys):
    proposal = propose(permit(data))
    assert attest(data, proposal) == 0
    signed = json.loads((data / "signed.json").read_bytes())
    assert signed["payload"] == proposal["payload"] and signed["signatures"][0] == proposal["signatures"][0]
    body = base64.b64decode(signed["payload"])
    assert signed["signatures"][1]["keyid"] == "sindri"
    KEYS["sindri"].public_key().verify(base64.b64decode(signed["signatures"][1]["sig"]), pae(body))
    last = read(data / "data/journal.jsonl")[-1]
    assert last["records"] == [{"type": "attestation", "data": {"arrivalEventId": "mes-line2-00000001", "equipment": TOOL,
                                                                "payloadSha256": hashlib.sha256(body).hexdigest()}}]
    before = (data / "data/journal.jsonl").read_bytes()
    assert attest(data, proposal, second=9) == 0, "a retry gets the same signature"
    assert json.loads((data / "signed.json").read_bytes()) == signed and (data / "data/journal.jsonl").read_bytes() == before
    again = propose(permit_line(data), cmdId="0f0e8f43-6a43-4d0e-9a3a-2b6f1f5f0c12")
    assert attest(data, again, second=10) == 1
    assert "another command was co-signed" in capsys.readouterr().err


def permit_line(base):
    return (base / "out/permits.jsonl").read_bytes().splitlines()[-1]


def test_what_is_never_signed(data, capsys):
    ours = permit(data)
    window = {"notBefore": "2026-11-09T00:10:01Z", "notAfter": "2026-11-09T00:10:04Z"}
    cases = [
        (propose(None), {}, "carries no work permit"),
        (propose(ours.replace(b"TP-10", b"TP-17"), method={"joiningProcessId": "TP-17"}), {}, "not one of ours"),
        (propose(ours + b" "), {}, "not one of ours"),
        (propose(ours, method={"joiningProcessId": "TP-17"}), {}, "the permit is for TP-10"),
        (propose(ours, target={"device": STATION + "1:nutrunner2"}), {}, "the permit is for " + TOOL),
        (propose(ours, validity=window), {}, "has expired"),
        (propose(ours, streamId="line3"), {}, "another stream"),
        (propose(ours, approvedBy="operator"), {}, "as co-signer"),
        (propose(ours, signer="stranger"), {}, "the proposer's signature"),
        (propose(ours, signer="sindri", proposedBy="sindri"), {}, "cannot co-sign"),
        (propose(ours), {"key": "line-controller"}, "signed with our key"),
        ({**propose(ours), "signatures": []}, {}, "exactly the proposer's signature"),
        ({**propose(ours), "payload": "e30="}, {}, "cannot read the proposal"),
    ]
    before = (data / "data/journal.jsonl").read_bytes()
    for proposal, how, why in cases:
        capsys.readouterr()
        assert attest(data, proposal, **how) == 1, why
        assert why in capsys.readouterr().err
    assert not (data / "signed.json").exists() and (data / "data/journal.jsonl").read_bytes() == before
    assert attest(data, propose(ours)) == 0, "the refusals left the permit unused"


def test_not_signed_once_the_unit_has_left(data, capsys):
    ours = permit(data)
    assert give(data, 3, "depart", unitId=UNIT, station=STATION + "1", scannedAt=at(3)) == 0
    assert attest(data, propose(ours)) == 1
    assert "has left" in capsys.readouterr().err
