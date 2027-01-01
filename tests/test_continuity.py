"""Whether one component counted at both checks: every reason that gives a number, holds it back or calls it unverified."""

import hashlib
import json
import random
from pathlib import Path

import pytest

from sindri import continuity
from sindri.plant import load_schema, stamp
from tests.line import STATION
from tests.test_checks import OTHER, TOOL, Line, reading
from tests.test_shops import at, unit

CASES = json.loads((Path(__file__).parent / "counter-cases.json").read_bytes())["cases"]
ROWS = {1: "there are not two good counts", 2: "a break of the count is reported", 3: "more than one component was there",
        4: "the counts or the times of reading are out of order"}


@pytest.fixture
def line(tmp_path):
    return Line(tmp_path)


def report(line, start, end, equipment=TOOL, asset="NR-0117", **changed):
    """Returns the id of the break, None if it was refused."""
    given = {"equipment": equipment, "asset": asset, "happenedFrom": at(start), "happenedTo": at(end), "why": "the controller was replaced", "reportedBy": "maintenance", "evidenceRef": "urn:wo:7"}
    return None if line.give("report-counter-break", **given | changed) else line.exported("counter-breaks")[-1]["data"]["breakId"]


def withdraw(line, break_id, **changed):
    return line.give("withdraw-counter-break", **{"breakId": break_id, "withdrawnBy": "maintenance", "why": "it was another tool"} | changed)


def checked(line, s):
    counter = None if s["count"] is None else {"operationCycles": s["count"], "readAt": at(s["read"]), "quality": s.get("quality", "good"), "source": "urn:m:1"}
    read = reading(s["observed"], uri=s["uri"], serial=s["serial"], unread=s.get("unread", ())) if s.get("reading", True) else None
    return line.check(s["start"], good=s["passed"], happenedAt=at(s["end"]), receivedAt=at(s["recorded"]), equipment=OTHER if s.get("equipment") == 2 else TOOL, asset=s.get("asset", "NR-0117"), counter=counter, reading=read)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_what_the_two_counts_say(line, case):
    checks, breaks, passed, failed = [], [], None, None
    for s in case["steps"]:
        match s["op"]:
            case "check":
                checks.append(checked(line, s))
                failed = checks[-1] if s["start"] == 500 and not s["passed"] else failed
                passed = checks[-1] if s["start"] == 100 and s["passed"] else passed
                assert checks[-1]
            case "withdraw-check":
                assert line.give("withdraw-check", eventId=checks[s["check"] - 1], withdrawnBy="quality", why="it was another tool", receivedAt=at(s["recorded"])) == 0
            case "break":
                breaks.append(report(line, s["from"], s["to"], OTHER if s.get("equipment") == 2 else TOOL, s.get("asset", "NR-0117"), receivedAt=at(s["recorded"])))
                assert breaks[-1]
            case "withdraw-break":
                assert withdraw(line, breaks[s["break"] - 1], receivedAt=at(s["recorded"])) == 0
    assert [line.incident(100, 505), line.link(failed)] == [0, 0]
    said = line.checks()
    assert said["passedCheck"] == passed
    assert (said["operationCycles"], said["unverifiedCycles"] and said["unverifiedCycles"]["value"]) == (case["operationCycles"], case["unverifiedCycles"]), said
    assert said.get("why", "").startswith(ROWS.get(case["row"], "")) and ("why" in said) == (case["row"] in ROWS)
    assert bool(said["contradictions"]) == (case["row"] in (3, 4)), "here each of them is the reason that decides"


def test_every_reason_is_named(line):
    """Everything that is found is said, whichever reason decides."""
    good = line.check(100, cycles=20)
    bad = line.check(500, good=False, cycles=10, reading=reading(499, uri="urn:tool:B", serial="S-2"))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    broken = report(line, 200, 210)
    said = line.checks()
    assert said["why"] == f"a break of the count is reported for this tool or this place in that time: {broken}"
    assert said["contradictions"] == [f"productInstanceUri is not the same: urn:tool:A at {good}, urn:tool:B at {bad}", f"serialNumber is not the same: S-1 at {good}, S-2 at {bad}",
                                      f"the count went back: 20 at {good}, then 10 at {bad}"]


