"""Which parts are on which car, and which were taken off.

EPCIS calls a part that is put on a car an *association*: the car exists before, and both keep their ids. A
part may hold parts of its own, as a door holds its window lift. A part belongs to what it was first put on.
It may be taken off and worked on elsewhere, and it goes back to the same place.
"""

from __future__ import annotations


class Assembly:
    def __init__(self) -> None:
        self.numbers: dict[str, str] = {}      # part -> its part number
        self.events: list[tuple[dict, str]] = []  # an association and the outermost thing it was done on
        self.on: dict[str, str] = {}           # part -> what it is on now
        self.home: dict[str, str] = {}         # part -> what it was first put on
        self._moved: dict[str, str] = {}       # part -> when it was last put on or taken off
        self._worked: dict[str, str] = {}      # part -> when something was last put on it or taken off it

    def apply(self, event: dict) -> None:
        parent, at = event["parentID"], event["eventTime"]
        self.events.append((event, self.root(parent)))
        self._worked[parent] = max(at, self._worked.get(parent, ""))
        for part in event["childEPCs"]:
            self._moved[part] = at
            if event["action"] == "ADD":
                self.on[part] = parent
                self.home.setdefault(part, parent)
            else:
                del self.on[part]

    @staticmethod
    def _climb(at: str, up: dict[str, str]) -> str:
        while at in up:
            at = up[at]
        return at

    def root(self, thing: str) -> str:
        """What the thing is on in the end, or itself."""
        return self._climb(thing, self.on)

    def owner(self, thing: str) -> str:
        """What the thing belongs to in the end, on it or not, or itself."""
        return self._climb(thing, self.home)

    def free_since(self, part: str, moved: bool) -> str:
        """The latest recorded time that bears on the part, if it is to be moved or if something is done on it."""
        return max(self._moved.get(part, ""), self._worked.get(part, "") if moved else "")

    def belonging(self, parent: str, number: str) -> list[str]:
        return [p for p, home in self.home.items() if home == parent and self.numbers[p] == number]

    def missing(self, parent: str, wanted: list[dict], number: str | None = None) -> str | None:
        """The first part number of the definition that is not on it in full."""
        for entry in wanted:
            if entry.get("into") == number:
                there = [p for p in self.belonging(parent, entry["partNumber"]) if p in self.on]
                if len(there) < entry["quantity"]:
                    return entry["partNumber"]
                if short := next(filter(None, (self.missing(p, wanted, entry["partNumber"]) for p in there)), None):
                    return short
        return None

    def history(self, material: str) -> list[dict]:
        """Every association of the material, and for a car also those of the parts that belong to it."""
        return [e for e, _ in self.events if material in (e["parentID"], *e["childEPCs"]) or self.owner(e["parentID"]) == material]
