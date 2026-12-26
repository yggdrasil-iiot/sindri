"""Skids and paint. The answers are written by hand from examples/paint.jsonl.

Bodies 1, 2 and 3 are loaded on skids 1, 2 and 3 and painted. Reader 1 agrees with the record. Then
bodies 1 and 2 change places without anyone noticing, skid 1 is painted again, and reader 2 sees it.
"""

import json

import pytest
from jsonschema import Draft202012Validator

from sindri.plant import Refused
from tests.line import MATERIALS, ROOT, STATION, read, sindri
from tests.test_genealogy import unit
from tests.test_rules import Line, at, refused

PAINT, CORRECTION = ROOT / "examples/paint.jsonl", ROOT / "examples/paint-correction.jsonl"
BEFORE = {1: ({"C1", "R1"}, {"R2"}), 2: ({"C2", "B1"}, {"R2"}), 3: ({"C1", "C2"}, {"R1", "R2"})}
AFTER = {1: ({"C1", "R1"}, set()), 2: ({"C2", "B1", "R2"}, set()), 3: ({"C1", "C2"}, {"R1", "R2"})}
T1, T2 = STATION + "1:nutrunner1", STATION + "1:nutrunner2"


def skid(n):
    return f"urn:sindri:skid:SK0{n}"


def paint(name):
    return "urn:sindri:paint:" + name


def answers(plant):
    found = {}
    for n in (1, 2, 3):
        made_of = {m.rsplit(":", 1)[1]: sure for m, sure in plant.genealogy.made_of(unit(n)).items() if ":panel:" not in m}
        found[n] = {m for m, sure in made_of.items() if sure}, {m for m, sure in made_of.items() if not sure}
    return found


class Shop(Line):
    """A line that has followed the example file, or a part of it."""

    def __init__(self, *paths, skip=()):
        super().__init__()
        for path in paths:
            for command in read(path):
                if command["op"] not in skip:
                    self.plant.apply(command, self.plant.decide(command))


@pytest.fixture
def shop():
    return Shop(PAINT)


def test_a_swap_lowers_only_the_paint_that_went_through_the_skid(shop):
    assert answers(shop.plant) == BEFORE
    readings = [e["data"].get("disposition") for e in recorded(PAINT) if "sindri:identity" in e["data"]]
    assert readings == [None] * 3 + ["mismatch_instance"] * 2 + [None]


def recorded(path):
    line = Line()
    return [r for c in read(path) for r in give(line.plant, c) if r["type"] == "genealogy"]


def give(plant, command):
    records = plant.decide(command)
    plant.apply(command, records)
    return records


def test_without_the_readings_the_swap_is_not_noticed():
    plant = Shop(PAINT, skip=("read-identity",)).plant
    assert answers(plant) == {1: ({"C1", "R1", "R2"}, set()), 2: ({"C2", "B1"}, set()), 3: BEFORE[3]}


@pytest.mark.parametrize("first", [1, 2])
def test_both_bodies_may_have_the_coat_whichever_skid_was_read_first(first):
    """Bodies 1 and 2 are on each other's skid when both skids are painted. The reading of one skid also tells that its
    body is not on the other; that must not hide what the other skid's own reading saw."""
    plant = Line().plant
    for command in read(PAINT)[:21]:
        give(plant, command)
    give(plant, {"commandId": "paint-b", "receivedAt": at(61), "op": "paint", "happenedAt": at(61), "carrier": skid(2), "batches": [paint("B1")],
                 "repaintReason": "runs"})
    for seconds, n in ((71, first), (72, 3 - first)):
        give(plant, {"commandId": f"read-{n}", "receivedAt": at(seconds), "op": "read-identity", "happenedAt": at(seconds), "carrier": skid(n),
                     "unit": unit(3 - n), "readingRef": f"reader-2:{n}"})
    assert answers(plant) == {1: ({"C1", "R1"}, {"R2", "B1"}), 2: ({"C2", "B1"}, {"R2"}), 3: BEFORE[3]}


