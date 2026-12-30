"""Checks of tools, good ones too, with what the tool had counted then, and which two checks an incident lies between.

A failed check asks which cars the tool worked on since the last good one. What the tool had counted at the good one cannot be
had later, so every check is recorded. Nothing here lets a car go: ``hold`` and ``ship`` do not read it.
"""

from __future__ import annotations

START = "sindri:startTime"
CHECK = "sindri:check"
COUNTER = "sindri:counter"
WITHDRAWN = "sindri:withdrawn"


class Checks:
    def __init__(self) -> None:
        self.events: dict[str, dict] = {}             # event id -> a check that was not withdrawn
        self.links: dict[tuple[str, str], dict] = {}  # (source, incident id) -> its last link

    def apply(self, event: dict) -> None:
        if "errorDeclaration" in event:
            del self.events[event["eventID"]]
        else:
            self.events[event["eventID"]] = event

    def passed_before(self, failed: dict) -> dict | None:
        """The last good check of the tool before this one. None if there is none, or if another tool was checked in its place or
        this one somewhere else since: then nobody knows what the count since says."""
        place, asset = failed[CHECK]["equipment"], failed["epcList"][0]
        earlier = [e for e in self.events.values() if e["eventTime"] <= failed[START] and e is not failed and (e[CHECK]["equipment"] == place or e["epcList"][0] == asset)]
        for e in sorted(earlier, key=lambda e: (e["eventTime"], e["eventID"]), reverse=True):
            if (e[CHECK]["equipment"], e["epcList"][0]) != (place, asset):
                return None
            if e["disposition"] == "conformant":
                return e
        return None

    def stale(self, link: dict, incident: dict) -> str | None:
        """Why the link does not hold any more, or None."""
        if incident["status"] == "withdrawn":
            return "the incident is withdrawn"
        if link["revision"] != incident["revision"]:
            return f"it was made for revision {link['revision']}, and the incident is at {incident['revision']}"
        failed = self.events.get(link["failedCheck"])
        if failed is None:
            return "the failed check is withdrawn"
        passed = self.passed_before(failed)
        if (passed and passed["eventID"]) != link["passedCheck"]:
            return "another check is the last good one now"
        return None

    def between(self, incident: dict, stamp) -> dict:
        """What the two checks of the incident say, and what they do not say."""
        link = self.links.get((incident["source"], incident["incidentId"]))
        if link is None:
            return {"linked": False, "why": "no failed check is linked"}
        if why := self.stale(link, incident):
            return {"linked": False, "why": why}
        failed, passed = self.events[link["failedCheck"]], self.events.get(link["passedCheck"])
        answer = {"linked": True, "failedCheck": failed["eventID"], "passedCheck": link["passedCheck"], "operationCycles": None, "contradictions": []}
        if passed is None:
            return answer | {"why": "no good check of this tool is known before it"}
        if stamp(incident["suspectFrom"]) > passed["eventTime"]:
            answer["contradictions"].append(f"the incident is suspect from {stamp(incident['suspectFrom'])}, and the last good check ended at {passed['eventTime']}")
        counts = [e[COUNTER]["operationCycles"] if e.get(COUNTER, {}).get("quality") == "good" else None for e in (passed, failed)]
        if None in counts:
            return answer | {"why": "the count was not read at both checks"}
        if counts[1] < counts[0]:
            answer["contradictions"].append(f"the count went from {counts[0]} back to {counts[1]}")
            return answer | {"why": "the count went back"}
        return answer | {"operationCycles": counts[1] - counts[0]}
