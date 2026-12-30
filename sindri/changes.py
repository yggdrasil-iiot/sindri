"""Why a machine was changed: the question, the options with what each is expected to bring, and the decision.

Nothing here is ever edited. Options are open until the decision; the decision gives a reason for every option it leaves out
and says how the effect will be checked, before anything is changed. Only the adopted option can revise a product definition,
and the orders, permits and commands follow from that revision, so nobody links a command by hand.

A change that somebody found at the machine gets a number of its own afterwards. It names the values exactly as they were
observed, it has no expected effect, and it never counts as decided.
"""

from __future__ import annotations

import re
from collections.abc import Callable

DIRECTIONS = ("up", "down", "same")
_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
_OBSERVED = {"tag", "from", "to", "after", "until"}


class Changes:
    def __init__(self) -> None:
        self.known: dict[str, dict] = {}                # change id -> what is recorded of it so far
        self._observed: dict[tuple[str, ...], str] = {}  # an observed change -> the one number that names it

    def apply(self, data: dict) -> None:
        change = self.known.setdefault(data["changeId"], {"options": {}, "incidents": set()})
        match data["event"]:
            case "opened" | "reported":
                change["opened"] = data
                for o in data.get("observed", []):
                    self._observed[_key(o)] = data["changeId"]
            case "option-proposed":
                change["options"][data["option"]] = data
            case "decided":
                change["decided"] = data
            case "incident-linked":
                change["incidents"].add((data["source"], data["incidentId"]))

    def used(self, change_id: str) -> None:
        """A product definition was revised for this change."""
        self.known[change_id]["used"] = True

    # -- commands: each returns the record or gives the reason why it is refused to ``need`` ------------

    def open(self, c: dict, now: int, need: Callable) -> dict:
        _texts(c, need, "question", "openedBy", "evidenceRef")
        self._new(c, need)
        return _record(c, "opened", now)

    def propose(self, c: dict, now: int, need: Callable, process: Callable[[str, str], str | None]) -> dict:
        """One option. ``target`` says which tool gets which joining process for a car model; an option that asks for
        something else, or for leaving things as they are, has none. ``process`` gives the present one."""
        change = self._decided_here(c, need)
        _texts(c, need, "option", "proposedBy", "summary", "why")
        need(_ID.fullmatch(c["option"]), "option is letters, digits, dots, hyphens and underscores")
        need(c["option"] not in change["options"], f"option {c['option']} exists")
        _expected(c["expected"], need)
        target = c["target"]
        if target is not None:
            need(isinstance(target, dict) and target.keys() == {"model", "joiningProcessId"} and all(isinstance(v, str) and v for v in target.values()),
                 "target takes exactly model and joiningProcessId, both texts, or is null")
            present = process(target["model"], change["opened"]["equipment"])
            need(present, f"{target['model']} has no operation for {change['opened']['equipment']}")
            need(present != target["joiningProcessId"], f"{target['model']} has {present} already")
            target = {**target, "from": present}
        return {**_record(c, "option-proposed", now), "target": target}

    def decide(self, c: dict, now: int, need: Callable) -> dict:
        change, options = self._decided_here(c, need), self.known[c["changeId"]]["options"]
        need(options, "nothing was proposed")
        _texts(c, need, "decidedBy", "why")
        adopted, reasons, only = c["adopted"], c["notAdopted"], c["noOtherOption"]
        need(adopted is None or isinstance(adopted, str) and adopted in options, f"no option {adopted!r}")
        need(isinstance(reasons, dict) and reasons.keys() == options.keys() - {adopted} and all(isinstance(v, str) and v for v in reasons.values()),
             f"notAdopted gives a reason for each of {sorted(options.keys() - {adopted})}")
        need((only is None) == (len(options) > 1) and (only is None or isinstance(only, str) and only),
             "noOtherOption says why there was one option only, and is null if there were more")
        if adopted is None:
            need(c["check"] is None, "nothing was adopted, so there is nothing to check")
        else:
            need(options[adopted]["proposedBy"] != c["decidedBy"], "whoever proposed an option does not adopt it")
            _check(c["check"], need)
        return _record(c, "decided", now)

    def report(self, c: dict, now: int, need: Callable, millis: Callable[[object], int]) -> dict:
        _texts(c, need, "reportedBy", "evidenceRef")
        self._new(c, need)
        need(c["why"] is None or isinstance(c["why"], str) and c["why"], "why is a text, or null if nobody knows")
        observed = c["observed"]
        need(isinstance(observed, list) and observed, "observed is a list with at least one entry")
        for o in observed:
            need(isinstance(o, dict) and o.keys() == _OBSERVED and all(isinstance(v, str) and v for v in o.values()),
                 f"an observed change takes exactly {sorted(_OBSERVED)}, all texts")
            need(o["from"] != o["to"] and millis(o["after"]) < millis(o["until"]) <= now, "an observed change has two values and an interval that is over")
            need(_key(o) not in self._observed, f"that change is already recorded as {self._observed.get(_key(o))}")
        need(len({_key(o) for o in observed}) == len(observed), "one observed change is listed twice")
        return _record(c, "reported", now)

    def link_incident(self, c: dict, now: int, need: Callable) -> dict:
        _texts(c, need, "source", "incidentId", "linkedBy", "why")
        need(c["changeId"] in self.known, f"no change {c['changeId']}")
        need((c["source"], c["incidentId"]) not in self.known[c["changeId"]]["incidents"], "that incident is linked already")
        return _record(c, "incident-linked", now)

    def adopted(self, change_id: str, need: Callable) -> tuple[str, dict]:
        """The tool and the target a product definition may be revised to for this change."""
        change = self.known.get(change_id)
        need(change, f"no change {change_id}")
        need("decided" in change and change["decided"]["adopted"], f"change {change_id} is not adopted")
        need("used" not in change, f"a definition was already revised for change {change_id}")
        target = change["options"][change["decided"]["adopted"]]["target"]
        need(target, f"the adopted option of change {change_id} revises no definition")
        return change["opened"]["equipment"], target

    def _new(self, c: dict, need: Callable) -> None:
        need(_ID.fullmatch(c["changeId"]), "changeId is letters, digits, dots, hyphens and underscores")
        need(c["changeId"] not in self.known, f"change {c['changeId']} exists")

    def _decided_here(self, c: dict, need: Callable) -> dict:
        change = self.known.get(c["changeId"])
        need(change, f"no change {c['changeId']}")
        need(change["opened"]["event"] == "opened", f"change {c['changeId']} was found at the machine: there is nothing to decide")
        need("decided" not in change, f"change {c['changeId']} is decided")
        return change


def _key(observed: dict) -> tuple[str, ...]:
    return tuple(observed[k] for k in sorted(_OBSERVED))


def _record(c: dict, event: str, now: int) -> dict:
    return {"event": event, **{k: v for k, v in c.items() if k not in ("commandId", "receivedAt", "op")}, "at": now}


def _texts(c: dict, need: Callable, *names: str) -> None:
    for name in names:
        need(isinstance(c[name], str) and c[name], f"{name} is a text")


def _expected(given: object, need: Callable) -> None:
    need(isinstance(given, dict) and given.keys() == {"measure", "direction"} and isinstance(given["measure"], str) and given["measure"]
         and given["direction"] in DIRECTIONS, f"expected takes exactly measure, a text, and direction, one of {', '.join(DIRECTIONS)}")


def _check(given: object, need: Callable) -> None:
    need(isinstance(given, dict) and given.keys() == {"compare", "records", "passes", "refuseIf"} and all(
        isinstance(given[k], str) and given[k] for k in ("compare", "passes")) and all(
        isinstance(given[k], list) and given[k] and all(isinstance(v, str) and v for v in given[k]) for k in ("records", "refuseIf")),
         "check takes exactly compare and passes, both texts, and records and refuseIf, both lists of texts")
