"""Which body sat on which skid, and which paint it got there.

A skid carries one body from its load to its unload, the end not included. A coat of paint is reported
for a skid; the body is the one recorded on it at that time. An independent reading of the skid and the
body checks that record. A coat is *confirmed* when it came from one batch and the readings next to it
do not contradict the record. Otherwise its batches are *candidates*, for the recorded body and for any
other body those readings saw on the skid.
"""

from __future__ import annotations

PAINT = "sindri:paint"
IDENTITY = "sindri:identity"


class Load:
    """A body on a skid: the event that put it there and, once it is known, the one that took it off."""

    def __init__(self, event: dict):
        self.event, self.off = event, None
        self.carrier, self.unit, self.start = event["parentID"], event["childEPCs"][0], event["eventTime"]

    def holds(self, at: str) -> bool:
        return self.start <= at and (self.off is None or at < self.off["eventTime"])


class Carriers:
    def __init__(self) -> None:
        self.loads: list[Load] = []
        self.coats: dict[str, dict] = {}      # event id -> valid coat
        self.readings: dict[str, dict] = {}   # event id -> valid reading

    def apply(self, event: dict) -> None:
        wrong = "errorDeclaration" in event
        if event["type"] == "AggregationEvent":
            if event["action"] == "ADD":
                if wrong:
                    self.loads = [x for x in self.loads if x.event["eventID"] != event["eventID"]]
                else:
                    self.loads.append(Load(event))
            elif wrong:
                next(x for x in self.loads if x.off and x.off["eventID"] == event["eventID"]).off = None
            else:
                max((x for x in self.loads if x.carrier == event["parentID"] and x.off is None and x.start <= event["eventTime"]),
                    key=lambda x: x.start).off = event
            return
        kept = self.coats if PAINT in event else self.readings
        if wrong:
            del kept[event["eventID"]]
        else:
            kept[event["eventID"]] = event

    def load_at(self, at: str, carrier: str | None = None, unit: str | None = None) -> Load | None:
        return next((x for x in self.loads if x.holds(at) and carrier in (None, x.carrier) and unit in (None, x.unit)), None)

    def last_seen(self, name: str) -> str:
        """The latest time anything is recorded for this skid or body; empty if nothing is."""
        times = [t for x in self.loads if name in (x.carrier, x.unit) for t in (x.start, x.off["eventTime"] if x.off else "")]
        times += [e["eventTime"] for e in self.coats.values() if name in (e["epcList"][0], e[PAINT]["carrier"])]
        times += [e["eventTime"] for e in self.readings.values() if name in e["epcList"]]
        return max(times, default="")

    def coats_of(self, unit: str) -> list[dict]:
        return sorted((e for e in self.coats.values() if e["epcList"] == [unit]), key=lambda e: e["eventTime"])

    def last_coats(self, unit: str) -> dict[str | None, dict]:
        """Layer -> the last coat of it. The layer is None where the record names none."""
        return {e[PAINT].get("layer"): e for e in self.coats_of(unit)}

    def _checks(self, load: Load) -> list[tuple[str, str | None]]:
        """Time and other body of every reading that bears on the load. The body is None if the reading agrees,
        and empty if it saw the load's body on another skid, which does not tell what was on this one."""
        found = []
        for e in self.readings.values():
            at, seen = e["eventTime"], e[IDENTITY]
            if load.holds(at):
                if seen["carrier"] == load.carrier:
                    found.append((at, None if seen["unit"] == load.unit else seen["unit"]))
                elif seen["unit"] == load.unit:
                    found.append((at, ""))
        return found

    def contradicted(self, load: Load) -> bool:
        return any(other is not None for _, other in self._checks(load))

    def units(self, coat: dict) -> dict[str, bool]:
        """Bodies that may have got this coat -> True if the readings leave no doubt."""
        at = coat["eventTime"]
        load = self.load_at(at, carrier=coat[PAINT]["carrier"])
        checks = self._checks(load)
        sure, others = True, set()
        for side, nearest in (([c for c in checks if c[0] <= at], max), ([c for c in checks if c[0] >= at], min)):
            if side and any(other is not None for t, other in side if t == nearest(side, key=lambda c: c[0])[0]):
                sure = False
                own = [c for c in side if c[1] != ""]  # a sighting elsewhere may come first; what this skid carried is in its own readings
                others |= {other for t, other in own if t == nearest(own, key=lambda c: c[0])[0] and other}
        return {load.unit: sure} | dict.fromkeys(others, False)

    def links(self) -> dict[str, dict[str, bool]]:
        """Batch -> bodies -> True if confirmed."""
        found: dict[str, dict[str, bool]] = {}
        for coat in self.coats.values():
            batches = coat[PAINT]["batches"]
            for unit, sure in self.units(coat).items():
                for batch in batches:
                    to = found.setdefault(batch, {})
                    to[unit] = to.get(unit, False) or (sure and len(batches) == 1)
        return found
