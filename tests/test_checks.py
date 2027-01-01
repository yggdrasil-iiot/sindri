"""Checks of a tool, what it had counted then, and the two checks a failed one lies between."""

import json

import pytest

from sindri import export
from sindri.plant import Plant, Refused
from tests.line import STATION, read, rules, sindri
from tests.test_shops import at, unit

TOOL, OTHER = STATION + "1:nutrunner1", STATION + "1:nutrunner2"
SOURCE = "qms"


RULES = rules()


def reading(second, uri="urn:tool:A", serial="S-1", maker="ACME", model="N-50", unread=(), source="urn:m:1", **more):
    """second: when the server was read, None if that is not known. unread: names and why they were not kept."""
    identity = {"productInstanceUri": uri, "serialNumber": serial, "manufacturer": maker and {"text": maker, "locale": "en"}, "model": model and {"text": model, "locale": None}}
    return {"observedAt": None if second is None else at(second), "source": source, "identity": identity | dict.fromkeys(dict(unread)), "unread": dict(unread)} | more


class Line:
    def __init__(self, base):
        self.base, self.now, self.plant, self.entries = base, 0, Plant(RULES), []

    def give(self, op, **fields):
        """0 if it was recorded, 1 if it was refused, as the command line says it."""
        self.now += 1
        command = {"commandId": f"c-{self.now}", "receivedAt": at(3000 + self.now), "op": op, **fields}
        try:
            records = self.plant.decide(command)
        except Refused:
            return 1
        self.plant.apply(command, records)
        self.entries.append({"command": command, "records": records})
        return 0

    def check(self, second, good=True, cycles=0, equipment=TOOL, asset="NR-0117", **changed):
        """Ends five seconds after it began, and the same component counts at each. reading=None leaves the reading out. Returns the id of its event."""
        counter = cycles if cycles is None else {"operationCycles": cycles, "readAt": at(second - 1), "quality": "good", "source": "urn:m:1"}
        given = {"happenedAt": at(second + 5), "startedAt": at(second), "equipment": equipment, "asset": asset, "gauge": "TG-3", "procedure": "TC-12.2", "counter": counter,
                 "results": [{"characteristic": "torque", "value": 45.0 if good else 39.0, "uom": "NU", "min": 42, "max": 48}], "reading": reading(second - 1)} | changed
        if given["reading"] is None:
            del given["reading"]
        if self.give("check-tool", **given):
            return None
        return self.exported("genealogy")[-1]["data"]["eventID"]

    def incident(self, start, end, **changed):
        return self.give("report-incident", **{"incidentId": "i", "source": SOURCE, "equipment": TOOL, "kind": "tool-check-failed", "detectedAt": at(end), "suspectFrom": at(start),
                                               "suspectTo": at(end), "evidenceRef": "urn:x"} | changed)

    def link(self, failed, **changed):
        return self.give("link-check", **{"source": SOURCE, "incidentId": "i", "revision": 1, "failedCheck": failed, "linkedBy": "quality", "why": "the check that found it"} | changed)

    def exported(self, name):
        export.export(self.entries, "line2", self.base / "out")
        return read(self.base / f"out/{name}.jsonl")

    def checks(self):
        return self.plant.between_checks("i")


@pytest.fixture
def line(tmp_path):
    return Line(tmp_path)


@pytest.fixture
def linked(line):
    line.good = line.check(100, cycles=20)
    line.bad = line.check(500, good=False, cycles=27)
    assert [line.incident(100, 505), line.link(line.bad)] == [0, 0]
    return line


def test_a_good_check_is_recorded_too(line):
    line.check(100, cycles=20, reading=None)
    event, = line.exported("genealogy")
    assert event["dataschema"] == "urn:sindri:schema:genealogy:1.7.0"
    assert (event["data"]["epcList"], event["data"]["bizStep"], event["data"]["disposition"]) == (["urn:sindri:asset:NR-0117"], "inspecting", "conformant")
    assert event["data"]["sindri:counter"]["operationCycles"] == 20
    assert not (line.base / "out/incident-checks.jsonl").exists()


