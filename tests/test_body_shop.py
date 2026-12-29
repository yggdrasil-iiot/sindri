"""Parts that are made here: a side of three panels, and a hood that is made and put on in one station while cars pass through it.

The cell where they go on is one where cars are scanned. The answers are written by hand from ``BUILT``."""

import dataclasses
import json

import pytest
from jsonschema import Draft202012Validator

from sindri import export
from tests.line import ROOT, STATION
from tests.test_assembly import PART, Cars, ordered, rules
from tests.test_shops import PRESS, UNIT, at, unit

BODY = "synthetic-site:body-line:"
UNDERBODY, SIDE, WELD, CLOSURE = (BODY + s for s in ("underbody-cell", "side-lh-cell", "weld-cell", "closure-cell"))
PANEL, COIL = "urn:sindri:panel:", "urn:sindri:coil:"
OPERATIONS = [{"equipment": STATION + "1:nutrunner1", "joiningProcessId": "TP-10"}]
DEFINED = [{"partNumber": "side-lh", "quantity": 1, "stations": [WELD]}, {"partNumber": "hood", "quantity": 1, "stations": [CLOSURE]}]


def made(start, end, station, inputs, outputs, **more):
    return end, "transform", {"happenedAt": at(end), "startedAt": at(start), "station": station, "inputEPCList": inputs, "inputQuantityList": [],
                              "outputEPCList": outputs, "outputQuantityList": [], **more}


def part(start, end, station, panels, name, number):
    return made(start, end, station, [PANEL + p for p in panels], [PART + name], partNumber=number)


def put(start, end, station, n, name):
    return end, "install", {"happenedAt": at(end), "startedAt": at(start), "station": station, "parent": UNIT + unit(n), "parts": [PART + name]}


def visit(n, station, start, end):
    return [(when, op, {"unitId": unit(n), "station": station, "scannedAt": at(when)}) for when, op in ((start, "arrive"), (end, "depart"))]


BUILT = [
    (0, "receive-coils", {"happenedAt": at(0), "epcList": [COIL + "C1", COIL + "C2"]}),
    (0, "define-product", {"model": "sedan", "operations": OPERATIONS, "parts": DEFINED}),
    made(10, 20, PRESS, [COIL + "C1"], [PANEL + p for p in ("F1", "O1", "I1", "H1")]),
    made(30, 40, PRESS, [COIL + "C2"], [PANEL + p for p in ("F2", "O2", "I2", "H2")]),
    made(100, 140, UNDERBODY, [PANEL + "F1"], [UNIT + unit(1)], model="sedan"), part(100, 150, SIDE, ["O1", "I2"], "S1", "side-lh"),
    made(200, 240, UNDERBODY, [PANEL + "F2"], [UNIT + unit(2)], model="sedan"), part(200, 250, SIDE, ["O2", "I1"], "S2", "side-lh"),
    *ordered(1), *ordered(2),
    *visit(1, WELD, 300, 360), put(310, 350, WELD, 1, "S1"), *visit(2, WELD, 400, 460), put(410, 450, WELD, 2, "S2"),
    made(35, 40, PRESS, [COIL + "C1"], [PANEL + "O3"]),
    # the hood of car 2 is made while car 1 stands in the cell
    part(480, 495, CLOSURE, ["H1"], "D1", "hood"), *visit(1, CLOSURE, 500, 580), part(520, 540, CLOSURE, ["H2"], "D2", "hood"), put(550, 570, CLOSURE, 1, "D1"),
    *visit(2, CLOSURE, 600, 660), put(610, 650, CLOSURE, 2, "D2")]


class Bodies(Cars):
    def __init__(self, *left_out):
        cells = {UNDERBODY, SIDE, CLOSURE}
        known = rules()
        self.rules = dataclasses.replace(known, equipment=known.equipment | cells, stations=known.stations | cells, scanned=known.scanned | {WELD, CLOSURE})
        self.start([w for w in BUILT if w not in left_out])


def test_a_panel_is_followed_through_the_part_into_the_car():
    g = Bodies().plant.genealogy
    assert g.made_from(PANEL + "I2") == {PART + "S1": True, UNIT + unit(1): True}
    assert g.made_from(COIL + "C2")[UNIT + unit(1)] is True, "its inner side panel came from the second coil"
    assert {m for m in g.made_of(UNIT + unit(1)) if m.startswith(PANEL)} == {PANEL + p for p in ("F1", "O1", "I2", "H1")}