def test_the_correction_moves_the_coat_and_keeps_the_wrong_events(shop):
    records = [r["data"] for r in give(shop.plant, read(CORRECTION)[0])]
    assert answers(shop.plant) == AFTER
    wrong, right = [e for e in records if "errorDeclaration" in e], [e for e in records if "errorDeclaration" not in e]
    ids = [e["eventID"] for e in right]
    assert len(set(ids)) == len(ids) and {i for e in wrong for i in e["errorDeclaration"]["correctiveEventIDs"]} <= set(ids)
    assert [(e["parentID"], e["childEPCs"][0]) for e in wrong if e["type"] == "AggregationEvent"] == [(skid(1), unit(1)), (skid(2), unit(2))]
    coat, = (e for e in right if "sindri:paint" in e)
    assert coat["epcList"] == [unit(2)] and coat["eventTime"] == at(61)
    assert coat["sindri:paint"] == {"carrier": skid(1), "batches": [paint("R2")], "colour": "red", "coat": 2, "repaintReason": "runs"}


def test_from_a_batch_to_the_bodies_and_the_coats_of_a_body(tmp_path, capsys):
    assert sindri(tmp_path, "apply", PAINT) == 0
    capsys.readouterr()
    assert sindri(tmp_path, "trace", paint("R2")) == 0
    assert json.loads(capsys.readouterr().out)["madeInto"] == {"confirmed": [], "candidate": [unit(1), unit(2), unit(3)]}
    assert sindri(tmp_path, "trace", unit(1)) == 0
    coats = json.loads(capsys.readouterr().out)["coats"]
    assert [(c["coat"], c["batches"], c["confirmed"], c.get("repaintReason")) for c in coats] == [
        (1, [paint("R1")], True, None), (2, [paint("R2")], False, "runs")]


def test_the_corrected_journal_gives_the_same_answers_and_files_again(tmp_path):
    for name in ("a", "b"):
        assert sindri(tmp_path / name, "apply", PAINT) == 0
        assert sindri(tmp_path / name, "apply", PAINT, CORRECTION) == 0
        assert sindri(tmp_path / name, "export", "--out", tmp_path / name / "out") == 0
    first, second = ((tmp_path / name / "out/genealogy.jsonl").read_bytes() for name in ("a", "b"))
    assert first == second
    events = [json.loads(line) for line in first.splitlines()]
    assert {e["dataschema"] for e in events} == {"urn:sindri:schema:genealogy:1.1.0"}
    assert {e["data"]["type"] for e in events} == {"ObjectEvent", "AggregationEvent", "TransformationEvent"}
    entries = read(tmp_path / "a/journal.jsonl")[1:]
    again = Line().plant
    for entry in entries:
        again.apply(entry["command"], entry["records"])
    assert answers(again) == AFTER


def test_events_of_the_first_version_are_events_of_this_one():
    old, new = (Draft202012Validator(json.loads((ROOT / f"sindri/schemas/genealogy-{v}.schema.json").read_text())) for v in ("1.0.0", "1.1.0"))
    for record in recorded(MATERIALS):
        assert old.is_valid(record["data"]) and new.is_valid(record["data"])


def test_no_event_names_a_place():
    schema = Draft202012Validator(json.loads((ROOT / "sindri/schemas/genealogy-1.1.0.schema.json").read_text()))
    for record in recorded(PAINT):
        assert schema.is_valid(record["data"])
        for place in ("readPoint", "bizLocation"):
            assert not schema.is_valid({**record["data"], place: {"id": STATION + "1"}})


# At the end of the example every skid is empty again; skid 1 is loaded with body 1 at second 90.
@pytest.fixture
def loaded(shop):
    shop.do("load-carrier", happenedAt=at(90), carrier=skid(1), unit=unit(1))
    return shop


