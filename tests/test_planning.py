"""What was weighed before there is a plant, and the signed end of a journal."""

import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from sindri.planning import main
from tests.line import read, sindri

TOOL = "new-site:line1:station1:nutrunner1"
CHECK = {"compare": "acceptance of the virtual and the installed machine", "records": ["counter before and after five runs"], "passes": "five more", "refuseIf": ["a run nobody saw"]}


class Site:
    def __init__(self, base):
        self.base, self.data, self.second = base, base / "planning", 0

    def run(self, *verb, site="new-site"):
        return main(["--data", str(self.data), "--site", site, *map(str, verb)])

    def give(self, op, **fields):
        self.second += 1
        command = {"commandId": f"{op}-{self.second}", "receivedAt": f"2026-12-31T00:00:{self.second:02d}.000Z", "op": op, **fields}
        (self.base / "command.jsonl").write_text(json.dumps(command) + "\n", encoding="utf-8")
        return self.run("apply", self.base / "command.jsonl")

    def opened(self, name="NB-1", **more):
        return self.give("open-change", **{"changeId": name, "equipment": TOOL, "question": "does the tool count its runs", "openedBy": "quality", "evidenceRef": "urn:q:1"} | more)

    def option(self, option, name="NB-1", **more):
        return self.give("propose-option", **{"changeId": name, "option": option, "proposedBy": f"who-{option}", "summary": f"option {option}", "why": "because",
                                              "expected": {"measure": "cars held after a failed check", "direction": "down"}} | more)

    def decided(self, adopted="count", name="NB-1", others=("without",), **more):
        return self.give("decide-change", **{"changeId": name, "adopted": adopted, "decidedBy": "owner", "why": "a missed run shows", "notAdopted": {o: "too little" for o in others},
                                             "noOtherOption": None, "check": CHECK} | more)

    def key(self, name):
        key = Ed25519PrivateKey.generate()
        (self.base / f"{name}.key").write_text(base64.b64encode(key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())).decode(), encoding="ascii")
        with open(self.base / "keys.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"principal": name, "publicKey": base64.b64encode(key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()}) + "\n")

    def signed(self, name="keeper", out="head.json"):
        assert self.run("sign-head", "--as", name, "--key", self.base / f"{name}.key", "--at", "2026-12-31T01:00:00.000Z", "--out", self.base / out) == 0

    def checked(self, head="head.json", by="keeper", **more):
        return self.run("check-head", self.base / head, "--signed-by", by, "--head-keys", self.base / "keys.jsonl", **more)


@pytest.fixture
def site(tmp_path):
    return Site(tmp_path)


@pytest.fixture
def decided(site):
    assert [site.opened(), site.option("count"), site.option("without"), site.decided()] == [0] * 4
    return site


def test_a_decision_is_recorded_before_any_release_exists(decided, capsys):
    assert decided.run("why", "NB-1") == 0
    told = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert told["stands"] and told["followedBy"] is None
    assert [o["option"] for o in told["history"][0]["options"]] == ["count", "without"]
    assert told["history"][0]["decision"]["notAdopted"] == {"without": "too little"}
    assert decided.run("export", "--out", decided.base / "out") == 0
    events = read(decided.base / "out/changes.jsonl")
    assert [e["data"]["event"] for e in events] == ["opened", "option-proposed", "option-proposed", "decided"]
    assert {(e["source"], e["dataschema"]) for e in events} == {("urn:sindri:planning:new-site", "urn:sindri:schema:change:1.1.0")}


def test_a_decision_is_taken_up_again_by_a_question_that_follows_it(decided, capsys):
    assert decided.option("late") == 1  # decided means decided
    assert decided.opened("NB-2", follows="NB-1") == 0
    assert decided.opened("NB-3", follows="NB-1") == 1  # one question at a time
    capsys.readouterr()
    decided.run("why", "NB-1")
    assert json.loads(capsys.readouterr().out)["stands"]  # until the later one is decided
    assert [decided.option("count", "NB-2"), decided.option("without", "NB-2"), decided.decided("without", "NB-2", ("count",))] == [0] * 3
    capsys.readouterr()
    decided.run("why", "NB-1")
    assert not json.loads(capsys.readouterr().out)["stands"]
    decided.run("why", "NB-2")
    told = json.loads(capsys.readouterr().out)
    assert told["stands"] and [h["question"]["changeId"] for h in told["history"]] == ["NB-2", "NB-1"]


@pytest.mark.parametrize("fields", [{"follows": "NB-9"}, {"follows": "NB-1"}, {"follows": None}, {"equipment": "New Site"}, {"target": None}])
def test_a_question_that_cannot_be_opened(site, fields):
    assert site.opened() == 0  # open, so nothing can follow it yet
    assert site.opened("NB-2", **fields) == 1


def test_only_decisions_belong_here(site):
    assert site.opened() == 0
    assert site.give("define-product", model="suv", operations=[]) == 1
    assert site.option("count", target={"model": "suv", "joiningProcessId": "TP-1"}) == 1
    assert site.option("count") == 0
    assert site.decided(others=(), noOtherOption=None) == 1


def test_a_journal_belongs_to_one_site_and_one_program(decided):
    assert decided.run("export", "--out", decided.base / "out", site="other-site") == 2
    assert sindri(decided.data, "export", "--out", decided.base / "out") == 2


def test_a_head_outlives_what_is_added_and_nothing_else(decided, capsys):
    decided.key("keeper")
    decided.signed()
    journal = decided.data / "journal.jsonl"
    whole = journal.read_bytes()
    assert decided.checked() == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"signedBy": "keeper", "signedAt": "2026-12-31T01:00:00.000Z", "lines": 5, "since": 0}
    assert decided.opened("NB-2") == 0
    capsys.readouterr()
    assert decided.checked() == 0 and json.loads(capsys.readouterr().out)["since"] == 1
    journal.write_bytes(b"".join(whole.splitlines(keepends=True)[:-1]))  # the chain alone does not see this
    assert decided.run("export", "--out", decided.base / "out") == 0
    assert decided.checked() == 1 and "lost lines" in capsys.readouterr().err


