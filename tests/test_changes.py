"""Why a tool was changed: options, one decision, and the only definition that decision allows."""

import json

import pytest

from tests.line import STATION, read, sindri

TOOL = STATION + "1:nutrunner1"
OTHER = STATION + "1:nutrunner2"
TAG = "nsu=urn:x;s=Tool.SelectedJoiningProcessId"
CHECK = {"compare": "SUVs before and after revision 2 at the same tool", "records": ["joining results"], "passes": "no more torque below the limit",
         "refuseIf": ["the tool was exchanged in between"]}
SEEN = {"tag": TAG, "from": "TP-17", "to": "TP-10", "after": "2026-11-09T00:00:01.000Z", "until": "2026-11-09T00:00:02.000Z"}


def at(second):
    return f"2026-11-09T00:10:{second:02d}.000Z"


class Line:
    def __init__(self, base):
        self.base, self.second = base, 0

    def give(self, op, **fields):
        self.second += 1
        command = {"commandId": f"{op}-{self.second}", "receivedAt": at(self.second), "op": op, **fields}
        (self.base / "command.jsonl").write_text(json.dumps(command) + "\n", encoding="utf-8")
        return sindri(self.base / "data", "apply", self.base / "command.jsonl")

    def opened(self, **changed):
        return self.give("open-change", **{"changeId": "CR-1", "equipment": TOOL, "question": "SUV bolts loosen", "openedBy": "quality", "evidenceRef": "urn:q:1"} | changed)

    def option(self, name, process="TP-17", **changed):
        return self.give("propose-option", **{"changeId": "CR-1", "option": name, "proposedBy": f"who-{name}", "summary": f"option {name}", "why": "because",
                                              "expected": {"measure": "torque below the limit", "direction": "down"},
                                              "target": process and {"model": "suv", "joiningProcessId": process}} | changed)

    def decided(self, adopted="a", **changed):
        return self.give("decide-change", **{"changeId": "CR-1", "adopted": adopted, "decidedBy": "engineering", "why": "best evidence",
                                             "notAdopted": {"b": "takes a new tool"}, "noOtherOption": None, "check": CHECK} | changed)

    def defined(self, process="TP-17", model="suv", other="TP-10", **more):
        return self.give("define-product", model=model, operations=[{"equipment": TOOL, "joiningProcessId": process}, {"equipment": OTHER, "joiningProcessId": other}], **more)

    def reported(self, name="CR-9", **changed):
        return self.give("report-change", **{"changeId": name, "equipment": TOOL, "reportedBy": "maintenance", "why": None, "evidenceRef": "urn:h:1", "observed": [SEEN]} | changed)

    def exported(self):
        assert sindri(self.base / "data", "export", "--out", self.base / "out") == 0
        return self.base / "out"


@pytest.fixture
def line(tmp_path):
    made = Line(tmp_path)
    assert made.defined("TP-10") == 0
    return made


@pytest.fixture
def decided(line):
    assert [line.opened(), line.option("a"), line.option("b", None), line.decided()] == [0] * 4
    return line


def test_a_definition_carries_the_change_it_was_revised_for(decided):
    assert decided.defined(changeId="CR-1") == 0
    out = decided.exported()
    assert [e["data"]["event"] for e in read(out / "changes.jsonl")] == ["opened", "option-proposed", "option-proposed", "decided"]
    assert [(e["data"]["revision"], e["data"].get("changeId")) for e in read(out / "products.jsonl")] == [(1, None), (2, "CR-1")]
    assert read(out / "changes.jsonl")[1]["data"]["target"] == {"model": "suv", "joiningProcessId": "TP-17", "from": "TP-10"}


def test_without_a_change_there_are_no_new_files(line):
    assert not {"changes.jsonl", "products.jsonl", "orders.jsonl", "attestations.jsonl"} & {p.name for p in line.exported().iterdir()}


def test_every_option_left_out_has_a_reason(line, capsys):
    assert [line.opened(), line.option("a"), line.option("b", None)] == [0] * 3
    assert line.decided(notAdopted={}) == 1
    assert "gives a reason for each of ['b']" in capsys.readouterr().err
    assert line.decided(notAdopted={"b": "costly", "c": "unknown"}) == 1
    assert line.decided() == 0


def test_a_single_option_says_why_there_was_no_other(line):
    assert [line.opened(), line.option("a")] == [0] * 2
    assert line.decided(notAdopted={}) == 1
    assert line.decided(notAdopted={}, noOtherOption="the supplier allows no other program") == 0


def test_an_option_is_not_adopted_by_who_proposed_it(line, capsys):
    assert [line.opened(), line.option("a", proposedBy="engineering"), line.option("b", None)] == [0] * 3
    assert line.decided() == 1
    assert "does not adopt it" in capsys.readouterr().err


@pytest.mark.parametrize("wrong", [{"process": "TP-20"}, {"other": "TP-11"}, {"model": "sedan"}])
def test_a_definition_goes_no_further_than_the_decision(decided, wrong):
    assert decided.defined(**{"changeId": "CR-1"} | wrong) == 1


def test_a_change_is_used_once(decided, capsys):
    assert [decided.defined(changeId="CR-1"), decided.defined("TP-10")] == [0, 0]
    assert decided.defined(changeId="CR-1") == 1
    assert "already revised" in capsys.readouterr().err


def test_a_definition_that_moved_on_is_not_the_one_decided_about(decided, capsys):
    assert decided.defined("TP-12") == 0
    assert decided.defined(changeId="CR-1") == 1
    assert "no longer has TP-10" in capsys.readouterr().err


def test_what_was_not_adopted_revises_nothing(line, capsys):
    assert [line.opened(), line.option("a"), line.option("b", None)] == [0] * 3
    assert line.defined(changeId="CR-1") == 1
    assert line.decided(adopted=None, notAdopted={"a": "no", "b": "no"}, check=None) == 0
    assert line.defined(changeId="CR-1") == 1
    assert capsys.readouterr().err.count("is not adopted") == 2


def test_nothing_is_added_after_the_decision(decided):
    assert decided.option("c") == 1
    assert decided.decided() == 1
    assert decided.opened() == 1


def test_a_change_found_at_the_machine_is_never_adopted(line, capsys):
    assert line.reported() == 0
    assert line.option("a", changeId="CR-9") == 1
    assert line.defined(changeId="CR-9") == 1
    err = capsys.readouterr().err
    assert "nothing to decide" in err and "is not adopted" in err


def test_one_observed_change_has_one_number(line, capsys):
    assert line.reported() == 0
    assert line.reported("CR-10") == 1
    assert "already recorded as CR-9" in capsys.readouterr().err
    assert line.reported("CR-10", observed=[SEEN | {"until": "2027-01-01T00:00:00.000Z"}]) == 1
    assert line.reported("CR-10", equipment=STATION + "9") == 1


def test_an_incident_is_linked_once_to_a_known_change(line):
    linked = {"source": "qms", "incidentId": "i-1", "linkedBy": "quality", "why": "found with it"}
    assert line.give("link-incident", changeId="CR-9", **linked) == 1
    assert line.reported() == 0
    assert line.give("link-incident", changeId="CR-9", **linked) == 0
    assert line.give("link-incident", changeId="CR-9", **linked) == 1