def test_the_count_between_the_two_checks(linked):
    assert linked.checks() == {"revision": 1, "linked": True, "failedCheck": linked.bad, "passedCheck": linked.good, "operationCycles": 7,
                               "unverifiedCycles": None, "contradictions": [], "notes": []}
    link, = linked.exported("incident-checks")
    assert (link["dataschema"], link["type"]) == ("urn:sindri:schema:incident-check:1.0.0", "sindri.incident-check.recorded")
    assert (link["data"]["failedCheck"], link["data"]["passedCheck"], link["data"]["linkedBy"]) == (linked.bad, linked.good, "quality")


def test_a_failed_check_in_between_is_not_the_last_good_one(line):
    good, _, bad = line.check(100, cycles=1), line.check(300, good=False, cycles=5), line.check(500, good=False, cycles=9)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert (line.checks()["passedCheck"], line.checks()["operationCycles"]) == (good, 8)


@pytest.mark.parametrize("between", [{"asset": "NR-0200"}, {"equipment": OTHER}])
def test_an_exchanged_tool_has_no_good_check_before(line, between):
    line.check(100, cycles=1)
    line.check(300, cycles=2, **between)
    bad = line.check(500, good=False, cycles=9)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    said = line.checks()
    assert (said["passedCheck"], said["operationCycles"], said["why"]) == (None, None, "no good check of this tool is known before it")


def test_a_check_of_another_tool_elsewhere_changes_nothing(line):
    line.check(100, cycles=1)
    line.check(300, cycles=2, equipment=OTHER, asset="NR-0200")
    bad = line.check(500, good=False, cycles=9)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert line.checks()["operationCycles"] == 8


def test_a_withdrawn_check_ends_the_link(linked):
    assert linked.give("withdraw-check", eventId=linked.good, withdrawnBy="gauge-lab", why="the gauge was off") == 0
    assert linked.checks() == {"revision": 1, "linked": False, "why": "another check is the last good one now"}
    declared = linked.exported("genealogy")[-1]["data"]
    assert (declared["eventID"], declared["errorDeclaration"]["reason"], declared["sindri:withdrawn"]) == (linked.good, "incorrect_data", {"by": "gauge-lab", "why": "the gauge was off"})
    assert linked.link(linked.bad) == 0
    assert linked.checks()["passedCheck"] is None
    assert linked.give("withdraw-check", eventId=linked.good, withdrawnBy="gauge-lab", why="again") == 1
    assert linked.give("withdraw-check", eventId=linked.bad, withdrawnBy="gauge-lab", why="the gauge was off") == 0
    assert linked.checks()["why"] == "the failed check is withdrawn"
    assert linked.link(linked.bad) == 1


def test_a_check_that_is_recorded_late_ends_the_link(linked):
    late = linked.check(300, cycles=24)
    assert linked.checks()["linked"] is False
    assert linked.link(linked.bad) == 0
    assert (linked.checks()["passedCheck"], linked.checks()["operationCycles"]) == (late, 3)


def test_a_revision_ends_the_link(linked):
    assert linked.give("revise-incident", incidentId="i", suspectFrom=at(50), suspectTo=at(505)) == 0
    assert linked.checks()["why"] == "it was made for revision 1, and the incident is at 2"
    assert linked.link(linked.bad) == 1
    assert linked.link(linked.bad, revision=2) == 0
    assert linked.checks()["operationCycles"] == 7
    assert linked.give("withdraw-incident", incidentId="i") == 0
    assert linked.checks()["why"] == "the incident is withdrawn"


def test_what_contradicts_the_incident_is_said(line):
    line.check(100, cycles=9)
    bad = line.check(500, good=False, cycles=4)
    assert [line.incident(200, 505), line.link(bad)] == [0, 0]
    said = line.checks()
    assert said["operationCycles"] is None and said["contradictions"] == [
        f"the incident is suspect from {at(200)}, and the last good check ended at {at(105)}", f"the count went back: 9 at {line.exported('genealogy')[0]['data']['eventID']}, then 4 at {bad}"]


