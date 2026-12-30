"""Layers of paint: their order, how long they are baked, what an inspection is worth after them, and who was in an oven."""

import dataclasses
import json

import pytest

from sindri import export
from sindri.__main__ import _trace
from sindri.plant import Plant
from tests import test_quality
from tests.test_quality import OPERATIONS, rules
from tests.test_shops import UNIT, WELD, at, unit

LINE = "synthetic-site:paint-line:"
DIP, OVEN, BASE, CLEAR, BAKE, CHECK = (LINE + s for s in ("pt-ed-cell", "ed-oven", "paint-booth", "clear-booth", "paint-oven", "paint-inspect"))
PAINT = "urn:sindri:paint:"
COATS = [{"layer": "e-coat", "stations": [DIP], "cure": {"stations": [OVEN], "seconds": 60}}, {"layer": "base", "stations": [BASE]},
         {"layer": "clear", "stations": [CLEAR], "cure": {"stations": [BAKE], "seconds": 90}}]
FILM = {"characteristic": "film-build", "stations": [CHECK], "uom": "4H", "min": 90, "max": 140}


def shop():
    known = rules()
    paint, scanned = {DIP, OVEN, BASE, CLEAR, BAKE, CHECK}, {DIP, OVEN, BAKE, CHECK}
    return dataclasses.replace(known, equipment=known.equipment | paint, stations=known.stations | paint, scanned=known.scanned | scanned,
                               capacity={DIP: 2, OVEN: 3, BAKE: 3})


class Line(test_quality.Line):
    def __init__(self, cars=1, coats=COATS, film=FILM):
        self.plant, self.entries, self.now = Plant(shop()), [], 0
        self.give("define-product", model="sedan", operations=OPERATIONS, inspections=[film], coats=coats)
        self.give("receive-coils", happenedAt=at(0), epcList=["urn:sindri:coil:C1"])
        for batch, colour in (("ED1", "grey"), ("R1", "red"), ("R2", "red"), ("K1", "clear"), ("K2", "clear")):
            self.give("receive-paint", happenedAt=at(0), batch=PAINT + batch, colour=colour)
        for n in range(1, cars + 1):
            self.give("transform", happenedAt=at(10 * n + 5), startedAt=at(10 * n), station=WELD, model="sedan", inputEPCList=["urn:sindri:coil:C1"],
                      inputQuantityList=[], outputEPCList=[UNIT + unit(n)], outputQuantityList=[])
            self.give("create-order", orderId=f"WO-{n}", unitId=unit(n), model="sedan", operations=OPERATIONS)
            self.give("release-order", orderId=f"WO-{n}")
            self.give("load-carrier", happenedAt=at(10 * n + 8), carrier=f"urn:sindri:skid:K{n}", unit=UNIT + unit(n))

    def coat(self, layer, station, start, batch, n=1, **more):
        self.give("paint", **self.painting(layer, station, start, batch, n, **more))

    @staticmethod
    def painting(layer, station, start, batch, n=1, **more):
        return {"happenedAt": at(start + 20), "startedAt": at(start), "station": station, "carrier": f"urn:sindri:skid:K{n}", "batches": [PAINT + batch],
                "layer": layer, **more}

    def stay(self, station, start, seconds, n=1):
        self.scan("arrive", station, start, n)
        self.scan("depart", station, start + seconds, n)

    def primed(self, start=100, n=1):
        self.scan("arrive", DIP, start, n)
        self.coat("e-coat", DIP, start + 5, "ED1", n)
        self.scan("depart", DIP, start + 30, n)
        self.stay(OVEN, start + 40, 60, n)
        return self

    def painted(self, start=100, n=1):
        """The clear coat is baked at start + 270, and the film is good at start + 300."""
        self.primed(start, n)
        self.coat("base", BASE, start + 110, "R1", n)
        self.coat("clear", CLEAR, start + 140, "K1", n)
        self.stay(BAKE, start + 170, 90, n)
        return self.film(start + 280, 110, n)

    def film(self, start, value, n=1):
        self.scan("arrive", CHECK, start, n)
        self.give("inspect", happenedAt=at(start + 15), startedAt=at(start + 5), station=CHECK, unitId=unit(n), results=[{"characteristic": "film-build", "value": value}])
        self.scan("depart", CHECK, start + 20, n)
        return self

    def end(self, n=1):
        self.give("end-order", orderId=f"WO-{n}")

    def stuck(self, why, n=1):
        self.refused(why, "end-order", orderId=f"WO-{n}")


