"""Work before assembly, with its place and its time, on a release that holds the press, body and paint shops.

Coil 1 becomes panels A and B, coil 2 a lot of two. Body 1 gets panel A, body 2 a piece of the lot, body 3 panel B and the
other piece. The bodies are painted one after another. The answers are written by hand from ``WORK``."""

import json

import pytest
from jsonschema import Draft202012Validator

from sindri import approved
from sindri.plant import Plant, Refused
from tests.line import ROOT, STATION, folder, main

PLANT = ROOT / "fixtures/plant"
PRESS, WELD = "synthetic-site:press-line:press-cell", "synthetic-site:body-line:weld-cell"
BOOTH, OVEN = "synthetic-site:paint-line:paint-booth", "synthetic-site:paint-line:paint-oven"
COIL, PANEL, LOT, UNIT, SKID, PAINT, LOC = (f"urn:sindri:{k}:" for k in ("coil", "panel", "lot", "unit", "skid", "paint", "loc"))


def at(seconds):
    return f"2026-11-09T00:{seconds // 60:02d}:{seconds % 60:02d}.000Z"


def unit(n):
    return f"UNIT{n:013d}"


def made(end, inputs, outputs, lots_in=(), lots_out=(), **more):
    def lots(given):
        return [{"epcClass": LOT + name, "quantity": n} for name, n in given]
    return end, "transform", {"inputEPCList": inputs, "inputQuantityList": lots(lots_in), "outputEPCList": outputs, "outputQuantityList": lots(lots_out), **more}


def place(station, start):
    return {"station": station, "startedAt": at(start)}


def weld(n, start, inputs, lots_in=(), end=None, **more):
    return made(end or start + 60, inputs, [UNIT + unit(n)], lots_in, **{**place(WELD, start), **more})


def coat(n, start, *batches, **more):
    return start + 60, "paint", {"carrier": f"{SKID}SK{n}", "batches": [PAINT + b for b in batches], **place(BOOTH, start), **more}


WORK = [
    (0, "receive-coils", {"epcList": [COIL + "C1", COIL + "C2"]}),
    (0, "receive-paint", {"batch": PAINT + "R1", "colour": "red"}),
    (0, "receive-paint", {"batch": PAINT + "R2", "colour": "red"}),
    made(100, [COIL + "C1"], [PANEL + "A", PANEL + "B"], **place(PRESS, 60)),
    made(200, [COIL + "C2"], [], lots_out=[("M", 2)], **place(PRESS, 160)),
    weld(1, 300, [PANEL + "A"]),
    weld(2, 400, [], [("M", 1)]),
    weld(3, 500, [PANEL + "B"], [("M", 1)]),
    *((600, "load-carrier", {"carrier": f"{SKID}SK{n}", "unit": UNIT + unit(n)}) for n in (1, 2, 3)),
    coat(1, 700, "R1"), coat(2, 800, "R1", "R2"), coat(3, 900, "R2")]


class Shop:
    def __init__(self, *work):
        self.plant = Plant(approved.load(PLANT, PLANT / "approval.dsse.json", PLANT / "trusted-keys.jsonl"))
        self.count, self.records = 0, []
        for end, op, fields in work or WORK:
            self.records += self.give(op, end, happenedAt=at(end), **fields)

    def give(self, op, received, **fields):
        self.count += 1
        command = {"commandId": f"c-{self.count}", "receivedAt": at(received), "op": op, **fields}
        records = self.plant.decide(command)
        self.plant.apply(command, records)
        return records

    def hold(self, equipment, start, end, name="i"):
        self.give("report-incident", 2000, incidentId=name, source="qc", equipment=equipment, kind="gauge-drift", detectedAt=at(1000),
                  suspectFrom=at(start), suspectTo=None if end is None else at(end), evidenceRef="urn:x")
        return self.answer(name)

    def answer(self, name="i"):
        found = self.plant.hold(name)
        return tuple([int(u[-13:]) for u in found[k]] for k in ("confirmed", "candidate"))