def test_a_history_written_anew_is_not_the_signed_one(decided, capsys):
    decided.key("keeper")
    decided.signed()
    other = Site(decided.base / "other")
    other.base.mkdir()
    assert [other.opened(), other.option("count"), other.option("without"), other.decided(why="something else"), other.opened("NB-2")] == [0] * 5
    (decided.data / "journal.jsonl").write_bytes((other.data / "journal.jsonl").read_bytes())
    assert decided.checked() == 1 and "not the ones that were signed" in capsys.readouterr().err


def test_whose_head_it_is(decided, capsys):
    for name in ("keeper", "stranger"):
        decided.key(name)
    decided.signed("stranger")
    assert decided.checked() == 1
    envelope = json.loads((decided.base / "head.json").read_bytes())
    envelope["signatures"][0]["keyid"] = "keeper"  # the key decides, not the name written next to the signature
    (decided.base / "head.json").write_text(json.dumps(envelope), encoding="utf-8")
    assert decided.checked() == 1
    decided.signed()
    envelope = json.loads((decided.base / "head.json").read_bytes())
    statement = json.loads(base64.b64decode(envelope["payload"]))
    statement["predicate"]["lines"] = 1
    (decided.base / "head.json").write_text(json.dumps({**envelope, "payload": base64.b64encode(json.dumps(statement).encode()).decode()}), encoding="utf-8")
    assert decided.checked() == 1
    (decided.base / "head.json").write_text("{}", encoding="utf-8")
    assert decided.checked() == 1


def test_a_head_of_another_journal(decided, tmp_path):
    decided.key("keeper")
    other = Site(tmp_path / "other")
    other.base.mkdir()
    assert main(["--data", str(other.data), "--site", "other-site", "sign-head", "--as", "keeper", "--key", str(decided.base / "keeper.key"), "--out", str(decided.base / "head.json")]) == 0
    assert decided.checked() == 1


def test_the_running_plant_signs_its_journal_too(tmp_path, capsys):
    site = Site(tmp_path)
    site.key("keeper")
    data = tmp_path / "data"
    assert sindri(data, "sign-head", "--as", "keeper", "--key", tmp_path / "keeper.key", "--out", tmp_path / "head.json") == 0
    capsys.readouterr()
    assert sindri(data, "check-head", tmp_path / "head.json", "--signed-by", "keeper", "--head-keys", tmp_path / "keys.jsonl") == 0
    assert json.loads(capsys.readouterr().out)["lines"] == 1
