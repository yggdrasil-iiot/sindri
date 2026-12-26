"""Which coil is in which car: material events with EPCIS 2.0 field names, and the way through them.

A link is *confirmed* when both ends were read one by one and the event leaves no choice: it had one
input, or it had one output, which then holds every input. Any other link, and any link through a lot,
is a *candidate*. A path is confirmed when all its links are. Paint reaches a body through the skid it
sat on; ``carriers`` says how sure that is.
"""

from __future__ import annotations

from sindri.carriers import Carriers

COIL = "urn:sindri:coil:"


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
        if event["type"] == "AggregationEvent" or event["type"] == "ObjectEvent" and event.get("bizStep") != "receiving":
            self.carriers.apply(event)
            self._paint = None
            return
        if event["type"] == "ObjectEvent":
            for q in event.get("quantityList", []):
                self.colours[q["epcClass"]] = event["sindri:colour"]
            self._known |= dict.fromkeys(event.get("epcList") or [q["epcClass"] for q in event["quantityList"]], event["eventTime"])
            return
        if "ilmd" in event:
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

    def made_from(self, material: str) -> dict[str, bool]:
        """Everything the material went into -> True if confirmed."""
        found: dict[str, bool] = {}
        todo = [(material, True)]
        while todo:
            at, sure = todo.pop()
            for output, confirmed in (self._links.get(at) or self._painted().get(at, {})).items():
                if found.get(output, None) is None or (sure and confirmed and not found[output]):
                    found[output] = sure and confirmed
                    todo.append((output, sure and confirmed))
        return found

    def made_of(self, material: str) -> dict[str, bool]:
        """Everything that went into the material -> True if confirmed."""
        return {m: found[material] for m in [*self._links, *self._painted()] if material in (found := self.made_from(m))}

    def knows(self, material: str) -> bool:
        return material in self._known

    def existed(self, material: str, at: str) -> bool:
        return material in self._known and self._known[material] <= at