def without(n):
    """WORK with the place of its n-th entry left out."""
    end, op, fields = WORK[n]
    return [*WORK[:n], (end, op, {k: v for k, v in fields.items() if k not in ("station", "startedAt")}), *WORK[n + 1:]]


def test_an_event_says_where_and_since_when_and_names_its_schema(tmp_path):
    def sindri(*verb):
        return main(["--data", str(tmp_path / "data"), "--release", str(PLANT), "--approval", str(PLANT / "approval.dsse.json"),
                     "--trusted-keys", str(PLANT / "trusted-keys.jsonl"), *map(str, verb)])
    commands = [{"commandId": f"c-{i}", "receivedAt": at(end), "happenedAt": at(end), "op": op, **fields} for i, (end, op, fields) in enumerate(WORK)]
    (tmp_path / "work").write_text("".join(json.dumps(c) + "\n" for c in commands), encoding="utf-8")
    assert sindri("apply", tmp_path / "work") == 0 and sindri("export", "--out", tmp_path / "out") == 0
    events = [json.loads(line) for line in folder(tmp_path / "out")["genealogy.jsonl"].splitlines()]
    press = events[3]["data"]
    assert (press["readPoint"], press["sindri:startTime"], press["eventTime"]) == ({"id": LOC + PRESS}, at(60), at(100))
    for e in events:
        version = "1.2.0" if "readPoint" in e["data"] else "1.1.0"
        assert e["dataschema"] == f"urn:sindri:schema:genealogy:{version}"
        Draft202012Validator(json.loads((ROOT / f"sindri/schemas/genealogy-{version}.schema.json").read_text())).validate(e["data"])
    assert {e["dataschema"][-5:] for e in events} == {"1.1.0", "1.2.0"}


def test_the_body_was_in_the_cell_while_it_was_made():
    visits = [r["data"] for r in Shop().records if r["type"] == "occupancy"]
    assert [(v["unitId"], v["readPoint"], v["bizStep"].rsplit(":", 1)[1], v["visitSeq"]) for v in visits] == [
        (unit(n), WELD, step, n) for n in (1, 2, 3) for step in ("arriving", "departing")]
    assert visits[1]["arrivalEventId"] == visits[0]["eventId"] and visits[1]["eventTime"] - visits[0]["eventTime"] == 60_000


@pytest.mark.parametrize("start, end, sure, maybe", [
    (60, 100, [1, 3], []),
    (160, 200, [2, 3], []),      # every piece of the lot was made then
    (100, 160, [], []),          # one ended when it began, the other began when it ended
    (99, 160, [], [1, 3]),
    (90, 200, [2, 3], [1]),      # 3 has a suspect piece for certain, whatever its panel is
    (0, 101, [1, 3], []),
    (190, None, [], [2, 3]),
    (150, 900, [2, 3], []),      # the bodies welded then were not made in the press
])
def test_a_press_incident_follows_the_work_to_the_bodies(start, end, sure, maybe):
    assert Shop().hold(PRESS + ":press1", start, end) == (sure, maybe)


@pytest.mark.parametrize("start, end, sure, maybe", [
    (700, 760, [1], []), (800, 860, [2], []),  # two batches do not make the place less certain
    (760, 800, [], []), (820, 960, [3], [2]), (700, None, [1, 2, 3], [])])
def test_a_booth_incident_names_the_bodies_painted_then(start, end, sure, maybe):
    assert Shop().hold(BOOTH, start, end) == (sure, maybe)


def test_a_repaint_does_not_undo_the_first_coat():
    shop = Shop(*WORK, coat(1, 1000, "R2", repaintReason="runs"))
    assert shop.hold(BOOTH, 700, 760) == ([1], [])