def test_why_it_is_not_known(line):
    good = line.check(100, cycles=20, reading=reading(None, uri=None, maker="ACME", model=None))
    bad = line.check(500, good=False, cycles=27, reading=reading(499, uri=None, maker="Acme Inc.", model=None, unread={"productInstanceUri": "bad-quality"}))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    said = line.checks()
    assert said["operationCycles"] is None and said["unverifiedCycles"] == {"value": 7, "why": [
        f"no productInstanceUri at {good}: the component gives none", f"no productInstanceUri at {bad}: it could not be read",
        "the same at both checks: serialNumber", "different at both checks: manufacturer", f"it is not known when {good} was read"]}
    assert said["notes"] == [f"productInstanceUri at {bad} was not kept: bad-quality", f"manufacturer is not the same: ACME at {good}, Acme Inc. at {bad}"]


def test_a_uri_that_cannot_be_printed_is_not_one_the_component_does_not_give(line):
    line.check(100, cycles=20)
    bad = line.check(500, good=False, cycles=27, reading=reading(499, uri=None, unread={"productInstanceUri": "not-printable"}))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert line.checks()["unverifiedCycles"]["why"] == ["the same at both checks: serialNumber, manufacturer, model",
                                                         f"productInstanceUri at {bad} holds a character that cannot be printed, so it cannot be compared"]


def test_what_keeps_no_number_back_is_said(line):
    good = line.check(100, cycles=20, reading=reading(90))
    old = line.check(300, good=False, counter=None, reading=None)
    bad = line.check(500, good=False, cycles=27, reading=reading(3599, model="N-51"))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    said = line.checks()
    recorded = line.exported("genealogy")[-1]["data"]["recordTime"]
    assert said["operationCycles"] == 7 and said["notes"] == [
        f"the identity was not collected at {old}", f"no good count was read at {old}", f"the count of {good} is from {at(99)}, and the server was read at {at(90)}",
        f"{bad} was recorded at {recorded}, and the clock of the server was {at(3599)}", f"model is not the same: N-50 at {good}, N-51 at {bad}"]


def test_the_reason_that_comes_first_decides(line):
    good = line.check(100, cycles=20)
    bad = line.check(500, good=False, counter=None, reading=reading(499, uri="urn:tool:B"))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert report(line, 200, 210)
    assert line.checks()["why"] == f"there are not two good counts: no count was read at {bad}" and len(line.checks()["contradictions"]) == 1
    worse = line.check(600, good=False, cycles=10, reading=reading(599, uri="urn:tool:B"))
    assert [line.give("revise-incident", incidentId="i", suspectFrom=at(100), suspectTo=at(605)), line.link(worse, revision=2)] == [0, 0]
    assert line.give("withdraw-counter-break", breakId="urn:sindri:counter-break:line2:00000001", withdrawnBy="maintenance", why="it was another tool") == 0
    said = line.checks()
    assert (said["passedCheck"], said["why"], len(said["contradictions"])) == (good, "more than one component was there", 2)


def test_every_count_that_went_back_is_said(line):
    """Also when the ends went back themselves, and when only one of them has a count."""
    good, high = line.check(100, cycles=20), line.check(300, good=False, cycles=30)
    bad = line.check(500, good=False, cycles=10)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert line.checks()["contradictions"] == [f"the count went back: 20 at {good}, then 10 at {bad}", f"the counts do not fit: 10 at {bad} is less than 30 at {high}"]
    last = line.check(600, good=False, counter=None)
    assert [line.give("revise-incident", incidentId="i", suspectFrom=at(100), suspectTo=at(605)), line.link(last, revision=2)] == [0, 0]
    assert line.checks()["contradictions"] == [f"the counts do not fit: 10 at {bad} is less than 20 at {good}", f"the count went back: 30 at {high}, then 10 at {bad}"]


def test_a_check_read_outside_the_two_is_said_with_the_times(line):
    good, odd, bad = line.check(100, cycles=20), line.check(300, good=False, cycles=24, reading=reading(520)), line.check(500, good=False, cycles=27)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert line.checks()["contradictions"] == [f"{odd} ended between the two checks and was read at {at(520)}, which is not between {at(99)} at {good} and {at(499)} at {bad}"]


