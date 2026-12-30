"""Inspection, repair and shipping at stations of a line of its own, and what the approved station use says about stations."""

import base64
import dataclasses
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jsonschema import Draft202012Validator

from sindri import approved, export
from sindri.__main__ import _trace
from sindri.plant import Plant, Refused
from tests.line import ROOT, STATION
from tests.test_shops import PLANT, UNIT, WELD, at, unit

ALIGN, FINAL, REWORK = (f"synthetic-site:eol-line:eol-{s}" for s in ("align", "final", "rework"))
SEAT = "urn:sindri:part:"
TOE = {"characteristic": "front-toe", "stations": [ALIGN], "uom": "DD", "min": -0.1, "max": 0.2}
LEAK = {"characteristic": "water-leak", "stations": [FINAL]}
OPERATIONS = [{"equipment": STATION + "1:nutrunner1", "joiningProcessId": "TP-10"}]
SEATS = [{"partNumber": "seat", "quantity": 1, "stations": [STATION + "1", REWORK]}]


def rules(**more):
    known = approved.load(PLANT, PLANT / "approval.dsse.json", PLANT / "trusted-keys.jsonl")
    eol = {ALIGN, FINAL, REWORK}
    return dataclasses.replace(known, **{"equipment": known.equipment | eol, "stations": known.stations | eol, "scanned": known.scanned | eol, **more})


class Line:
    def __init__(self, inspections=(TOE, LEAK), cars=1, approved_rules=None):
        self.plant, self.entries, self.now = Plant(approved_rules or rules()), [], 0
        self.give("define-product", model="sedan", operations=OPERATIONS, parts=SEATS, **({"inspections": list(inspections)} if inspections else {}))
        self.give("receive-coils", happenedAt=at(0), epcList=["urn:sindri:coil:C1"])
        self.give("receive-parts", happenedAt=at(0), epcList=[f"{SEAT}S{n}" for n in range(1, 9)], partNumber="seat")
        for n in range(1, cars + 1):
            self.give("transform", happenedAt=at(10 * n + 5), startedAt=at(10 * n), station=WELD, model="sedan", inputEPCList=["urn:sindri:coil:C1"],
                      inputQuantityList=[], outputEPCList=[UNIT + unit(n)], outputQuantityList=[])
            self.give("create-order", orderId=f"WO-{n}", unitId=unit(n), model="sedan", operations=OPERATIONS)
            self.give("release-order", orderId=f"WO-{n}")

    def give(self, op, **fields):
        self.now += 1
        command = {"commandId": f"c-{self.now}", "receivedAt": at(3000 + self.now), "op": op, **fields}
        records = self.plant.decide(command)
        self.plant.apply(command, records)
        self.entries.append({"command": command, "records": records})
        return records

    def refused(self, why, op, **fields):
        before = len(self.entries)
        with pytest.raises(Refused, match=why):
            self.give(op, **fields)
        assert len(self.entries) == before

    def scan(self, op, station, second, n=1):
        self.give(op, unitId=unit(n), station=station, scannedAt=at(second))

    def built(self, n=1, start=100):
        """The car gets its seat; at start + 50 it leaves the line."""
        self.scan("arrive", STATION + "1", start, n)
        self.seat("install", STATION + "1", start + 10, f"S{n}", n)
        self.scan("depart", STATION + "1", start + 50, n)
        return self

    def seat(self, op, station, start, name, n=1):
        self.give(op, happenedAt=at(start + 10), startedAt=at(start), station=station, parent=UNIT + unit(n), parts=[SEAT + name])

    def visit(self, station, start, n=1, repairs=None, **results):
        """The car is in the station for 20 seconds; the work takes 10 of them."""
        self.scan("arrive", station, start, n)
        what = ("rework", {"characteristics": repairs}) if repairs else ("inspect", {"results": self.results(results)})
        self.give(what[0], happenedAt=at(start + 15), startedAt=at(start + 5), station=station, unitId=unit(n), **what[1])
        self.scan("depart", station, start + 20, n)

    @staticmethod
    def results(given):
        return [{"characteristic": k.replace("_", "-"), "passed" if isinstance(v, bool) else "value": v} for k, v in given.items()]

    def ship(self, second=2000, n=1):
        return self.give("ship", happenedAt=at(second), unitId=unit(n))

    def leave(self, n=1):
        self.give("end-order", orderId=f"WO-{n}")
        self.ship(n=n)

    def hold(self, name="i"):
        return self.plant.hold(name)

    def report(self, equipment, start, end, name="i"):
        self.give("report-incident", incidentId=name, source="qc", equipment=equipment, kind="gauge-drift", detectedAt=at(start), suspectFrom=at(start),
                  suspectTo=at(end), evidenceRef="urn:x")