def test_a_swap_that_was_read_makes_both_bodies_candidates_until_it_is_corrected():
    shop = Shop()
    for skid, body in ((1, 2), (2, 1)):
        shop.give("read-identity", 1100, happenedAt=at(1100), carrier=f"{SKID}SK{skid}", unit=UNIT + unit(body), readingRef="r")
    assert shop.hold(BOOTH, 700, 760) == ([], [1, 2])
    records = shop.give("correct-carriers", 2100, happenedAt=at(600), carried=[{"carrier": f"{SKID}SK1", "unit": UNIT + unit(2)},
                                                                                {"carrier": f"{SKID}SK2", "unit": UNIT + unit(1)}])
    coats = [r["data"] for r in records if "sindri:paint" in r["data"]]
    assert len(coats) == 4 and all(c["readPoint"] == {"id": LOC + BOOTH} and "sindri:startTime" in c for c in coats)
    assert shop.answer() == ([2], [])


def test_work_recorded_without_a_place_is_a_candidate_for_its_kind_of_station():
    assert Shop(*without(4)).hold(PRESS, 160, 250) == ([], [2, 3])
    assert Shop(*without(11)).hold(BOOTH, 700, 900) == ([2], [1])
    assert Shop(*without(11)).hold(PRESS, 60, 900) == ([1, 2, 3], []), "a coat is no press work"


def test_a_cell_incident_holds_who_was_in_the_cell():
    shop = Shop()
    shop.give("report-incident", 2000, incidentId="r", source="qc", equipment=WELD + ":weld-robot1", kind="tool-check-failed", detectedAt=at(1000),
              suspectFrom=at(360), suspectTo=at(500), evidenceRef="urn:x")
    assert shop.plant.hold("r") == {"units": [unit(2)]}


def test_no_records_is_not_an_answer():
    with pytest.raises(Refused, match="no work is recorded at .*paint-oven"):
        Shop().hold(OVEN, 700, 900)


def test_a_withdrawn_incident_holds_nothing():
    shop = Shop()
    assert shop.hold(PRESS, 60, 100) == ([1, 3], [])
    shop.give("withdraw-incident", 2001, incidentId="i")
    assert shop.answer() == ([], [])


@pytest.mark.parametrize("work, why", [
    (made(1100, [COIL + "C1"], [PANEL + "Z"], station=PRESS), "given together"),
    (made(1100, [COIL + "C1"], [PANEL + "Z"], startedAt=at(1000)), "given together"),
    (made(1100, [COIL + "C1"], [PANEL + "Z"], **place(PRESS, 1100)), "ended before it began"),
    (made(1100, [COIL + "C1"], [PANEL + "Z"], **place(PRESS + ":press1", 1000)), "not an approved station for this work"),
    (made(1100, [COIL + "C1"], [PANEL + "Z"], **place(STATION + "1", 1000)), "not an approved station for this work"),
    (weld(4, 540, [COIL + "C1"]), "before an earlier visit ended"),
    (made(1100, [COIL + "C1"], [UNIT + unit(4), PANEL + "Z"], **place(WELD, 1000)), "one body at a time"),
    (made(1100, [COIL + "C1"], [UNIT + unit(4)]), "bodies are recorded with their station"),
    (coat(1, 1000, "R1", station=STATION + "1", repaintReason="x"), "not an approved station for this work")])
def test_refused_work(work, why):
    shop, (end, op, fields) = Shop(), work
    with pytest.raises(Refused, match=why):
        shop.give(op, max(end, 1000), happenedAt=at(end), **fields)


def test_only_the_line_takes_scans_and_orders():
    shop = Shop()
    with pytest.raises(Refused, match="not an approved station of the line"):
        shop.give("arrive", 1100, unitId=unit(1), station=BOOTH, scannedAt=at(1100))
    with pytest.raises(Refused, match="not an approved tool of a station of the line"):
        shop.give("define-product", 1100, model="sedan", operations=[{"equipment": WELD + ":weld-robot1", "joiningProcessId": "TP-1"}])
    departure = next(r["data"] for r in shop.records if r["data"].get("bizStep", "").endswith(":departing"))
    with pytest.raises(Refused, match="the end of the work that made the body"):
        shop.give("correct-departure", 1100, eventId=departure["eventId"], scannedAt=at(1099))
    shop.give("define-product", 1100, model="sedan", operations=[{"equipment": STATION + "1:nutrunner1", "joiningProcessId": "TP-1"}])
