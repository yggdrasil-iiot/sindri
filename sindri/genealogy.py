"""Which coil is in which car: material events with EPCIS 2.0 field names, and the way through them.

A link is *confirmed* when both ends were read one by one and the event leaves no choice: it had one
input, or it had one output, which then holds every input. Any other link, and any link through a lot,
is a *candidate*. A path is confirmed when all its links are. Paint reaches a body through the skid it
sat on; ``carriers`` says how sure that is. A part is in the car it is on; ``assembly`` keeps that.
``quality`` keeps what was inspected, repaired and shipped, ``checks`` how the tools were checked.
"""

from __future__ import annotations

from sindri.assembly import Assembly
from sindri.carriers import PAINT, Carriers
from sindri.checks import CHECK, Checks
from sindri.quality import START, Quality

COIL = "urn:sindri:coil:"
UNIT = "urn:sindri:unit:"
LOCATION = "urn:sindri:loc:"  # followed by the ISA-95 path of the station
NUMBER = "sindri:partNumber"


def _items(event: dict, side: str) -> list[str]:
    return event.get(f"{side}EPCList", [])


def _lots(event: dict, side: str) -> dict[str, int]:
    return {q["epcClass"]: q["quantity"] for q in event.get(f"{side}QuantityList", [])}


class Genealogy:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self._known: dict[str, str] = {}      # item or lot -> time it came to exist
        self._used: set[str] = set()          # items that went into something; a coil is used many times
        self._left: dict[str, int] = {}       # lot -> pieces not used yet
        self._links: dict[str, dict[str, bool]] = {}  # material -> what was made of it -> confirmed
        self.colours: dict[str, str] = {}     # paint batch -> its colour
        self.models: dict[str, str] = {}      # body -> its model, if it was given one
        self.carriers = Carriers()
        self.assembly = Assembly()
        self.quality = Quality()
        self.checks = Checks()
        self._paint: dict[str, dict[str, bool]] | None = {}  # None: to be worked out again

    def problem(self, event: dict) -> str | None:
        """Why the event cannot follow the recorded ones, or None. An output must be new, so no cycle can form."""
        if event["type"] == "ObjectEvent":
            received = event["epcList"] if "epcList" in event else [q["epcClass"] for q in event["quantityList"]]
            return next((f"{m} is already recorded" for m in received if m in self._known), None)
        lots = event.get("inputQuantityList", []), event.get("outputQuantityList", [])
        if any(len({q["epcClass"] for q in side}) < len(side) for side in lots):
            return "a lot is named twice"
        for m in [*_items(event, "input"), *_lots(event, "input")]:
            if m not in self._known:
                return f"{m} is not recorded"
            if self._known[m] > event["eventTime"]:
                return f"{m} did not exist yet"
            if m in self._used:
                return f"{m} is already used"
        for lot, quantity in _lots(event, "input").items():
            if quantity > self._left[lot]:
                return f"{lot} has {self._left[lot]} pieces left"
        return next((f"{m} is already recorded" for m in [*_items(event, "output"), *_lots(event, "output")] if m in self._known), None)

    def apply(self, event: dict) -> None:
        if "errorDeclaration" not in event:
            self.events.append(event)
        if event["type"] == "AssociationEvent":
            self.assembly.apply(event)
            return
        if CHECK in event:
            self.checks.apply(event)
            return
        if event.get("bizStep") in ("inspecting", "repairing", "shipping"):
            self.quality.apply(event)
            return
        if event["type"] == "AggregationEvent" or event["type"] == "ObjectEvent" and event.get("bizStep") != "receiving":
            self.carriers.apply(event)
            self._paint = None
            return
        if event["type"] == "ObjectEvent":
            for q in event.get("quantityList", []):
                self.colours[q["epcClass"]] = event["sindri:colour"]
            if NUMBER in event:
                self.assembly.numbers |= dict.fromkeys(event["epcList"], event[NUMBER])
            self._known |= dict.fromkeys(event.get("epcList") or [q["epcClass"] for q in event["quantityList"]], event["eventTime"])
            return
        if "ilmd" in event:
            if NUMBER in event["ilmd"]:
                self.assembly.numbers |= dict.fromkeys(event["outputEPCList"], event["ilmd"][NUMBER])
            else:
                self.models |= dict.fromkeys(event["outputEPCList"], event["ilmd"]["sindri:model"])
        inputs, outputs = ([*_items(event, side), *_lots(event, side)] for side in ("input", "output"))
        self._known |= dict.fromkeys(outputs, event["eventTime"])
        self._left |= _lots(event, "output")
        for lot, quantity in _lots(event, "input").items():
            self._left[lot] -= quantity
        self._used |= {m for m in _items(event, "input") if not m.startswith(COIL)}
        items = {*_items(event, "input"), *_items(event, "output")}
        no_choice = len(inputs) == 1 or len(outputs) == 1
        for i in inputs:
            for o in outputs:
                self._links.setdefault(i, {})[o] = no_choice and i in items and o in items

    def _painted(self) -> dict[str, dict[str, bool]]:
        if self._paint is None:
            self._paint = self.carriers.links()
        return self._paint

    def _into(self, material: str) -> dict[str, bool]:
        on = self.assembly.on.get(material)
        return {on: True} if on else self._links.get(material) or self._painted().get(material, {})

    def made_from(self, material: str) -> dict[str, bool]:
        """Everything the material went into -> True if confirmed."""
        found: dict[str, bool] = {}
        todo = [(material, True)]
        while todo:
            at, sure = todo.pop()
            for output, confirmed in self._into(at).items():
                if found.get(output, None) is None or (sure and confirmed and not found[output]):
                    found[output] = sure and confirmed
                    todo.append((output, sure and confirmed))
        return found

    def made_of(self, material: str) -> dict[str, bool]:
        """Everything that went into the material -> True if confirmed."""
        return {m: found[material] for m in [*self._links, *self._painted(), *self.assembly.on] if material in (found := self.made_from(m))}

    def worked_on(self, station: str, start: str, end: str | None, parts_only: bool = False) -> dict[str, bool] | None:
        """Bodies that hold something worked on at the station between start and end, the end not included -> True if
        certain. None if no work is recorded there, which is not the same as no body.

        Here the work is suspect, not the material: all of a lot it made is, and it does not matter which of two coils
        went in. Work that lies partly outside the time may have been good, so what it made is only a candidate. So is
        work of the same kind that was recorded without a place. A part that was worked on makes its car suspect; if it
        is off the car now, only a candidate. parts_only: only the parts that were made there count."""
        coats = list(self.carriers.coats.values())
        works = [e for e in self.events if e["type"] in ("TransformationEvent", "AssociationEvent")] + coats
        place = {"id": LOCATION + station}
        kinds = {(PAINT in e, e["type"]) for e in works if e.get("readPoint") == place}
        if not kinds:
            return None

        def suspect(e: dict) -> bool | None:
            began, ended = e.get(START, e["eventTime"]), e["eventTime"]
            if e.get("readPoint", place) != place or (PAINT in e, e["type"]) not in kinds or parts_only and NUMBER not in e.get("ilmd", {}):
                return None
            if not (end is None or began < end) or not (ended > start or began == start):
                return None
            return "readPoint" in e and start <= began and (end is None or ended <= end)

        found: dict[str, bool] = {}
        for e in works:  # an output is always recorded after its inputs
            own = suspect(e)
            if PAINT in e:
                made = {} if own is None else {unit: own and sure for unit, sure in self.carriers.units(e).items()}
            elif e["type"] == "AssociationEvent":
                made = {} if own is None else dict.fromkeys([e["parentID"], *e["childEPCs"]], own)
            else:
                inputs, outputs = ([*_items(e, side), *_lots(e, side)] for side in ("input", "output"))
                into = [found[m] for m in inputs if m in found]
                no_choice = len(inputs) == 1 or len(outputs) == 1 and bool(_items(e, "output"))
                made = dict.fromkeys(outputs, bool(own) or no_choice and any(into)) if own is not None or into else {}
            for m, sure in made.items():
                found[m] = found.get(m, False) or sure
        for part in [m for m in found if m in self.assembly.home]:
            car = self.assembly.owner(part)
            found[car] = found.get(car, False) or found[part] and self.assembly.root(part) == car
        return {m: sure for m, sure in found.items() if m.startswith(UNIT)}

    def knows(self, material: str) -> bool:
        return material in self._known

    def existed(self, material: str, at: str) -> bool:
        return material in self._known and self._known[material] <= at