def test_a_car_that_passes_everything_leaves():
    line = Line().built()
    line.visit(ALIGN, 200, front_toe=0.2)
    line.visit(FINAL, 230, water_leak=True)
    line.leave()
    assert _trace(line.plant, UNIT + unit(1))["shipped"] == at(2000)
    line.refused("has left already", "ship", happenedAt=at(2001), unitId=unit(1))


@pytest.mark.parametrize("why, visits", [
    ("front-toe was not inspected$", [(FINAL, {"water_leak": True})]),
    ("water-leak was not inspected$", [(ALIGN, {"front_toe": 0})]),
    ("front-toe failed and was not repaired", [(ALIGN, {"front_toe": 0.21}), (FINAL, {"water_leak": True})]),
    ("front-toe failed and was not repaired", [(ALIGN, {"front_toe": -0.11}), (ALIGN, {"front_toe": 0.1}), (FINAL, {"water_leak": True})]),
    ("water-leak failed", [(ALIGN, {"front_toe": 0.1}), (FINAL, {"water_leak": False})]),
    ("front-toe was not inspected after its repair", [(ALIGN, {"front_toe": 0.3}), (REWORK, ["front-toe"]), (FINAL, {"water_leak": True})]),
    ("front-toe failed", [(ALIGN, {"front_toe": 0.3}), (REWORK, ["front-toe"]), (ALIGN, {"front_toe": 0.3}), (FINAL, {"water_leak": True})]),
    ("front-toe was not inspected after its repair", [(FINAL, {"water_leak": True}), (ALIGN, {"front_toe": 0}), (ALIGN, {"front_toe": 0.3}), (REWORK, ["front-toe"])]),
    ("water-leak failed", [(ALIGN, {"front_toe": 0.3}), (FINAL, {"water_leak": False}), (REWORK, ["front-toe"]), (ALIGN, {"front_toe": 0})])])
def test_a_car_does_not_leave(why, visits):
    line = Line().built()
    for k, (station, done) in enumerate(visits):
        line.visit(station, 200 + 30 * k, **({"repairs": done} if isinstance(done, list) else done))
    line.refused(why, "end-order", orderId="WO-1")
    line.refused(why, "ship", happenedAt=at(2000), unitId=unit(1))


def test_repaired_and_inspected_again_it_leaves():
    line = Line().built()
    line.visit(FINAL, 200, water_leak=True)
    line.visit(ALIGN, 230, front_toe=0.35)
    line.visit(REWORK, 260, repairs=["front-toe"])
    line.visit(ALIGN, 290, front_toe=0.1)
    line.leave()
    assert [q.get("passed", q.get("repaired")) for q in _trace(line.plant, UNIT + unit(1))["quality"]] == \
        [{"water-leak": True}, {"front-toe": False}, ["front-toe"], {"front-toe": True}]