@pytest.mark.parametrize("op, fields, why", [
    ("load-carrier", {"carrier": skid(1), "unit": unit(3)}, "carries another body"),
    ("load-carrier", {"carrier": skid(2), "unit": unit(1)}, "is on another skid"),
    ("load-carrier", {"carrier": skid(2), "unit": unit(9)}, "did not exist yet"),
    ("load-carrier", {"carrier": skid(2), "unit": unit(3), "happenedAt": at(80)}, "something later is recorded"),
    ("load-carrier", {"carrier": unit(2), "unit": unit(3)}, "genealogy"),
    ("load-carrier", {"carrier": ["x"], "unit": unit(3)}, "genealogy"),
    ("unload-carrier", {"carrier": skid(2)}, "carried nothing"),
    ("unload-carrier", {"carrier": skid(1), "happenedAt": at(90)}, "something later is recorded"),
    ("paint", {"carrier": skid(2), "batches": [paint("R1")]}, "carried nothing"),
    ("paint", {"carrier": skid(1), "batches": [paint("R9")], "repaintReason": "runs"}, "was not received yet"),
    ("paint", {"carrier": skid(1), "batches": ["urn:sindri:coil:C1"], "repaintReason": "runs"}, "was not received yet"),
    ("paint", {"carrier": skid(1), "batches": [paint("R1"), paint("B1")], "repaintReason": "runs"}, "differ in colour"),
    ("paint", {"carrier": skid(1), "batches": [paint("R1"), paint("R1")], "repaintReason": "runs"}, "genealogy"),
    ("paint", {"carrier": skid(1), "batches": [], "repaintReason": "runs"}, "batches is a list"),
    ("paint", {"carrier": skid(1), "batches": [paint("R1")]}, "a repaint has a reason"),
    ("paint", {"carrier": skid(1), "batches": [paint("R1")], "unit": unit(1)}, "takes exactly"),
    ("paint", {"carrier": skid(1), "batches": [paint("R1")], "readPoint": STATION + "1"}, "takes exactly"),
    ("receive-paint", {"batch": paint("R1"), "colour": "red"}, "is already recorded"),
    ("receive-paint", {"batch": paint("R3"), "colour": "a\u00e9"}, "colour is"),
    ("read-identity", {"carrier": skid(1), "unit": unit(9), "readingRef": "r"}, "did not exist yet"),
    ("read-identity", {"carrier": skid(1), "unit": unit(1), "readingRef": ""}, "genealogy"),
    ("withdraw-reading", {"eventId": "urn:sindri:event:line2:00000001"}, "not a valid reading"),
    ("correct-carriers", {"carried": [{"carrier": skid(1), "unit": unit(1)}]}, "already recorded with"),
    ("correct-carriers", {"carried": [{"carrier": skid(2), "unit": unit(1)}]}, "carried nothing"),
    ("correct-carriers", {"carried": [{"carrier": skid(1), "unit": unit(9)}]}, "did not exist yet"),
    ("correct-carriers", {"carried": []}, "carried is a list"),
    ("correct-carriers", {"carried": [{"carrier": skid(1), "unit": unit(2)}] * 2}, "named twice"),
    ("correct-carriers", {"happenedAt": at(55), "carried": [{"carrier": skid(1), "unit": unit(2)}]}, "would be on two skids"),
    ("correct-carriers", {"happenedAt": at(45), "carried": [{"carrier": skid(1), "unit": unit(2)}, {"carrier": skid(2), "unit": unit(1)}]},
     "a reading contradicts"),
])
def test_refused_on_skids(loaded, op, fields, why):
    before = json.dumps(answers(loaded.plant), default=sorted), len(loaded.plant.genealogy.events), len(loaded.plant.genealogy.carriers.loads)
    time = {} if op in ("withdraw-reading",) else {"happenedAt": at(100)}
    refused(loaded, loaded.command(op, **time | fields), why)
    assert (json.dumps(answers(loaded.plant), default=sorted), len(loaded.plant.genealogy.events), len(loaded.plant.genealogy.carriers.loads)) == before


def test_a_first_coat_has_no_reason():
    shop = Shop(PAINT, skip=("paint",))
    shop.do("load-carrier", happenedAt=at(90), carrier=skid(1), unit=unit(1))
    refused(shop, shop.command("paint", happenedAt=at(100), carrier=skid(1), batches=[paint("R1")], repaintReason="runs"), "a first coat has none")


def test_a_late_coat_belongs_to_the_body_of_that_time(loaded):
    coat, = loaded.do("paint", happenedAt=at(77), carrier=skid(2), batches=[paint("B1")], repaintReason="scratch")
    assert coat["epcList"] == [unit(2)] and coat["sindri:paint"]["coat"] == 2


