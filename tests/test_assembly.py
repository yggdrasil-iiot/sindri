"""Parts that are put on cars, doors that are taken off and come back, on the plant release with three more stations.

Cars 1 and 2 get their doors in the body shop. In assembly the doors come off, get a window lift at the door station while the
cars get a cockpit, and go back. The answers are written by hand from ``WORK``."""

import dataclasses
import json

import pytest
from jsonschema import Draft202012Validator

from sindri import approved, export
from sindri.plant import Plant, Refused
from tests.line import ROOT, STATION
from tests.test_shops import PLANT, UNIT, WELD, at, unit

OFF, TRIM, ON = "synthetic-site:line2:trim-doors-off", STATION + "2", "synthetic-site:line2:doors-on"
DOORS = "synthetic-site:door-line:door-station1"
PART = "urn:sindri:part:"
DEFINED = [
    {"partNumber": "door-lh", "quantity": 1, "stations": [WELD, ON]},
    {"partNumber": "door-rh", "quantity": 1, "stations": [WELD, ON]},
    {"partNumber": "window-lift", "quantity": 1, "stations": [DOORS], "into": "door-lh"},
    {"partNumber": "cockpit", "quantity": 1, "stations": [TRIM]}]
OPERATIONS = [{"equipment": STATION + "1:nutrunner1", "joiningProcessId": "TP-10"}]


def rules():
    known = approved.load(PLANT, PLANT / "approval.dsse.json", PLANT / "trusted-keys.jsonl")
    more = {OFF, ON, DOORS}
    return dataclasses.replace(known, equipment=known.equipment | more, stations=known.stations | more, scanned=known.scanned | {OFF, ON})


def work(op, station, start, end, parent, *parts):
    return end, op, {"happenedAt": at(end), "startedAt": at(start), "station": station,
                     "parent": UNIT + unit(parent) if isinstance(parent, int) else PART + parent, "parts": [PART + p for p in parts]}


def visit(n, station, start, end):
    return [(when, op, {"unitId": unit(n), "station": station, "scannedAt": at(when)}) for when, op in ((start, "arrive"), (end, "depart"))]


def received(number, *parts):
    return 0, "receive-parts", {"happenedAt": at(0), "epcList": [PART + p for p in parts], "partNumber": number}


def body(n, start):
    return [(start + 60, "transform", {"happenedAt": at(start + 60), "station": WELD, "startedAt": at(start), "model": "sedan", "inputEPCList": ["urn:sindri:coil:C1"],
                                       "inputQuantityList": [], "outputEPCList": [UNIT + unit(n)], "outputQuantityList": []}),
            work("install", WELD, start + 30, start + 60, n, f"L{n}", f"R{n}")]


def ordered(n):
    return [(300, "create-order", {"orderId": f"WO-{n}", "unitId": unit(n), "model": "sedan", "operations": OPERATIONS}), (300, "release-order", {"orderId": f"WO-{n}"})]


BUILT = [
    (0, "receive-coils", {"happenedAt": at(0), "epcList": ["urn:sindri:coil:C1"]}),
    (0, "define-product", {"model": "sedan", "operations": OPERATIONS, "parts": DEFINED}),
    received("door-lh", "L1", "L2", "L3"), received("door-rh", "R1", "R2"), received("window-lift", "W1", "W2"), received("cockpit", "K1", "K2"),
    *body(1, 100), *body(2, 200), *ordered(1), *ordered(2)]
LINE = [
    *visit(1, OFF, 400, 440), work("remove", OFF, 400, 440, 1, "L1", "R1"),
    *visit(2, OFF, 440, 480), work("remove", OFF, 440, 480, 2, "L2", "R2"),
    *visit(1, TRIM, 500, 560), work("install", TRIM, 500, 560, 1, "K1"), work("install", DOORS, 510, 540, "L1", "W1"),
    *visit(2, TRIM, 560, 620), work("install", TRIM, 560, 620, 2, "K2"), work("install", DOORS, 570, 600, "L2", "W2"),
    *visit(1, ON, 700, 760), work("install", ON, 700, 760, 1, "L1", "R1"),
    *visit(2, ON, 760, 800), work("install", ON, 760, 800, 2, "L2", "R2")]


