"""Every command the system must refuse, and what a correction records."""

import pytest

from sindri.plant import Plant, Refused
from tests.line import STATION, rules, sindri

REPORT = {"incidentId": "inc", "source": "qms", "equipment": STATION + "1:nutrunner1", "kind": "gauge-drift", "detectedAt": "2026-11-09T00:08:20.000Z",
          "suspectFrom": "2026-11-09T00:06:40.000Z", "suspectTo": None, "evidenceRef": "urn:e"}
A, B, C = (f"UNIT{n:013d}" for n in (1, 2, 3))
RULES = rules()


def at(seconds):
    return f"2026-11-09T00:{seconds // 60:02d}:{seconds % 60:02d}.000Z"


class Line:
    """A plant with commands given one after another, one second apart."""

    def __init__(self):
        self.plant, self.count = Plant(RULES), 0

    def command(self, op, **fields):
        self.count += 1
        return {"commandId": f"c{self.count}", "receivedAt": at(600 + self.count), "op": op, **fields}

    def do(self, op, **fields):
        command = self.command(op, **fields)
        assert not self.plant.seen(command)
        records = self.plant.decide(command)
        self.plant.apply(command, records)
        return [r["data"] for r in records]

    def order(self, unit, release=True):
        self.do("create-order", orderId="WO-" + unit[-1], unitId=unit)
        if release:
            self.do("release-order", orderId="WO-" + unit[-1])



@pytest.fixture
def line():
    """Unit A was in station 1 from 100 to 200 and is in station 2 since 300; B is ready, C has no released order."""
    line = Line()
    line.order(A)
    line.order(B)
    line.order(C, release=False)
    line.do("arrive", unitId=A, station=STATION + "1", scannedAt=at(100))
    line.do("depart", unitId=A, station=STATION + "1", scannedAt=at(200))
    line.do("arrive", unitId=A, station=STATION + "2", scannedAt=at(300))
    return line


def scan(op, unit, station, seconds):
    return op, {"unitId": unit, "station": STATION + station, "scannedAt": at(seconds)}


@pytest.mark.parametrize("command, why", [
    (scan("arrive", B, "9", 400), "not an approved station"),
    (scan("arrive", B, "1:nutrunner1", 400), "not an approved station"),
    (scan("depart", B, "1", 400), "did not arrive"),
    (scan("depart", A, "1", 400), "did not arrive"),
    (scan("arrive", "UNIT0000000000009", "1", 400), "has no order"),
    (scan("arrive", C, "1", 400), "NotAllowedToStart"),
    (scan("arrive", A, "3", 400), "still in a station"),
    (scan("arrive", B, "2", 400), "is occupied"),
    (scan("arrive", B, "1", 150), "before an earlier visit ended"),
    (scan("arrive", B, "1", 3000), "scanned after it was received"),
    (scan("depart", A, "2", 300), "after its arrival"),
    (scan("depart", A, "2", 3000), "in the future"),
    (("arrive", {"unitId": B, "station": STATION + "1", "scannedAt": "2026-11-09T00:05:00Z"}), "not a UTC time"),
    (("arrive", {"unitId": B, "station": STATION + "1", "scannedAt": "2026-13-09T00:05:00.000Z"}), "no such time"),
    (("arrive", {"unitId": B, "station": STATION + "1"}), "takes exactly"),
    (("arrive", {"unitId": B, "station": STATION + "1", "scannedAt": at(400), "visitSeq": 7}), "takes exactly"),
    (("teleport", {}), "unknown op"),
    (("create-order", {"orderId": "WO-1", "unitId": "UNIT0000000000009"}), "order WO-1 exists"),
    (("create-order", {"orderId": "WO-9", "unitId": A}), "already has an order"),
    (("create-order", {"orderId": "WO-9", "unitId": "car 9"}), "not a unit id"),
    (("release-order", {"orderId": "WO-9"}), "no order"),
    (("release-order", {"orderId": "WO-1"}), "is Running"),
    (("end-order", {"orderId": "WO-2"}), "is AllowedToStart"),
    (("end-order", {"orderId": "WO-1"}), "still in a station"),
    (("correct-departure", {"eventId": "mes-line2-00000001", "scannedAt": at(220)}), "not a valid departure"),
    (("correct-departure", {"eventId": "mes-line2-00000002", "scannedAt": at(320)}), "in the next visit"),
    (("correct-departure", {"eventId": "mes-line2-00000002", "scannedAt": at(90)}), "after its arrival"),
    (("correct-departure", {"eventId": "mes-line2-00000002", "scannedAt": at(200)}), "the recorded one"),
])
def test_refused(line, command, why):
    op, fields = command
    refused(line, line.command(op, **fields), why)