def test_a_part_changed_after_the_inspections_makes_them_doubtful():
    line = Line().built()
    line.visit(ALIGN, 200, front_toe=0.1)
    line.visit(FINAL, 230, water_leak=True)
    line.scan("arrive", REWORK, 260)
    line.seat("remove", REWORK, 262, "S1")
    line.seat("install", REWORK, 275, "S1")
    line.refused("work on the unit ended later", "depart", unitId=unit(1), station=REWORK, scannedAt=at(280))
    line.scan("depart", REWORK, 290)
    line.refused("front-toe was not inspected after the last work on its parts", "end-order", orderId="WO-1")
    line.visit(ALIGN, 300, front_toe=0.1)
    line.refused("water-leak was not inspected after", "end-order", orderId="WO-1")
    line.visit(FINAL, 330, water_leak=True)
    line.leave()


@pytest.mark.parametrize("last, names, doubtful", [("mat", ["mat"], True), ("mat", ["seat", "cover"], False), ("mat", [], False),
                                                  ("cover", ["cover"], True), ("cover", ["seat"], True), ("cover", ["mat"], False)])
def test_only_the_parts_that_bear_on_a_characteristic_make_it_doubtful(last, names, doubtful):
    """The cover goes into the seat, so putting it on is also work on the seat. One of the two parts is put on after the inspection."""
    parts = [*SEATS, {"partNumber": "cover", "quantity": 1, "stations": [REWORK], "into": "seat"}, {"partNumber": "mat", "quantity": 1, "stations": [REWORK]}]
    line = Line()
    line.give("define-product", model="van", operations=OPERATIONS, parts=parts, inspections=[{**TOE, "doubtedBy": {"parts": names, "coats": []}}])
    for number in ("cover", "mat"):
        line.give("receive-parts", happenedAt=at(0), epcList=[SEAT + number], partNumber=number)
    line.give("transform", happenedAt=at(35), startedAt=at(30), station=WELD, model="van", inputEPCList=["urn:sindri:coil:C1"], inputQuantityList=[],
              outputEPCList=[UNIT + unit(2)], outputQuantityList=[])
    line.give("create-order", orderId="WO-2", unitId=unit(2), model="van", operations=OPERATIONS)
    line.give("release-order", orderId="WO-2")
    line.built(2)

    def put_on(number, start):
        line.scan("arrive", REWORK, start, 2)
        line.give("install", happenedAt=at(start + 15), startedAt=at(start + 5), station=REWORK, parent=SEAT + "S2" if number == "cover" else UNIT + unit(2), parts=[SEAT + number])
        line.scan("depart", REWORK, start + 20, 2)

    put_on("mat" if last == "cover" else "cover", 200)
    line.visit(ALIGN, 230, 2, front_toe=0.1)
    put_on(last, 260)
    if doubtful:
        line.refused("front-toe was not inspected after the last work on its parts", "end-order", orderId="WO-2")
    else:
        line.leave(2)


def test_the_limits_are_those_of_the_order():
    line = Line(cars=2)
    line.give("define-product", model="sedan", operations=OPERATIONS, parts=SEATS, inspections=[{**TOE, "max": 0.5}, LEAK])
    line.built()
    line.visit(ALIGN, 200, front_toe=0.3)
    line.refused("front-toe failed", "end-order", orderId="WO-1")


def test_without_inspections_in_the_definition_a_car_leaves_as_before():
    line = Line(inspections=())
    line.built().leave()


def inspect(start=205, end=215, station=ALIGN, results=({"characteristic": "front-toe", "value": 0.1},), n=1):
    return "inspect", {"happenedAt": at(end), "startedAt": at(start), "station": station, "unitId": unit(n), "results": list(results)}


