"""What was measured on a car, what was repaired, and whether that lets the car leave.

A characteristic is good when its last inspection passed and nothing after it makes that doubtful. A failure is over
only when a repair names the characteristic and a later inspection passes: measuring again until it passes is no repair.
A part that is put on or taken off afterwards makes every earlier inspection of the car doubtful, and so does a coat of paint,
unless the definition says which parts and which layers bear on the characteristic: a body gap survives the paint, not the door.
"""

from __future__ import annotations

from sindri.assembly import Assembly

CHARACTERISTIC = "urn:sindri:characteristic:"
CONFORMS = "sindri:conforms"
REPAIRED = "sindri:repaired"
START = "sindri:startTime"


def results(event: dict) -> dict[str, bool]:
    """characteristic -> passed"""
    return {r["type"].removeprefix(CHARACTERISTIC): r[CONFORMS] for r in event["sensorElementList"][0]["sensorReport"]}


class Quality:
    def __init__(self) -> None:
        self.events: dict[str, list[dict]] = {}  # car -> its inspections and repairs in the order of their time
        self.shipped: dict[str, str] = {}        # car -> when it left

    def apply(self, event: dict) -> None:
        unit, = event["epcList"]
        if event["bizStep"] == "shipping":
            self.shipped[unit] = event["eventTime"]
        else:
            self.events.setdefault(unit, []).append(event)

    def last(self, unit: str) -> str:
        """When the last inspection or repair of the car ended; empty if there was none."""
        return self.events[unit][-1]["eventTime"] if unit in self.events else ""

    def failed(self, unit: str) -> set[str]:
        """The characteristics that failed and were not repaired since."""
        found: set[str] = set()
        for e in self.events.get(unit, []):
            found = found - set(e[REPAIRED]) if e["bizStep"] == "repairing" else found | {k for k, passed in results(e).items() if not passed}
        return found

    def problem(self, unit: str, wanted: list[dict], assembly: Assembly, painted: dict[str | None, str]) -> str | None:
        """Why the car may not leave, or None if everything the definition asks for is good. painted: layer -> when its last coat was done."""
        failed, passed, repaired = self.failed(unit), {}, set()
        for e in self.events.get(unit, []):
            if e["bizStep"] == "repairing":
                repaired |= set(e[REPAIRED])
                passed = {k: at for k, at in passed.items() if k not in e[REPAIRED]}
            else:
                passed |= {k: e[START] for k, good in results(e).items() if good}
        for w in wanted:
            name, bears = w["characteristic"], w.get("doubtedBy")
            changed = max((e["eventTime"] for e, root in assembly.events if root == unit and (
                bears is None or any(assembly.numbers.get(p) in bears["parts"] for p in (e["parentID"], *e["childEPCs"])))), default="")
            coated = max((at for layer, at in painted.items() if bears is None or layer in bears["coats"]), default="")
            if name in failed:
                return f"{name} failed and was not repaired"
            if name not in passed:
                return f"{name} was not inspected" + (" after its repair" if name in repaired else "")
            if passed[name] < changed:
                return f"{name} was not inspected after the last work on its parts"
            if passed[name] < coated:
                return f"{name} was not inspected after the last coat"
        return None