def refused(line, command, why):
    before = repr(vars(line.plant)), repr(vars(line.plant.genealogy))
    with pytest.raises(Refused, match=why):
        line.plant.decide(command)
    assert (repr(vars(line.plant)), repr(vars(line.plant.genealogy))) == before, "a refused command changes nothing"


@pytest.mark.parametrize("changed, why", [
    ({"equipment": STATION + "1:nutrunner9"}, "not in the approved hierarchy"),
    ({"equipment": "synthetic-site:line2"}, "not in a station"),
    ({"kind": "paint-run"}, "not approved for this line"),
    ({"suspectTo": at(400)}, "interval is empty"),
    ({"suspectFrom": at(3000)}, "in the future"),
    ({"detectedAt": at(3000)}, "detected after"),
    ({"evidenceRef": ""}, "evidenceRef"),
    ({"incidentId": "known"}, "exists"),
])
def test_refused_report(line, changed, why):
    line.do("report-incident", **REPORT | {"incidentId": "known"})
    refused(line, line.command("report-incident", **REPORT | changed), why)


def test_incident_revisions_follow_each_other(line):
    line.do("report-incident", **REPORT)
    for op, fields, why in [("revise-incident", {"incidentId": "other", "suspectFrom": at(1), "suspectTo": None}, "no incident"),
                            ("revise-incident", {"incidentId": "inc", "suspectFrom": at(400), "suspectTo": None}, "changes nothing")]:
        refused(line, line.command(op, **fields), why)
    revised, = line.do("revise-incident", incidentId="inc", suspectFrom=at(400), suspectTo=at(450))
    assert (revised["revision"], revised["status"]) == (2, "closed")
    withdrawn, = line.do("withdraw-incident", incidentId="inc")
    assert withdrawn == {**revised, "revision": 3, "status": "withdrawn", "revisionEventTime": withdrawn["revisionEventTime"]}
    refused(line, line.command("revise-incident", incidentId="inc", suspectFrom=at(1), suspectTo=None), "is withdrawn")


def operation(tool, process="TP-10"):
    return {"equipment": STATION + tool, "joiningProcessId": process}


def test_an_order_keeps_its_operations_through_every_state(line):
    wanted = [operation("1:nutrunner1"), operation("1:nutrunner2", "TP-20")]
    unit = "UNIT0000000000009"
    created, = line.do("create-order", orderId="WO-9", unitId=unit, operations=wanted)
    released, = line.do("release-order", orderId="WO-9")
    running, _ = line.do("arrive", unitId=unit, station=STATION + "1", scannedAt=at(500))
    line.do("depart", unitId=unit, station=STATION + "1", scannedAt=at(550))
    ended, = line.do("end-order", orderId="WO-9")
    assert [o["state"] for o in (created, released, running, ended)] == ["NotAllowedToStart", "AllowedToStart", "Running", "Ended"]
    assert all(o["operations"] == wanted for o in (created, released, running, ended))
    assert "operations" not in line.plant.orders["WO-1"], "an order may ask for no joining process"


@pytest.mark.parametrize("operations, why", [
    ([], "at least one entry"),
    ({}, "at least one entry"),
    (["TP-10"], "exactly equipment and joiningProcessId"),
    ([{"equipment": STATION + "1:nutrunner1"}], "exactly equipment and joiningProcessId"),
    ([operation("1:nutrunner1") | {"nodeId": "ns=2;s=x"}], "exactly equipment and joiningProcessId"),
    ([operation("1:nutrunner1", "")], "exactly equipment and joiningProcessId"),
    ([operation("1:nutrunner1", 10)], "exactly equipment and joiningProcessId"),
    ([operation("1:nutrunner9")], "not an approved tool"),
    ([operation("1")], "not an approved tool"),
    ([operation("1:nutrunner1"), operation("1:nutrunner1", "TP-17")], "two operations"),
])
def test_operations_an_order_must_not_have(line, operations, why):
    refused(line, line.command("create-order", orderId="WO-9", unitId="UNIT0000000000009", operations=operations), why)


