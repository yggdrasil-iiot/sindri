"""Where a journal ends, signed. Each line of the journal holds the hash of the line before it, so nothing in it can be changed
unnoticed; only a signed head that somebody else keeps says that nothing is missing from its end.

A head is an in-toto Statement in a DSSE envelope about the first lines of ``journal.jsonl``. Whoever holds one can tell later that
those lines are still there as they were, whatever was added since.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from argparse import Namespace
from pathlib import Path

from sindri import approved
from sindri.attest import signing_key
from sindri.journal import encode, replace_file
from sindri.plant import Refused, millis, need, stamp

STATEMENT = "https://in-toto.io/Statement/v1"
PREDICATE = "https://github.com/yggdrasil-iiot/sindri/attestation/journal-head/v1"
VERBS = ("sign-head", "check-head")
_NAME = "journal.jsonl"


def _message(body: bytes) -> bytes:
    return f"DSSEv1 {len(approved.PAYLOAD_TYPE)} {approved.PAYLOAD_TYPE} {len(body)} ".encode() + body


def sign(folder: Path, principal: str, key_file: Path, now: str) -> bytes:
    """The head of the journal as it is now. The caller holds the journal open, so its last line is whole."""
    lines = (folder / _NAME).read_bytes()
    body = encode({"_type": STATEMENT, "subject": [{"name": _NAME, "digest": {"sha256": hashlib.sha256(lines).hexdigest()}}], "predicateType": PREDICATE,
                   "predicate": {"journal": json.loads(lines[:lines.index(b"\n")])["header"], "lines": lines.count(b"\n"), "bytes": len(lines),
                                 "signedAt": now, "signedBy": principal}})
    signature = signing_key(key_file).sign(_message(body))
    return encode({"payloadType": approved.PAYLOAD_TYPE, "payload": base64.b64encode(body).decode(),
                   "signatures": [{"keyid": principal, "sig": base64.b64encode(signature).decode()}]}) + b"\n"


def check(folder: Path, head: bytes, principal: str, trusted_keys: Path) -> dict:
    """What the head vouches for, or the reason why this journal is not the one it was signed for."""
    try:
        envelope = json.loads(head)
        need(envelope["payloadType"] == approved.PAYLOAD_TYPE and len(envelope["signatures"]) == 1, "not a journal head")
        body = base64.b64decode(envelope["payload"], validate=True)
        approved.signed_by(principal, approved.keys(trusted_keys), envelope, _message(body))
        statement = json.loads(body)
        need(statement["_type"] == STATEMENT and statement["predicateType"] == PREDICATE, "not a journal head")
        subject, = statement["subject"]
        said, digest = statement["predicate"], subject["digest"]["sha256"]
        need(subject["name"] == _NAME and said["signedBy"] == principal and type(said["bytes"]) is int and said["bytes"] > 0, "not a journal head")
    except (approved.ApprovalError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused(f"the head cannot be used: {e}") from e
    lines = (folder / _NAME).read_bytes()
    need(json.loads(lines[:lines.index(b"\n")])["header"] == said["journal"], "the head belongs to another journal")
    present = lines.count(b"\n")
    need(len(lines) >= said["bytes"], f"the journal lost lines: the head names {said['lines']}, there are {present}")
    need(hashlib.sha256(lines[:said["bytes"]]).hexdigest() == digest, f"the first {said['lines']} lines are not the ones that were signed")
    return {"signedBy": principal, "signedAt": said["signedAt"], "lines": said["lines"], "since": present - said["lines"]}


def add_verbs(verbs) -> None:
    verb = verbs.add_parser("sign-head", help="sign where the journal ends; give the file to somebody else")
    verb.add_argument("--as", dest="principal", required=True, help="the name our key is registered under")
    verb.add_argument("--key", type=Path, required=True, help="our Ed25519 private key, PKCS#8 in Base64")
    verb.add_argument("--at", help="now if left out")
    verb.add_argument("--out", type=Path, required=True)
    verb = verbs.add_parser("check-head", help="are the lines a head was signed for still there")
    verb.add_argument("head", type=Path)
    verb.add_argument("--signed-by", required=True)
    verb.add_argument("--head-keys", type=Path, required=True, help="public keys the reader trusts")


def run(args: Namespace) -> None:
    if args.verb == "check-head":
        print(json.dumps(check(args.data, args.head.read_bytes(), args.signed_by, args.head_keys)))
        return
    now = args.at or stamp(time.time_ns() // 1_000_000)
    millis(now)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    replace_file(args.out, sign(args.data, args.principal, args.key, now))