def test_a_car_with_every_layer_may_leave():
    line = Line().painted()
    line.end()
    coats = _trace(line.plant, UNIT + unit(1))["coats"]
    assert [(c["layer"], c["batches"], c["coat"], c["confirmed"]) for c in coats] == [
        ("e-coat", [PAINT + "ED1"], 1, True), ("base", [PAINT + "R1"], 1, True), ("clear", [PAINT + "K1"], 1, True)]


def test_a_batch_tells_the_cars_that_got_it():
    line = Line(cars=2).painted().painted(500, 2)
    assert _trace(line.plant, PAINT + "ED1")["madeInto"] == {"confirmed": [UNIT + unit(1), UNIT + unit(2)], "candidate": []}


@pytest.mark.parametrize(("why", "changed"), [
    ("has no layer primer", {"layer": "primer"}),
    ("has no layer None", {"layer": None}),
    ("base is not applied at", {"station": CLEAR}),
    ("base is not applied at None", {"station": None, "startedAt": None}),
    ("letters, digits, dots", {"layer": "ba se"}),
    ("a first coat has none", {"repaintReason": "runs"}),
])
def test_a_wrong_coat_is_refused(why, changed):
    given = Line.painting("base", BASE, 300, "R1") | changed
    Line().primed().refused(why, "paint", **{k: v for k, v in given.items() if v is not None})


def test_a_layer_goes_over_the_ones_below_it():
    line = Line()
    line.refused("base goes over e-coat", "paint", **line.painting("base", BASE, 100, "R1"))
    line.primed().refused("clear goes over base", "paint", **line.painting("clear", CLEAR, 300, "K1"))


def test_a_coat_where_cars_are_scanned_lies_in_the_visit():
    line = Line()
    line.refused("was not in", "paint", **line.painting("e-coat", DIP, 100, "ED1"))
    line.scan("arrive", DIP, 100)
    line.refused("was not in", "paint", **line.painting("e-coat", DIP, 99, "ED1"))
    line.coat("e-coat", DIP, 105, "ED1")
    line.refused("work on the unit ended later", "depart", unitId=unit(1), station=DIP, scannedAt=at(124))
    line.scan("depart", DIP, 125)


def test_a_missing_layer_keeps_the_car():
    line = Line().primed()
    line.film(300, 110)
    line.stuck("base was not applied")


@pytest.mark.parametrize("seconds", [89, 90])
def test_a_layer_is_baked_long_enough(seconds):
    line = Line().primed()
    line.coat("base", BASE, 210, "R1")
    line.coat("clear", CLEAR, 240, "K1")
    line.stay(BAKE, 270, seconds)
    line.film(400, 110)
    if seconds == 90:
        line.end()
    else:
        line.stuck("clear was not baked for 90 s")


def test_time_in_another_oven_or_before_the_coat_does_not_count():
    line = Line().painted()
    line.coat("clear", CLEAR, 500, "K2", repaintReason="runs")
    line.stay(OVEN, 530, 300)
    line.film(900, 110)
    line.stuck("clear was not baked")


def test_the_time_of_another_car_in_the_oven_does_not_count():
    line = Line(cars=2).primed()
    line.coat("base", BASE, 300, "R1")
    line.coat("clear", CLEAR, 330, "K1")
    line.film(400, 110).painted(500, 2)
    line.stuck("clear was not baked")


def test_a_repaint_needs_the_layers_above_it_again():
    line = Line().painted()
    line.coat("base", BASE, 500, "R2", repaintReason="dust")
    line.stuck("clear was not applied after the last coat of base")
    line.coat("clear", CLEAR, 530, "K2", repaintReason="dust")
    line.stuck("clear was not baked")
    line.stay(BAKE, 560, 90)
    line.stuck("film-build was not inspected after the last coat")
    line.film(700, 112)
    line.end()
    assert [(c["layer"], c["coat"]) for c in _trace(line.plant, UNIT + unit(1))["coats"]] == [("e-coat", 1), ("base", 1), ("clear", 1), ("base", 2), ("clear", 2)]


@pytest.mark.parametrize("layers, doubtful", [(["clear"], True), (["e-coat", "base"], False), ([], False), (None, True)])
def test_only_the_layers_that_bear_on_a_characteristic_make_it_doubtful(layers, doubtful):
    line = Line(film={**FILM, **({} if layers is None else {"doubtedBy": {"parts": [], "coats": layers}})}).painted()
    line.coat("clear", CLEAR, 500, "K2", repaintReason="runs")
    line.stay(BAKE, 530, 90)
    line.stuck("film-build was not inspected after the last coat") if doubtful else line.end()