def test_only_an_order_takes_operations(line):
    refused(line, line.command("release-order", orderId="WO-3", operations=[operation("1:nutrunner1")]), "takes exactly")


def test_a_command_id_belongs_to_one_command(line):
    command = line.command("create-order", orderId="WO-9", unitId="UNIT0000000000009")
    line.plant.apply(command, line.plant.decide(command))
    assert line.plant.seen(command)
    with pytest.raises(Refused, match="used for another command"):
        line.plant.seen({**command, "unitId": "UNIT0000000000008"})


def test_time_does_not_go_back(line):
    refused(line, line.command("release-order", orderId="WO-3") | {"receivedAt": at(1)}, "earlier than the command before")


def test_a_corrected_departure_declares_the_error_and_adds_the_right_event(line):
    declared, new = line.do("correct-departure", eventId="mes-line2-00000002", scannedAt=at(220))
    assert declared["eventId"] == "mes-line2-00000002"
    assert declared["errorDeclaration"]["reason"] == "urn:epcglobal:cbv:er:incorrect_data"
    assert declared["errorDeclaration"]["correctiveEventIDs"] == [new["eventId"]] == ["mes-line2-00000004"]
    assert new["arrivalEventId"] == declared["arrivalEventId"] and new["eventTime"] == declared["eventTime"] + 20_000
    assert "errorDeclaration" not in new
    refused(line, line.command("correct-departure", eventId="mes-line2-00000002", scannedAt=at(230)), "not a valid departure")
    refused(line, line.command(*["arrive"], **scan("arrive", B, "1", 210)[1]), "before an earlier visit ended")


def test_the_file_and_line_of_a_refused_command_are_named(tmp_path, capsys):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(f'{{"commandId":"1","receivedAt":"{at(1)}","op":"create-order","orderId":"WO-1","unitId":"{A}"}}\n'
                   f'{{"commandId":"2","receivedAt":"{at(2)}","op":"end-order","orderId":"WO-1"}}\n')
    assert sindri(tmp_path / "data", "apply", bad) == 1
    out = capsys.readouterr()
    assert out.out == "1\n" and "bad.jsonl:2: order WO-1 is NotAllowedToStart" in out.err


@pytest.mark.parametrize("line", [
    b'{"commandId":"1","receivedAt":"2026-11-09T00:00:01.000Z","op":["arrive"]}',
    b'{"commandId":["1"],"receivedAt":"2026-11-09T00:00:01.000Z","op":"arrive"}',
    b'{"receivedAt":"2026-11-09T00:00:01.000Z","op":"arrive"}',
    b'{"commandId":"1","commandId":"2","receivedAt":"2026-11-09T00:00:01.000Z","op":"arrive"}',
    b'{"commandId":"1","receivedAt":"2026-11-09T00:00:01.000Z","op":"receive-coils","happenedAt":"2026-11-09T00:00:01.000Z","epcList":["urn:sindri:coil:C1\\n"]}',
    b'{"commandId":"1","receivedAt":"2026-11-09T00:00:01.000Z","op":"receive-coils","happenedAt":"2026-11-09T00:00:01.000Z","epcList":[1]}',
    b'{"commandId":"1","receivedAt":"2026-11-09T00:00:01.000Z","op":"create-order","orderId":"\\ud800","unitId":"UNIT0000000000001"}',
    b'\xff', b'[1]', b'', b'{"commandId":"1"',
])
def test_a_malformed_line_is_refused_and_nothing_is_recorded(tmp_path, capsys, line):
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(line + b"\n")
    assert sindri(tmp_path / "data", "apply", bad) == 1
    assert "refused: bad.jsonl:1: " in capsys.readouterr().err
    assert (tmp_path / "data/journal.jsonl").read_bytes().count(b"\n") == 1, "only the header"
