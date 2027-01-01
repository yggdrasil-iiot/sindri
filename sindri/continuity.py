"""Did one component count at both checks? Only then is the difference of the two counts the number of its operation cycles.

A tool keeps its asset number when the part of it that counts is replaced. What the component gave as its identity (OPC 40001-1
clause 8), when the server was read, the checks in between and the breaks somebody reported are all looked at. Anything recorded
that speaks against one component gives no number. Too little to go by gives the number as unverified, with the reasons.

Times are texts of one fixed form, so they compare as texts.
"""

from __future__ import annotations

from itertools import combinations

START = "sindri:startTime"
CHECK = "sindri:check"
COUNTER = "sindri:counter"
READING = "sindri:reading"
URI, SERIAL = "productInstanceUri", "serialNumber"
COMPONENT = (URI, SERIAL, "manufacturer", "model")
BAD, UNPRINTABLE = "bad-quality", "not-printable"


def observed(check: dict) -> str | None:
    """When the count was read, by the clock of the server."""
    return check.get(READING, {}).get("observedAt")


def _read_at(check: dict) -> list[str]:
    """When the count was made, by the clock of whoever made it. That may be another clock."""
    return [check[COUNTER]["readAt"]] if COUNTER in check else []


def count(check: dict) -> int | None:
    counter = check.get(COUNTER, {})
    return counter["operationCycles"] if counter.get("quality") == "good" else None


def _identity(check: dict, name: str) -> str | None:
    value = check.get(READING, {}).get("identity", {}).get(name)
    return value["text"] if isinstance(value, dict) else value


def _unread(check: dict) -> dict[str, str]:
    return check.get(READING, {}).get("unread", {})


def interval(passed: dict, failed: dict) -> tuple[str, str]:
    """From the earliest to the latest time the two counts may belong to. The clocks differ, so the wider one is taken."""
    seen = observed(failed)
    return (min(t for t in (passed[START], observed(passed), *_read_at(passed)) if t),
            max(failed["eventTime"], seen or failed["recordTime"], *_read_at(failed)))


def _inner(check: dict, passed: dict, failed: dict) -> bool:
    return check["disposition"] != "conformant" and passed["eventTime"] <= check["eventTime"] <= failed[START]


def _between(check: dict, passed: dict, failed: dict) -> bool:
    """Whether this check may have read the count after the passed one and before the failed one."""
    if _inner(check, passed, failed):
        return True
    at, ends = observed(check), (observed(passed), observed(failed))
    if at and all(ends):
        return ends[0] <= at <= ends[1]
    first, last = (at, at) if at else (min(check[START], *_read_at(check)) if COUNTER in check else check[START], check["recordTime"])
    start, end = interval(passed, failed)
    return first <= end and last >= start


def _same_tool(one: dict, failed: dict) -> bool:
    return one[CHECK]["equipment"] == failed[CHECK]["equipment"] or one["epcList"] == failed["epcList"]


def _components(seen: list[dict]) -> list[str]:
    found = []
    for name in (URI, SERIAL):
        given = [(e["eventID"], _identity(e, name)) for e in seen if _identity(e, name) is not None]
        if len({value for _, value in given}) > 1:
            found.append(f"{name} is not the same: " + ", ".join(f"{value} at {event}" for event, value in given))
    return found


def _counts(passed: dict, failed: dict, middle: list[dict]) -> list[str]:
    found, said = [], lambda e: f"{count(e)} at {e['eventID']}"
    ends, counted = [e for e in (passed, failed) if count(e) is not None], [e for e in middle if count(e) is not None]
    if len(ends) == 2 and count(failed) < count(passed):
        found.append(f"the count went back: {said(passed)}, then {said(failed)}")
    for low, high in [*((passed, e) for e in counted), *((e, failed) for e in counted)]:  # a check in between may have ended first
        if None not in (count(low), count(high)) and count(high) < count(low):
            found.append(f"the counts do not fit: {said(high)} is less than {said(low)}")
    for one, other in combinations(counted, 2):
        key = observed if observed(one) and observed(other) else lambda e: (e["eventTime"], e["eventID"])
        first, then = sorted((one, other), key=key)
        if key(one) != key(other) and count(then) < count(first):
            found.append(f"the count went back: {said(first)}, then {said(then)}")
    for one, other in combinations([e for e in (*ends, *counted) if observed(e)], 2):
        if observed(one) == observed(other) and count(one) != count(other):
            found.append(f"two counts were read at {observed(one)}: {said(one)} and {said(other)}")
    return found


def _times(passed: dict, failed: dict, middle: list[dict]) -> list[str]:
    start, end = observed(passed), observed(failed)
    if not (start and end):
        return []
    if start > end:
        return [f"{passed['eventID']} was read at {start}, after {failed['eventID']} at {end}"]
    return [f"{e['eventID']} ended between the two checks and was read at {observed(e)}, which is not between {start} at {passed['eventID']} and {end} at {failed['eventID']}" for e in middle
            if _inner(e, passed, failed) and observed(e) and not start <= observed(e) <= end]