@pytest.mark.parametrize("ahead", [{"reading": reading(700)}, {"counter": {"operationCycles": 1, "readAt": at(700), "quality": "good", "source": "urn:m:1"}, "reading": reading(700)},
                                   {"counter": {"operationCycles": 1, "readAt": at(700), "quality": "good", "source": "urn:m:1"}, "reading": reading(None)}])
def test_a_clock_that_is_ahead_is_said_without_a_good_check_too(line, ahead):
    bad = line.check(500, good=False, receivedAt=at(699), **ahead)
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    said = line.checks()
    wanted = [f"{bad} was recorded at {at(699)}, and the clock of the server was {at(700)}"] * (ahead["reading"]["observedAt"] is not None)
    wanted += [f"{bad} was recorded at {at(699)}, and the time of its count was {at(700)}"] * ("counter" in ahead)
    assert (said["why"], said["notes"]) == ("no good check of this tool is known before it", wanted)


def test_a_clock_at_the_time_of_recording_is_not_ahead(line):
    bad = line.check(500, good=False, receivedAt=at(700), reading=reading(700))
    assert [line.incident(100, 505), line.link(bad)] == [0, 0]
    assert line.checks()["notes"] == []


def test_a_break_changes_no_link_and_no_hold(line):
    assert [line.give("create-order", orderId="WO-1", unitId=unit(1)), line.give("release-order", orderId="WO-1")] == [0, 0]
    assert line.give("arrive", unitId=unit(1), station=STATION + "1", scannedAt=at(150)) == 0
    line.check(100, cycles=20)
    assert [line.incident(100, 505), line.link(line.check(500, good=False, cycles=27))] == [0, 0]
    before, hold = line.checks(), line.plant.hold("i")
    assert before["operationCycles"] == 7
    first, second = report(line, 200, 210), report(line, 300, 300)
    for step in (lambda: 0, lambda: withdraw(line, first)):
        assert step() == 0
        said = line.checks()
        assert (said["linked"], said["passedCheck"], said["operationCycles"], said["unverifiedCycles"]) == (True, before["passedCheck"], None, None)
        assert line.plant.hold("i") == hold
    assert withdraw(line, second) == 0
    assert line.checks() == before and line.plant.hold("i") == hold


def test_the_records_of_a_break(line):
    assert line.exported("genealogy") == [] and (line.base / "out/counter-breaks.jsonl").read_bytes() == b""
    first, second = report(line, 200, 200), report(line, 200, 210)
    assert (first, second) == ("urn:sindri:counter-break:line2:00000001", "urn:sindri:counter-break:line2:00000002")
    assert withdraw(line, first) == 0
    assert report(line, 300, 300) == "urn:sindri:counter-break:line2:00000003", "a number is not given twice"
    assert report(line, 300, 300) == "urn:sindri:counter-break:line2:00000004"
    events = line.exported("counter-breaks")
    assert {(e["type"], e["dataschema"]) for e in events} == {("sindri.counter-break.recorded", "urn:sindri:schema:counter-break:1.0.0")}
    assert [e["data"]["status"] for e in events] == ["reported", "reported", "withdrawn", "reported", "reported"]
    assert events[0]["data"] | {"at": 0} == {"breakId": first, "status": "reported", "equipment": TOOL, "asset": "urn:sindri:asset:NR-0117", "happenedFrom": at(200), "happenedTo": at(200),
                                             "why": "the controller was replaced", "reportedBy": "maintenance", "evidenceRef": "urn:wo:7", "at": 0}
    assert events[2]["data"] | {"at": 0} == {"breakId": first, "status": "withdrawn", "withdrawnBy": "maintenance", "why": "it was another tool", "at": 0}
    assert [withdraw(line, first), withdraw(line, "urn:sindri:counter-break:line2:00000009"), withdraw(line, second, withdrawnBy=""), withdraw(line, second)] == [1, 1, 1, 0]


@pytest.mark.parametrize("wrong", [{"equipment": STATION + "9:nutrunner1"}, {"asset": "NR 1"}, {"asset": 7}, {"happenedFrom": at(211)}, {"happenedTo": at(3599)}, {"happenedFrom": "then"},
                                   {"why": ""}, {"reportedBy": None}, {"evidenceRef": ""}, {"more": 1}])