@pytest.mark.parametrize("why, command", [
    ("was not in", inspect(start=195)),
    ("was not in", inspect(station=FINAL, results=[{"characteristic": "water-leak", "passed": True}])),
    ("ended before it began", inspect(start=215)),
    ("inspects no water-leak", inspect(results=[{"characteristic": "water-leak", "passed": True}])),
    ("inspects no camber", inspect(results=[{"characteristic": "camber", "value": 1}])),
    ("inspects no", inspect(results=[{"characteristic": ["front-toe"], "value": 1}])),
    ("front-toe takes a value", inspect(results=[{"characteristic": "front-toe", "passed": True}])),
    ("front-toe takes a value", inspect(results=[{"characteristic": "front-toe", "value": True}])),
    ("front-toe takes a value", inspect(results=[{"characteristic": "front-toe", "value": float("nan")}])),
    ("front-toe takes a value", inspect(results=[{"characteristic": "front-toe", "value": 0.3, "max": 0.5}])),
    ("two results", inspect(results=[{"characteristic": "front-toe", "value": 0.1}, {"characteristic": "front-toe", "value": 0.3}])),
    ("at least one entry", inspect(results=[])),
    ("did not fail", ("rework", {"happenedAt": at(215), "startedAt": at(205), "station": ALIGN, "unitId": unit(1), "characteristics": ["front-toe"]})),
    ("different texts", ("rework", {"happenedAt": at(215), "startedAt": at(205), "station": ALIGN, "unitId": unit(1), "characteristics": []})),
    ("has no order", inspect(n=7))])
def test_an_inspection_or_repair_that_cannot_be(why, command):
    line = Line().built()
    line.scan("arrive", ALIGN, 200)
    line.refused(why, command[0], **command[1])


def test_the_order_of_time_is_kept_and_an_ended_order_stays_ended():
    line = Line().built()
    line.scan("arrive", ALIGN, 200)
    op, fields = inspect()
    line.give(op, **fields)
    line.refused("something later is recorded", op, **inspect(start=210, end=220)[1])
    line.scan("depart", ALIGN, 230)
    line.refused("work on the unit ended later", "correct-departure", eventId=line.entries[-1]["records"][0]["data"]["eventId"], scannedAt=at(214))
    line.visit(FINAL, 240, water_leak=True)
    line.refused("order WO-1 is Running", "ship", happenedAt=at(2000), unitId=unit(1))
    line.give("end-order", orderId="WO-1")
    line.refused("is Ended", op, **{**fields, "startedAt": at(216), "happenedAt": at(220)})
    line.refused("has ended", "remove", happenedAt=at(145), startedAt=at(135), station=STATION + "1", parent=UNIT + unit(1), parts=[SEAT + "S1"])
    line.refused("still in a station", "ship", happenedAt=at(259), unitId=unit(1))
    line.ship(260)


def test_a_held_car_leaves_once_somebody_cleared_it():
    line = Line(inspections=(), cars=2)
    line.built().built(2, 200)
    for n in (1, 2):
        line.give("end-order", orderId=f"WO-{n}")
    line.report(STATION + "1", 100, 150)
    assert line.hold() == {"units": [unit(1)]}
    line.refused("is held for incident i", "ship", happenedAt=at(2000), unitId=unit(1))
    line.refused("is not held", "clear-unit", incidentId="i", unitId=unit(2), evidenceRef="urn:check:2")
    line.give("clear-unit", incidentId="i", unitId=unit(1), evidenceRef="urn:check:1")
    line.refused("already cleared", "clear-unit", incidentId="i", unitId=unit(1), evidenceRef="urn:check:1")
    line.ship(n=2)
    assert line.hold() == {"units": [unit(1)], "cleared": [unit(1)]}
    line.give("revise-incident", incidentId="i", suspectFrom=at(100), suspectTo=at(250))
    assert line.hold() == {"units": [unit(1), unit(2)], "shipped": [unit(2)]}, "a wider incident asks again, and names the car that has left"
    line.refused("is held for incident i", "ship", happenedAt=at(2000), unitId=unit(1))
    line.give("withdraw-incident", incidentId="i")
    line.ship()