class Cars:
    """Commands in the order of their time. Of those of one moment, work comes before the car leaves and before the next one arrives."""

    def __init__(self, *more):
        self.rules = rules()
        self.start([*BUILT, *more])

    def start(self, work):
        self.plant, self.entries = Plant(self.rules), []
        for end, op, fields in sorted(work, key=lambda w: (w[0], ["depart", "arrive"].index(w[1]) + 1 if w[1] in ("depart", "arrive") else 0)):
            self.give(end, op, fields)

    def give(self, received_at, op, fields):
        command = {"commandId": f"c-{len(self.entries)}", "receivedAt": at(received_at), "op": op, **fields}
        records = self.plant.decide(command)
        self.plant.apply(command, records)
        self.entries.append({"command": command, "records": records})
        return records

    def refused(self, why, received_at, op, fields):
        with pytest.raises(Refused, match=why):
            self.give(received_at, op, fields)

    def parts(self, n):
        return {m.removeprefix(PART) for m, sure in self.plant.genealogy.made_of(UNIT + unit(n)).items() if m.startswith(PART) and sure}

    def hold(self, start, end, station=DOORS):
        self.give(2000, "report-incident", {"incidentId": "i", "source": "qc", "equipment": station, "kind": "gauge-drift", "detectedAt": at(1000),
                                            "suspectFrom": at(start), "suspectTo": at(end), "evidenceRef": "urn:x"})
        found = self.plant.hold("i")
        return tuple([int(u[-13:]) for u in found[k]] for k in ("confirmed", "candidate"))


def until(second):
    return Cars(*[w for w in LINE if w[0] <= second])


def test_a_part_that_was_put_on_is_in_the_car():
    cars = Cars()
    assert (cars.parts(1), cars.parts(2)) == ({"L1", "R1"}, {"L2", "R2"})
    assert cars.plant.genealogy.made_from(PART + "L1") == {UNIT + unit(1): True}


def test_the_doors_are_worked_on_while_the_car_is_elsewhere_and_come_back():
    cars = until(560)
    assert cars.parts(1) == {"K1"}, "the doors are off, and what is in them went with them"
    assert cars.plant.genealogy.made_from(PART + "W1") == {PART + "L1": True}
    cars = Cars(*LINE)
    assert (cars.parts(1), cars.parts(2)) == ({"L1", "R1", "W1", "K1"}, {"L2", "R2", "W2", "K2"})
    for n in (1, 2):
        cars.give(900, "end-order", {"orderId": f"WO-{n}"})


@pytest.mark.parametrize("why, work", [
    ("belongs to .*1$", work("install", ON, 700, 760, 2, "L1")),
    ("those that were taken off go back", work("install", ON, 700, 760, 2, "L3")),
    ("puts no cockpit on .*L2", work("install", DOORS, 700, 760, "L2", "K2")),
    ("puts no window-lift on .*unit", work("install", ON, 700, 760, 2, "W2")),
    ("cockpit is not put on at", work("install", ON, 700, 760, 2, "K2")),
    ("K1 is on ", work("install", ON, 700, 760, 2, "K1")),
    ("P9 was not received", work("install", ON, 700, 760, 2, "P9")),
    ("was not in .*trim-doors-off then", work("install", OFF, 700, 760, 2, "L2")),
    ("was not in .*doors-on then", work("install", ON, 650, 760, 2, "L2")),
    ("ended before it began", work("install", ON, 760, 760, 2, "L2")),
    ("something later is recorded for .*L2", work("install", ON, 470, 760, 2, "L2")),
    ("works on cars", work("install", ON, 700, 760, "L2", "W2")),
    ("belongs to no car yet", work("install", DOORS, 700, 760, "L3", "W2")),
    ("something later is recorded for .*L2", work("install", DOORS, 470, 760, "L2", "W2")),
    ("is not on ", work("remove", ON, 700, 760, 2, "L2")),
    ("not an approved station", work("install", ON + ":x", 700, 760, 2, "L2")),
    ("genealogy", work("install", ON, 700, 760, 2)),
    ("genealogy", work("install", ON, 700, 760, 2, "L2", "L2"))])
def test_refused_work_on_parts(why, work):
    before = [w for w in LINE if w[0] <= 560]  # car 1 has its cockpit, the doors of both are off
    cars = Cars(*before)
    cars.give(620, *visit(2, TRIM, 560, 620)[1][1:])
    cars.give(700, *visit(2, ON, 700, 760)[0][1:])
    cars.refused(why, 800, *work[1:])