def test_a_break_is_refused(line, wrong):
    assert report(line, 200, 210, **wrong) is None


def test_a_break_may_last_until_it_is_reported(line):
    assert report(line, 200, 210, receivedAt=at(209)) is None
    assert report(line, 200, 210, receivedAt=at(210))


@pytest.mark.parametrize("wrong", [
    None, {"observedAt": "then"}, {"observedAt": 7}, {"serverStartedAt": None}, {"source": ""}, {"source": "urn:m:2"}, {"more": 1}, {"identity": {}}, {"unread": None}, {"unread": {"colour": "bad-quality"}},
    {"unread": {"model": "lost"}}, {"unread": {"serialNumber": "bad-quality"}}, {"unread": {"model": ["bad-quality"]}}, {"identity": {"serialNumber": ""}}, {"identity": {"serialNumber": 7}},
    {"identity": {"serialNumber": {"text": "S-1", "locale": None}}}, {"identity": {"model": "N-50"}}, {"identity": {"model": {"text": "", "locale": None}}}, {"identity": {"model": {"text": None, "locale": None}}},
    {"identity": {"model": {"text": "N-50", "locale": 7}}}, {"identity": {"model": {"text": "N-50"}}}, {"identity": {"colour": "red"}}])
def test_a_reading_is_refused(line, wrong):
    given = reading(99)
    if wrong and wrong.get("identity"):
        wrong = {"identity": given["identity"] | wrong["identity"]}
    assert line.check(100, **{"reading": given | wrong} if wrong else {"reading": 7}) is None


def test_an_empty_locale_costs_no_check(line):
    """OPC UA allows one. It is recorded as it came."""
    given = reading(99)
    given["identity"]["model"]["locale"] = ""
    assert line.check(100, reading=given)
    assert line.exported("genealogy")[0]["data"]["sindri:reading"] == given


@pytest.mark.parametrize("name", continuity.COMPONENT)
def test_the_schema_knows_that_a_value_that_was_not_kept_is_null(line, name):
    line.check(100, reading=reading(99, unread={name: "bad-quality"}))
    event, schema = line.exported("genealogy")[0]["data"], load_schema("genealogy-1.8.0.schema.json")
    assert schema.is_valid(event)
    event["sindri:reading"]["identity"] = reading(99)["identity"]
    assert not schema.is_valid(event)


def test_a_check_without_a_reading_is_refused_when_its_count_comes_from_the_future(line):
    ahead = {"operationCycles": 1, "readAt": at(3599), "quality": "good", "source": "urn:m:1"}
    assert line.check(100, counter=ahead, reading=None) is None
    assert line.check(100, counter=ahead) is not None


def test_only_a_check_with_a_reading_needs_the_newer_version(line):
    """The bytes of what older commands give are those the version before this one gave."""
    line.check(100, cycles=20, reading=None)
    old = line.check(500, good=False, cycles=27, reading=None)
    assert [line.incident(100, 505), line.link(old), line.give("withdraw-check", eventId=old, withdrawnBy="quality", why="the gauge was off")] == [0, 0, 0]
    line.exported("genealogy")
    files = b"".join((line.base / "out" / name).read_bytes() for name in ("genealogy.jsonl", "incident-checks.jsonl", "incidents.jsonl", "occupancy.jsonl"))
    assert hashlib.sha256(files).hexdigest() == "349576c108d759b78d4520fc418f6a24fa8e5950eb05ce727b708b5d4528975a"
    new = line.check(600, counter=None, reading=reading(599, serverStartedAt=at(1)))
    assert line.give("withdraw-check", eventId=new, withdrawnBy="quality", why="the gauge was off") == 0
    events = line.exported("genealogy")
    assert [e["dataschema"][-5:] for e in events] == ["1.7.0"] * 3 + ["1.8.0"] * 2
    assert events[3]["data"]["sindri:reading"] == reading(599, serverStartedAt=at(1)) and "sindri:counter" not in events[3]["data"]


# -- random histories ---------------------------------------------------------------------------------