def test_a_load_that_was_wrong_from_the_start(loaded):
    loaded.do("paint", happenedAt=at(95), carrier=skid(1), batches=[paint("B1")], repaintReason="runs")
    records = loaded.do("correct-carriers", happenedAt=at(90), carried=[{"carrier": skid(1), "unit": unit(3)}])
    assert [(e.get("action"), "errorDeclaration" in e) for e in records] == [("OBSERVE", True), ("ADD", True), ("ADD", False), ("OBSERVE", False)]
    assert records[-1]["epcList"] == [unit(3)] and records[-1]["sindri:paint"]["coat"] == 2
    loaded.do("unload-carrier", happenedAt=at(99), carrier=skid(1))
    assert loaded.plant.genealogy.carriers.loads[-1].unit == unit(3)


def test_a_withdrawn_reading_no_longer_counts(shop):
    wrong = [i for i, e in shop.plant.genealogy.carriers.readings.items() if e.get("disposition")]
    for event_id in wrong:
        shop.do("withdraw-reading", eventId=event_id)
    assert answers(shop.plant) == {1: ({"C1", "R1", "R2"}, set()), 2: ({"C2", "B1"}, set()), 3: BEFORE[3]}


def test_a_body_on_a_skid_recorded_as_empty_is_a_mismatch(shop):
    reading, = shop.do("read-identity", happenedAt=at(100), carrier=skid(1), unit=unit(1), readingRef="r")
    assert reading["disposition"] == "mismatch_instance" and "recordedUnit" not in reading["sindri:identity"]


# -- two car models ----------------------------------------------------------------------------------

def operations(first="TP-10", second="TP-20"):
    return [{"equipment": T1, "joiningProcessId": first}, {"equipment": T2, "joiningProcessId": second}]


def test_an_order_keeps_the_model_and_the_revision_it_was_checked_against(shop):
    order, = shop.do("create-order", orderId="WO-1", unitId=unit(1)[-17:], model="sedan", operations=operations()[::-1])
    assert (order["model"], order["productRevision"]) == ("sedan", 1)
    product, = shop.do("define-product", model="sedan", operations=operations("TP-11"))
    assert product["revision"] == 2
    released, = shop.do("release-order", orderId="WO-1")
    assert released["productRevision"] == 1 and released["operations"] == operations()[::-1]


@pytest.mark.parametrize("n, fields, why", [
    (1, {"model": "wagon", "operations": operations("TP-17")}, "is sedan, not wagon"),
    (1, {"model": "sedan", "operations": operations("TP-17")}, "are not those of sedan"),
    (1, {"model": "sedan", "operations": operations()[:1]}, "are not those of sedan"),
    (1, {"model": "sedan"}, "are not those of sedan"),
    (1, {"model": "coupe", "operations": operations()}, "no product coupe"),
    (9, {"model": "sedan", "operations": operations()}, "not recorded as a body"),
    (1, {"operations": operations()}, "its order names the model"),
    (1, {"model": ["sedan"]}, "model is"),
])
def test_an_order_that_does_not_fit_the_car(shop, n, fields, why):
    refused(shop, shop.command("create-order", orderId="WO-1", unitId=unit(n)[-17:], **fields), why)


def test_a_product_definition_that_changes_nothing(shop):
    refused(shop, shop.command("define-product", model="sedan", operations=operations()[::-1]), "changes nothing")
    refused(shop, shop.command("define-product", model="sedan", operations=[{"equipment": "x", "joiningProcessId": "TP-1"}]), "not an approved tool")


def test_only_a_body_without_an_order_gets_a_model(shop):
    def made(output, **extra):
        return {"happenedAt": at(100), "inputEPCList": ["urn:sindri:coil:C1"], "inputQuantityList": [], "outputEPCList": [output],
                "outputQuantityList": [], "model": "sedan"} | extra
    refused(shop, shop.command("transform", **made("urn:sindri:panel:P9")), "only bodies have a model")
    shop.do("create-order", orderId="WO-9", unitId=unit(9)[-17:])
    refused(shop, shop.command("transform", **made(unit(9))), "already has an order")
    with pytest.raises(Refused, match="only bodies"):
        shop.do("transform", **made(unit(8), outputEPCList=[], outputQuantityList=[{"epcClass": "urn:sindri:lot:L", "quantity": 1}]))
