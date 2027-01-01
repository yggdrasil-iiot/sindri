"""One shift on line 2: eight orders, sixteen visits, three incidents."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.line import LINE2, MATERIALS, STATION, folder, process, read, sindri


@pytest.fixture
def shift(tmp_path):
    assert sindri(tmp_path / "data", "apply", *LINE2) == 0
    assert sindri(tmp_path / "data", "export", "--out", tmp_path / "out") == 0
    return tmp_path


def test_the_shift_gives_32_occupancy_events_and_5_incident_revisions(shift):
    events = read(shift / "out/occupancy.jsonl")
    incidents = read(shift / "out/incidents.jsonl")
    assert (len(events), len(incidents)) == (32, 5)
    first, second = events[0]["data"], events[1]["data"]
    assert first == {
        "eventId": "mes-line2-00000001", "action": "OBSERVE", "bizStep": "urn:epcglobal:cbv:bizstep:arriving", "source": "mes-line2",
        "readPoint": STATION + "1", "unitId": "UNIT0000000000001", "visitSeq": 1, "eventTime": 1794183000000, "recordTime": 1794183000000}
    assert second["arrivalEventId"] == first["eventId"] and second["visitSeq"] == 1
    assert events[0]["time"] == "2026-11-09T00:10:00.000Z" and events[0]["knownat"] == "2026-11-09T00:10:00.000Z"
    assert [(i["data"]["incidentId"], i["data"]["revision"], i["data"]["status"]) for i in incidents] == [
        ("inc-2", 1, "open"), ("inc-1", 1, "closed"), ("inc-3", 1, "closed"), ("inc-2", 2, "closed"), ("inc-3", 2, "withdrawn")]
    assert {i["data"]["stationRef"] for i in incidents} == {STATION + "1"}


def test_event_ids_sort_in_the_order_of_recording(shift):
    ids = [e["data"]["eventId"] for e in read(shift / "out/occupancy.jsonl")]
    assert ids == sorted(set(ids))


def test_ten_runs_give_the_same_bytes(tmp_path):
    def run(n):
        data, out = tmp_path / f"data{n}", tmp_path / f"out{n}"
        for step in (("apply", *LINE2, MATERIALS), ("export", "--out", out)):
            done = process(data, *step)
            assert done.returncode == 0, done.stderr
        return folder(data) | folder(out)

    with ThreadPoolExecutor(5) as pool:
        first, *others = pool.map(run, range(10))
    assert set(first) == {"journal.jsonl", "occupancy.jsonl", "incidents.jsonl", "genealogy.jsonl", "counter-breaks.jsonl"}
    assert [name for name in first if not first[name]] == ["counter-breaks.jsonl"]
    assert len(others) == 9 and all(other == first for other in others)


def test_applying_again_records_nothing(shift, capsys):
    before = folder(shift / "data")
    capsys.readouterr()
    assert sindri(shift / "data", "apply", *LINE2) == 0
    assert capsys.readouterr().out == ""
    assert folder(shift / "data") == before


def test_hold_names_the_six_units_that_were_in_the_station(shift, capsys):
    capsys.readouterr()
    assert sindri(shift / "data", "hold", "inc-1") == 0
    assert json.loads(capsys.readouterr().out)["units"] == [f"UNIT{n:013d}" for n in range(1, 7)]
    assert sindri(shift / "data", "hold", "inc-3") == 0
    assert json.loads(capsys.readouterr().out)["units"] == [], "a withdrawn incident holds nothing"