def history(r):
    """Checks of a tool whose part is replaced or set back at times nobody has to have told, with late readings and clocks that differ.
    Returns the events, the breaks, and when each check was really read and of which part."""
    skew, stale, parts = r.choice([0, 0, 200, -200, 3000, -3000]), r.random() < .5, {"A": [100, 0], "B": [r.randint(60, 150), 0]}
    t, checks = 100_000, []
    for n in range(r.randint(2, 6)):
        start = t + r.randint(2000, 60_000)
        t = start + r.randint(1000, 20_000)
        real = start - r.randint(0, 1500) if r.random() < .5 else t + r.choice([r.randint(0, 2000), r.randint(0, 90_000)])
        checks.append({"start": start, "end": t, "real": real, "recorded": max(t, real) + r.choice([10, 500, r.randint(0, 200_000)]), "passed": n == 0 or r.random() < .3})
    checks[-1]["passed"] = False
    what = [(r.randint(100_000, t + 100_000), "swap") for _ in range(r.choice([0, 0, 1, 2]))] + [(r.randint(50_000, t + 100_000), "run") for _ in range(r.randint(5, 40))]
    what += [(r.randint(100_000, t + 100_000), "reset")] * (r.random() < .3) + [(c["real"], "read", n) for n, c in enumerate(checks)]
    now, breaks, truth, events = "A", [], [], [None] * len(checks)
    for when, kind, *n in sorted(what, key=lambda x: x[0]):
        match kind:
            case "swap":
                now = "B" if now == "A" else "A"
            case "reset":
                parts[now][0] = 0 if r.random() < .5 else parts[now][0] + 50
                truth.append(when)
                breaks.append({"breakId": "b", "equipment": "t", "asset": "a", "happenedFrom": stamp(when - r.choice([0, 300])), "happenedTo": stamp(when + r.choice([0, 300]))})
            case "run":
                parts[now] = [parts[now][0] + 1, when]
            case "read":
                c, unread = checks[n[0]], {k: w for k in ("productInstanceUri", "serialNumber") if r.random() < .1 for w in [r.choice(["bad-quality", "not-printable"])]}
                given = {"productInstanceUri": now if r.random() < .95 else None, "serialNumber": now}
                counter = {"operationCycles": parts[now][0], "readAt": stamp((parts[now][1] or 50_000 if stale else when) + skew), "quality": "good" if r.random() < .95 else "bad"}
                events[n[0]] = {"eventID": f"{n[0]:08d}", "eventTime": stamp(c["end"]), "recordTime": stamp(c["recorded"]), "epcList": ["a"], "disposition": "conformant" if c["passed"] else "non_conformant",
                                continuity.START: stamp(c["start"]), continuity.CHECK: {"equipment": "t"}, **({continuity.COUNTER: counter} if r.random() < .95 else {}),
                                **({continuity.READING: {"observedAt": None if r.random() < .2 else stamp(when), "identity": given | dict.fromkeys(unread), "unread": unread}} if r.random() < .95 else {})}
                c.update(part=now)
    return events, breaks, checks, truth


def test_nothing_recorded_speaks_against_a_confirmed_number():
    r, seen = random.Random(20270102), {"confirmed": 0, "unverified": 0, "none": 0}
    for _ in range(20_000):
        events, breaks, checks, truth = history(r)
        f = len(events) - 1
        p = max((n for n in range(f) if checks[n]["passed"]))
        said = continuity.judge(events[p], events[f], events, breaks)
        number, unverified = said["operationCycles"], said["unverifiedCycles"]
        assert number is None or unverified is None
        seen["confirmed" if number is not None else "unverified" if unverified else "none"] += 1
        if number is None:
            continue
        start, end = checks[p]["real"], checks[f]["real"]
        assert start <= end and not said["contradictions"]
        between = sorted((n for n in range(f) if start < checks[n]["real"] < end), key=lambda n: checks[n]["real"])
        parts = [events[n].get(continuity.READING, {"identity": {}})["identity"] for n in (p, *between, f)]
        counts = [c for n in (p, *between, f) if (c := continuity.count(events[n])) is not None]
        assert checks[p]["part"] == checks[f]["part"] and not any(start <= when <= end for when in truth)
        for name in ("productInstanceUri", "serialNumber"):
            assert len({i.get(name) for i in parts} - {None}) <= 1
        assert counts == sorted(counts) and number == counts[-1] - counts[0]
    assert min(seen.values()) > 1000, seen