@pytest.mark.parametrize("why, inspections", [
    ("at least one entry", []), ("takes exactly", [{"characteristic": "a"}]), ("takes exactly", [{**LEAK, "limit": 1}]),
    ("letters, digits", [{**LEAK, "characteristic": "a b"}]), ("where cars are scanned", [{**LEAK, "stations": [WELD]}]),
    ("where cars are scanned", [{**LEAK, "stations": []}]), ("numbers with a unit", [{**LEAK, "min": 1}]), ("numbers with a unit", [{**LEAK, "uom": "DD"}]),
    ("numbers with a unit", [{**TOE, "min": 1}]), ("numbers with a unit", [{**TOE, "max": True}]), ("UN/CEFACT", [{**TOE, "uom": "deg"}]),
    ("listed twice", [LEAK, LEAK]), ("parts and coats", [{**LEAK, "doubtedBy": {"parts": []}}]), ("parts and coats", [{**LEAK, "doubtedBy": None}]),
    ("parts and coats", [{**LEAK, "doubtedBy": {"parts": "seat", "coats": []}}]), ("parts and coats", [{**LEAK, "doubtedBy": {"parts": [["seat"]], "coats": []}}]),
    ("parts and coats", [{**LEAK, "doubtedBy": {"parts": [], "coats": ["base", "base"]}}]),
    ("among the parts", [{**LEAK, "doubtedBy": {"parts": ["seat"], "coats": []}}]), ("among the coats", [{**LEAK, "doubtedBy": {"parts": [], "coats": ["base"]}}])])
def test_a_wrong_definition(why, inspections):
    line = Line()
    line.refused(why, "define-product", model="van", operations=OPERATIONS, inspections=inspections)


def test_the_events_are_epcis_and_name_the_new_schema():
    line = Line().built()
    line.visit(ALIGN, 200, front_toe=0.35)
    line.visit(REWORK, 230, repairs=["front-toe"])
    line.visit(ALIGN, 260, front_toe=0.1)
    line.visit(FINAL, 290, water_leak=True)
    line.leave()
    found = [json.loads(e) for kind, e in export.events(line.entries, "line2") if kind == "genealogy"]
    version = {s: json.loads((ROOT / f"sindri/schemas/genealogy-{s}.schema.json").read_text(encoding="utf-8")) for s in ("1.1.0", "1.2.0", "1.3.0", "1.4.0")}
    newer = [e for e in found if e["dataschema"].endswith("1.4.0")]
    assert [(e["data"]["bizStep"], e["data"].get("disposition")) for e in newer] == [
        ("inspecting", "non_conformant"), ("repairing", None), ("inspecting", "conformant"), ("inspecting", "conformant"), ("shipping", "in_transit")]
    assert newer[0]["data"]["sensorElementList"] == [{"sensorReport": [{"type": "urn:sindri:characteristic:front-toe", "value": 0.35, "uom": "DD",
                                                                        "sindri:limits": {"min": -0.1, "max": 0.2}, "sindri:conforms": False}]}]
    for e in found:
        assert Draft202012Validator(version[e["dataschema"][-5:]]).is_valid(e["data"])
        assert Draft202012Validator(version["1.4.0"]).is_valid(e["data"])
    assert not any(Draft202012Validator(version["1.3.0"]).is_valid(e["data"]) for e in newer)


# -- station use -------------------------------------------------------------------------------------

def test_a_station_with_room_for_two():
    line = Line(cars=3, approved_rules=rules(capacity={ALIGN: 2}))
    for n in (1, 2):
        line.scan("arrive", ALIGN, 100 + n, n)
    line.refused("is occupied", "arrive", unitId=unit(3), station=ALIGN, scannedAt=at(110))
    line.scan("depart", ALIGN, 120, 1)
    line.refused("before an earlier visit ended", "arrive", unitId=unit(3), station=ALIGN, scannedAt=at(119))
    line.scan("arrive", ALIGN, 120, 3)
    departure = line.entries[-2]["records"][0]["data"]["eventId"]
    line.refused("lies in the next visit", "correct-departure", eventId=departure, scannedAt=at(121))
    line.give("correct-departure", eventId=departure, scannedAt=at(115))
    line.report(ALIGN, 116, 119)
    assert line.hold() == {"units": [unit(2)]}
    line.report(ALIGN, 110, 130, "j")
    assert line.hold("j") == {"units": [unit(1), unit(2), unit(3)]}