def _doubts(passed: dict, failed: dict, middle: list[dict]) -> list[str]:
    """Why it is not known that one component counted at both checks."""
    found = []
    for e in (passed, failed):
        if _identity(e, URI) is None and _unread(e).get(URI) != UNPRINTABLE:  # that one is said below
            why = "its identity was not collected" if READING not in e else "it could not be read" if URI in _unread(e) else "the component gives none"
            found.append(f"no {URI} at {e['eventID']}: {why}")
    if None in (_identity(passed, URI), _identity(failed, URI)):
        pairs = {name: (_identity(passed, name), _identity(failed, name)) for name in COMPONENT[1:]}
        known = {name: a == b for name, (a, b) in pairs.items() if None not in (a, b)}
        for text, names in (("the same", [n for n, same in known.items() if same]), ("different", [n for n, same in known.items() if not same])):
            if names:
                found.append(f"{text} at both checks: {', '.join(names)}")
    found += [f"it is not known when {e['eventID']} was read" for e in (passed, failed) if not observed(e)]
    if _identity(passed, URI) and _identity(failed, URI):
        found += [f"{e['eventID']} gives no {URI}, and the two checks do" for e in middle if READING in e and _identity(e, URI) is None and URI not in _unread(e)]
    return found + [f"{name} at {e['eventID']} holds a character that cannot be printed, so it cannot be compared"
                    for e in (passed, failed, *middle) for name in (URI, SERIAL) if _unread(e).get(name) == UNPRINTABLE]


def remarks(check: dict) -> list[str]:
    """What a person should know of one check, whatever it is compared with."""
    event, at = check["eventID"], observed(check)
    found = [f"{name} at {event} was not kept: {why}" for name, why in _unread(check).items()]
    found += [f"the count of {event} is from {t}, and the server was read at {at}" for t in _read_at(check) if at and at < t]
    said = [("the clock of the server", at)] * (at is not None) + [("the time of its count", t) for t in _read_at(check)]
    return found + [f"{event} was recorded at {check['recordTime']}, and {what} was {t}" for what, t in said if t > check["recordTime"]]


def _notes(passed: dict, failed: dict, middle: list[dict]) -> list[str]:
    """What keeps no number back, and a person should know."""
    found, seen = [], [passed, *middle, failed]
    for e in middle:
        if READING not in e:
            found.append(f"the identity was not collected at {e['eventID']}")
        if count(e) is None:
            found.append(f"no good count was read at {e['eventID']}")
    for e in seen:
        found += remarks(e)
    for name in ("manufacturer", "model"):
        given = [(e["eventID"], _identity(e, name)) for e in seen if _identity(e, name) is not None]
        if len({value for _, value in given}) > 1:
            found.append(f"{name} is not the same: " + ", ".join(f"{value} at {event}" for event, value in given))
    return found


def judge(passed: dict, failed: dict, checks: list[dict], breaks: list[dict]) -> dict:
    """What the two counts say. checks: every check that was not withdrawn. breaks: every break that was not withdrawn.
    At most one of operationCycles and unverifiedCycles has a value. The first reason that holds decides."""
    middle = sorted((e for e in checks if e is not passed and e is not failed and _same_tool(e, failed) and _between(e, passed, failed)),
                    key=lambda e: (e["eventTime"], e["eventID"]))
    start, end = interval(passed, failed)
    broken = [b["breakId"] for b in breaks if (b["equipment"] == failed[CHECK]["equipment"] or [b["asset"]] == failed["epcList"])
              and b["happenedFrom"] <= end and b["happenedTo"] >= start]
    components, order = _components([passed, *middle, failed]), _counts(passed, failed, middle) + _times(passed, failed, middle)
    answer = {"operationCycles": None, "unverifiedCycles": None, "contradictions": components + order, "notes": _notes(passed, failed, middle)}
    if count(passed) is None or count(failed) is None:
        missing = [f"{e['eventID']} has a count of {e[COUNTER]['quality']} quality" if COUNTER in e else f"no count was read at {e['eventID']}" for e in (passed, failed) if count(e) is None]
        return answer | {"why": "there are not two good counts: " + ", ".join(missing)}
    if broken:
        return answer | {"why": f"a break of the count is reported for this tool or this place in that time: {', '.join(broken)}"}
    if components:
        return answer | {"why": "more than one component was there"}
    if order:
        return answer | {"why": "the counts or the times of reading are out of order"}
    cycles = count(failed) - count(passed)
    if doubts := _doubts(passed, failed, middle):
        return answer | {"unverifiedCycles": {"value": cycles, "why": doubts}}
    return answer | {"operationCycles": cycles}