@pytest.mark.parametrize("station, start, end, cars, holding", [
    (SIDE, 100, 150, [1], []), (SIDE, 160, 260, [2], []),
    (CLOSURE, 480, 496, [1], [1]),        # nobody was in the cell, but the hood of car 1 was made
    (CLOSURE, 515, 545, [1, 2], [2]),     # car 1 was in the cell, and the hood of car 2 was made
    (CLOSURE, 545, 590, [1], []), (CLOSURE, 600, 700, [2], []), (WELD, 300, 399, [1], []), (UNDERBODY, 200, 210, [2], [])])
def test_an_incident_names_the_cars_that_were_there_and_those_whose_part_was_made_there(station, start, end, cars, holding):
    bodies = Bodies()
    bodies.give(2000, "report-incident", {"incidentId": "i", "source": "qc", "equipment": station, "kind": "gauge-drift", "detectedAt": at(1000),
                                          "suspectFrom": at(start), "suspectTo": at(end), "evidenceRef": "urn:x"})
    held = bodies.plant.hold("i")
    assert ([int(u[-13:]) for u in held["units"]], [int(u[-13:]) for u in held.get("holdingParts", [])]) == (cars, holding)
    bodies.give(2001, "withdraw-incident", {"incidentId": "i"})
    assert bodies.plant.hold("i")["units"] == []


@pytest.mark.parametrize("why, work", [
    ("have a part number", made(700, 710, SIDE, [COIL + "C1"], [PART + "S3"])),
    ("have a part number", made(700, 710, SIDE, [COIL + "C1"], [PANEL + "S3"], partNumber="side-lh")),
    ("made by themselves", made(700, 710, SIDE, [COIL + "C1"], [PART + "S3", PANEL + "S3"], partNumber="side-lh")),
    ("made in a station", (710, "transform", {k: v for k, v in made(700, 710, SIDE, [COIL + "C1"], [PART + "S3"], partNumber="side-lh")[2].items()
                                              if k not in ("station", "startedAt")})),
    ("not an approved station", part(700, 710, SIDE + "9", ["O1"], "S3", "side-lh")),
    ("did not exist yet when", part(30, 45, SIDE, ["O3"], "S3", "side-lh")),
    ("already used", part(700, 710, SIDE, ["O1"], "S3", "side-lh")),
    ("already recorded", made(700, 710, SIDE, [COIL + "C1"], [PART + "S1"], partNumber="side-lh")),
    ("genealogy", made(700, 710, SIDE, [PART + "S1"], [PART + "S3"], partNumber="side-lh"))])
def test_refused_parts(why, work):
    Bodies().refused(why, 800, *work[1:])


def test_a_part_goes_on_after_it_was_made_and_the_order_needs_it():
    late, hood = put(410, 450, WELD, 2, "S2"), put(610, 650, CLOSURE, 2, "D2")
    bodies = Bodies(part(200, 250, SIDE, ["O2", "I1"], "S2", "side-lh"), late, hood)
    bodies.give(700, *part(600, 620, SIDE, ["O2", "I1"], "S2", "side-lh")[1:])
    bodies.refused("was not received yet", 700, *late[1:])
    bodies.refused("lacks side-lh", 700, "end-order", {"orderId": "WO-2"})
    assert bodies.plant.genealogy.assembly.missing(UNIT + unit(2), DEFINED) == "side-lh"
    Bodies().give(700, "end-order", {"orderId": "WO-2"})


def test_only_what_makes_parts_needs_the_new_schema():
    versions = {v: Draft202012Validator(json.loads((ROOT / f"sindri/schemas/genealogy-{v}.schema.json").read_text())) for v in ("1.5.0", "1.6.0")}
    found = [json.loads(raw) for kind, raw in export.events(Bodies().entries, "line2") if kind == "genealogy"]
    for e in found:
        makes = any(m.startswith(PART) for m in e["data"].get("outputEPCList", []))
        assert (e["dataschema"] == "urn:sindri:schema:genealogy:1.6.0") is makes
        assert versions["1.6.0"].is_valid(e["data"]) and versions["1.5.0"].is_valid(e["data"]) is not makes


def test_panels_pressed_at_an_unknown_place_are_not_parts_made_in_the_cell():
    bodies = Bodies()
    unplaced = {k: v for k, v in made(700, 720, PRESS, [COIL + "C1"], [PANEL + "F3"])[2].items() if k not in ("station", "startedAt")}
    bodies.give(720, "transform", unplaced)
    bodies.give(780, *made(730, 780, UNDERBODY, [PANEL + "F3"], [UNIT + unit(3)], model="sedan")[1:])
    bodies.give(2000, "report-incident", {"incidentId": "i", "source": "qc", "equipment": CLOSURE, "kind": "gauge-drift", "detectedAt": at(1000),
                                          "suspectFrom": at(700), "suspectTo": at(790), "evidenceRef": "urn:x"})
    assert bodies.plant.hold("i")["units"] == []