def test_a_car_that_lacks_a_part_is_not_finished():
    without = [w for w in LINE if w[2].get("parts") != [PART + "W1"]]
    cars = Cars(*without)
    cars.refused("lacks window-lift", 900, "end-order", {"orderId": "WO-1"})
    cars.give(900, "end-order", {"orderId": "WO-2"})
    cars = until(700)
    cars.give(800, "depart", {"unitId": unit(1), "station": ON, "scannedAt": at(800)})
    cars.refused("lacks door-lh", 900, "end-order", {"orderId": "WO-1"})


def test_a_visit_does_not_end_before_the_work_in_it():
    cars = Cars(*[w for w in LINE if w[0] < 760], next(w for w in LINE if w[0] == 760 and w[1] == "install"))
    cars.refused("ended later than that", 900, "depart", {"unitId": unit(1), "station": ON, "scannedAt": at(750)})
    departure = next(r["data"] for e in cars.entries for r in e["records"] if r["data"].get("bizStep", "").endswith(":departing") and r["data"]["readPoint"] == OFF)
    cars.refused("ended later than that", 900, "correct-departure", {"eventId": departure["eventId"], "scannedAt": at(430)})


@pytest.mark.parametrize("start, end, sure, maybe", [(510, 540, [1], []), (540, 570, [], []), (520, 580, [], [1, 2]), (500, 650, [1, 2], [])])
def test_an_incident_at_the_door_station_names_the_cars_the_doors_are_on(start, end, sure, maybe):
    assert Cars(*LINE).hold(start, end) == (sure, maybe)


def test_a_suspect_door_that_is_still_off_makes_its_car_a_candidate():
    assert until(650).hold(500, 550) == ([], [1])


@pytest.mark.parametrize("parts, why", [
    ([], "at least one entry"),
    ([{"partNumber": "a", "quantity": 1}], "a part takes exactly"),
    ([{**DEFINED[0], "quantity": 0}], "above zero"),
    ([{**DEFINED[0], "quantity": True}], "above zero"),
    ([DEFINED[0], DEFINED[0]], "listed twice"),
    ([{**DEFINED[0], "stations": [STATION + "9"]}], "approved stations"),
    ([DEFINED[2]], "which is not listed"),
    ([{**DEFINED[0], "into": "door-lh"}], "goes into itself"),
    ([{**DEFINED[0], "into": "door-rh"}, {**DEFINED[1], "into": "door-lh"}], "goes into itself"),
    ([{**DEFINED[0], "into": None}], "into is a part number")])
def test_refused_part_lists(parts, why):
    Cars().refused(why, 900, "define-product", {"model": "suv", "operations": OPERATIONS, "parts": parts})


def test_a_new_part_list_is_a_new_revision_and_orders_keep_theirs():
    cars = Cars()
    cars.refused("changes nothing", 900, "define-product", {"model": "sedan", "operations": OPERATIONS, "parts": DEFINED})
    record, = cars.give(900, "define-product", {"model": "sedan", "operations": OPERATIONS, "parts": DEFINED[:2]})
    assert record["data"]["revision"] == 2 and cars.plant.orders["WO-1"]["parts"] == DEFINED


def test_the_events_name_the_schema_they_need_and_the_history_is_told():
    cars = Cars(*LINE)
    schemas = {v: Draft202012Validator(json.loads((ROOT / f"sindri/schemas/genealogy-{v}.schema.json").read_text())) for v in ("1.1.0", "1.2.0", "1.3.0")}
    kinds = {}
    for kind, raw in export.events(cars.entries, "line2"):
        event = json.loads(raw)
        if kind == "genealogy":
            version = event["dataschema"].rpartition(":")[2]
            schemas[version].validate(event["data"])
            kinds.setdefault(version, set()).add(event["data"].get("bizStep", event["data"]["type"]))
    assert kinds == {"1.1.0": {"receiving"}, "1.2.0": {"TransformationEvent"}, "1.3.0": {"receiving", "installing", "removing"}}
    told = [(e["bizStep"], e["parentID"], e["childEPCs"]) for e in cars.plant.genealogy.assembly.history(UNIT + unit(1))]
    pair = [PART + "L1", PART + "R1"]
    assert told == [("installing", UNIT + unit(1), pair), ("removing", UNIT + unit(1), pair), ("installing", PART + "L1", [PART + "W1"]),
                    ("installing", UNIT + unit(1), [PART + "K1"]), ("installing", UNIT + unit(1), pair)]