USE = {"profileVersion": "0.1.0", "scannedStations": [STATION + "1", STATION + "2"], "toolStations": [STATION + "1"],
       "capacities": [{"station": STATION + "2", "units": 3}]}


def approval_with(tmp_path, *uses):
    """The plant release with these station uses among the approved files, signed anew."""
    old = json.loads((PLANT / "approval.dsse.json").read_text(encoding="utf-8"))
    statement = json.loads(base64.b64decode(old["payload"]))
    release = tmp_path / "release"
    for subject in statement["subject"]:
        if (PLANT / subject["name"]).exists():
            (release / subject["name"]).parent.mkdir(parents=True, exist_ok=True)
            (release / subject["name"]).write_bytes((PLANT / subject["name"]).read_bytes())
    for n, use in enumerate(uses):
        name, raw = f"payload/data/station-use-{n}.json", json.dumps(use).encode()
        (release / name).write_bytes(raw)
        statement["subject"].append({"name": name, "digest": {"sha256": hashlib.sha256(raw).hexdigest()}})
    body = json.dumps(statement).encode()
    message = f"DSSEv1 {len(approved.PAYLOAD_TYPE)} {approved.PAYLOAD_TYPE} {len(body)} ".encode() + body
    keys = {p: Ed25519PrivateKey.generate() for p in (statement["predicate"]["proposedBy"], statement["predicate"]["approvedBy"])}
    (tmp_path / "approval.json").write_text(json.dumps({**old, "payload": base64.b64encode(body).decode(), "signatures": [
        {"keyid": p, "sig": base64.b64encode(k.sign(message)).decode()} for p, k in keys.items()]}))
    (tmp_path / "keys.jsonl").write_text("".join(json.dumps({"principal": p, "publicKey": base64.b64encode(
        k.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()}) + "\n" for p, k in keys.items()))
    return approved.load(release, tmp_path / "approval.json", tmp_path / "keys.jsonl")


def test_the_station_use_replaces_the_rule_of_the_line(tmp_path):
    found = approval_with(tmp_path, USE)
    assert (found.scanned, found.tooled, found.capacity) == ({STATION + "1", STATION + "2"}, {STATION + "1"}, {STATION + "2": 3})
    without = approval_with(tmp_path)
    assert without.scanned == without.tooled == {STATION + n for n in "123"} and without.capacity == {}
    assert dataclasses.replace(without, approval_sha256="") == dataclasses.replace(
        approved.load(PLANT, PLANT / "approval.dsse.json", PLANT / "trusted-keys.jsonl"), approval_sha256="")


@pytest.mark.parametrize("why, use", [
    ("in version 0.1.0", {**USE, "profileVersion": "0.2.0"}), ("takes exactly", {**USE, "more": 1}), ("takes exactly", {"profileVersion": "0.1.0"}),
    ("not approved", {**USE, "scannedStations": [*USE["scannedStations"], STATION + "9"]}), ("no car is scanned", {**USE, "toolStations": [STATION + "3"]}),
    ("no car is scanned", {**USE, "capacities": [{"station": STATION + "3", "units": 2}]}), ("above one", {**USE, "capacities": [{"station": STATION + "2", "units": 1}]}),
    ("above one", {**USE, "capacities": [{"station": STATION + "2", "units": True}]}), ("twice", {**USE, "toolStations": [STATION + "1"] * 2}),
    ("twice", {**USE, "capacities": USE["capacities"] * 2}), ("twice", {**USE, "capacities": [{"station": STATION + "2", "units": 3, "x": 1}]}),
    ("scanned somewhere", {**USE, "scannedStations": [], "toolStations": [], "capacities": []}), ("cannot read", {**USE, "scannedStations": [["a"]]})])
def test_a_wrong_station_use(tmp_path, why, use):
    with pytest.raises(approved.ApprovalError, match=why):
        approval_with(tmp_path, use)


def test_two_station_uses(tmp_path):
    with pytest.raises(approved.ApprovalError, match="more than one"):
        approval_with(tmp_path, USE, USE)