@pytest.mark.parametrize("counter", [None, {"operationCycles": 9, "readAt": at(499), "quality": "bad", "source": "urn:m:1"}])
def test_a_count_that_was_not_read_is_no_count(line, counter):
    line.check(100, cycles=1)
    bad = line.check(500, good=False, counter=counter)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert (line.checks()["operationCycles"], line.checks()["why"]) == (
        None, "there are not two good counts: " + (f"{bad} has a count of bad quality" if counter else f"no count was read at {bad}"))


@pytest.mark.parametrize("wrong", [
    {"asset": "NR 1"}, {"gauge": ""}, {"equipment": STATION + "9"}, {"startedAt": at(105)}, {"results": []}, {"happenedAt": at(3599)},
    {"results": [{"characteristic": "torque", "value": 45, "uom": "NU"}]}, {"results": [{"characteristic": "torque", "passed": True, "min": 1}]},
    {"results": [{"characteristic": "torque", "passed": True}] * 2}, {"results": [{"characteristic": "torque", "value": 45, "uom": "NU", "min": 48, "max": 42}]},
    {"counter": {"operationCycles": -1, "readAt": at(1), "quality": "good", "source": "x"}}, {"counter": {"operationCycles": 1, "readAt": at(3599), "quality": "good", "source": "x"}},
    {"counter": {"operationCycles": True, "readAt": at(1), "quality": "good", "source": "x"}}, {"counter": {"operationCycles": 1, "readAt": at(1), "quality": "fine", "source": "x"}},
    {"counter": {"operationCycles": 1, "readAt": at(1), "quality": "good", "source": "x", "sequenceNumber": "7"}}])
def test_a_check_is_refused(line, wrong):
    assert line.check(100, **wrong) is None


@pytest.mark.parametrize("wrong", [{"revision": 2}, {"revision": True}, {"source": "mes"}, {"incidentId": "j"}, {"failedCheck": "urn:sindri:event:line2:00000001"}, {"linkedBy": ""}, {}])
def test_a_link_is_refused(linked, wrong):
    """The last one is the link there is already."""
    assert linked.link(linked.bad, **wrong) == 1


@pytest.mark.parametrize("changed", [{"kind": "gauge-drift"}, {"equipment": OTHER}])
def test_the_incident_is_about_this_check(line, changed):
    bad = line.check(500, good=False)
    assert [line.incident(100, 505, **changed), line.link(bad)] == [0, 1]


def test_checks_let_no_car_go(line):
    """The incident holds the same cars, whatever the counts say."""
    for n, second in ((1, 150), (2, 300)):
        assert [line.give("create-order", orderId=f"WO-{n}", unitId=unit(n)), line.give("release-order", orderId=f"WO-{n}")] == [0, 0]
        assert line.give("arrive", unitId=unit(n), station=STATION + "1", scannedAt=at(second)) == 0
        assert line.give("depart", unitId=unit(n), station=STATION + "1", scannedAt=at(second + 60)) == 0
    assert line.incident(100, 505) == 0
    before = line.plant.hold("i")
    line.check(100, cycles=20)
    assert line.link(line.check(500, good=False, cycles=20)) == 0
    assert line.checks()["operationCycles"] == 0
    assert line.plant.hold("i") == before and before["units"] == [unit(1), unit(2)]


def test_the_command_line_says_the_same(linked, capsys):
    (linked.base / "all.jsonl").write_text("".join(json.dumps(e["command"]) + "\n" for e in linked.entries), encoding="utf-8")
    assert sindri(linked.base / "data", "apply", linked.base / "all.jsonl") == 0
    capsys.readouterr()
    assert sindri(linked.base / "data", "checks", "i") == 0
    assert json.loads(capsys.readouterr().out) == {"incident": "i", **linked.checks()}
    assert sindri(linked.base / "data", "checks", "j") == 1


def test_the_export_of_a_check_needs_the_newer_version_only_there():
    assert export._schema("genealogy", {"type": "ObjectEvent", "bizStep": "inspecting"}).endswith("1.4.0")