def test_a_second_coat_of_a_layer_has_a_reason():
    line = Line().painted()
    line.refused("a repaint has a reason", "paint", **line.painting("base", BASE, 500, "R2"))


def test_an_oven_holds_every_car_that_was_in_it():
    line = Line(cars=3)
    for n in (1, 2, 3):
        line.primed(100 + 30 * n, n)  # in the oven at 170..230, 200..260, 230..290
    line.give("report-incident", incidentId="oven-hot", source="test", equipment=OVEN, kind=min(line.plant.approved.incident["kinds"]), detectedAt=at(500),
              suspectFrom=at(180), suspectTo=at(230), evidenceRef="e")
    assert line.plant.hold("oven-hot")["units"] == [unit(1), unit(2)]


def test_a_full_oven_takes_no_more():
    line = Line(cars=4)
    for n in (1, 2, 3, 4):
        line.scan("arrive", DIP, 100 + 10 * n, n)
        line.scan("depart", DIP, 105 + 10 * n, n)
    for n in (1, 2, 3):
        line.scan("arrive", OVEN, 200 + n, n)
    line.refused("is occupied", "arrive", unitId=unit(4), station=OVEN, scannedAt=at(210))


@pytest.mark.parametrize(("why", "coats"), [
    ("at least one entry", []), ("exactly layer, stations", [{"layer": "base"}]), ("exactly layer, stations", ["base"]),
    ("letters, digits", [{"layer": "b c", "stations": [BASE]}]), ("listed twice", [COATS[1], COATS[1]]),
    ("applied somewhere", [{"layer": "base", "stations": []}]), ("applied at approved stations", [{"layer": "base", "stations": ["nowhere"]}]),
    ("baked where cars are scanned", [{**COATS[1], "cure": {"stations": [CLEAR], "seconds": 1}}]),
    ("baked where cars are scanned", [{**COATS[1], "cure": {"stations": [], "seconds": 1}}]),
    ("whole number above zero", [{**COATS[1], "cure": {"stations": [BAKE], "seconds": 0}}]),
    ("whole number above zero", [{**COATS[1], "cure": {"stations": [BAKE], "seconds": True}}]),
    ("exactly stations and seconds", [{**COATS[1], "cure": {"stations": [BAKE]}}]),
])
def test_a_wrong_list_of_layers_is_refused(why, coats):
    Line().refused(why, "define-product", model="suv", operations=OPERATIONS, coats=coats)


def test_new_layers_are_a_new_revision():
    line = Line()
    line.refused("changes nothing", "define-product", model="sedan", operations=OPERATIONS, inspections=[FILM], coats=COATS)
    line.give("define-product", model="sedan", operations=OPERATIONS, inspections=[FILM], coats=COATS[:2])
    assert line.plant.products["sedan"]["revision"] == 2
    line.painted().end()  # the order keeps the layers it was made with


def test_the_coats_follow_a_corrected_skid():
    line = Line(cars=2)
    line.primed(100, 1).primed(150, 2)
    for n in (1, 2):
        line.coat("base", BASE, 280 + 30 * n, f"R{n}", n)
    line.give("correct-carriers", happenedAt=at(300), carried=[{"carrier": "urn:sindri:skid:K1", "unit": UNIT + unit(2)}, {"carrier": "urn:sindri:skid:K2", "unit": UNIT + unit(1)}])
    coats = {n: [(c["layer"], c["batches"], c["coat"]) for c in _trace(line.plant, UNIT + unit(n))["coats"]] for n in (1, 2)}
    assert coats == {1: [("e-coat", [PAINT + "ED1"], 1), ("base", [PAINT + "R2"], 1)], 2: [("e-coat", [PAINT + "ED1"], 1), ("base", [PAINT + "R1"], 1)]}


def test_only_a_coat_with_a_layer_needs_the_newer_schema():
    line = Line().painted()
    kinds = {bool(d["data"].get("sindri:paint", {}).get("layer")): d["dataschema"] for _, raw in export.events(line.entries, "line2")
             if "sindri:paint" in (d := json.loads(raw))["data"]}
    assert kinds == {True: "urn:sindri:schema:genealogy:1.5.0"}


def test_a_restart_gives_the_same_answers():
    line = Line().painted()
    again = Plant(shop())
    for entry in line.entries:
        again.apply(entry["command"], entry["records"])
    assert _trace(again, UNIT + unit(1)) == _trace(line.plant, UNIT + unit(1))
