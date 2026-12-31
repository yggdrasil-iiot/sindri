"""``python -m sindri.planning <verb>``: what was weighed and decided while a site is still being planned.

The main program starts from a release that Bifrost approved. Before there is a plant there is no release, and that is when most is
decided and least can be undone. This journal has the same form and the same rules for a decision (:mod:`sindri.changes`): options
with what each is expected to bring, a reason for every option left out, and how the effect will be checked. It names the site
instead of an approval, and equipment by the path it is planned to have. No option revises a product definition here.

A decision is never reopened. When its conditions change, a new question follows it, and the options that were left out are still
there with the reasons.

Exit codes: 0 done, 1 a command was refused, 2 the files cannot be used.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from sindri import approved, heads
from sindri.changes import Changes
from sindri.commands import record
from sindri.journal import Journal, JournalError, encode, replace_file
from sindri.plant import Plant, Refused, load_schema, millis, need, stamp

SCHEMA = "urn:sindri:schema:change:1.1.0"
_COMMON = {"commandId", "receivedAt", "op"}
_FIELDS = {"open-change": {"changeId", "equipment", "question", "openedBy", "evidenceRef"},
           "propose-option": {"changeId", "option", "proposedBy", "summary", "why", "expected"},
           "decide-change": {"changeId", "adopted", "decidedBy", "why", "notAdopted", "noOtherOption", "check"}}
_EQUIPMENT = re.compile(r"[a-z][a-z0-9._/-]*(:[a-z][a-z0-9._/-]*)*")


class Planning:
    def __init__(self) -> None:
        self.commands: dict[str, bytes] = {}
        self.clock = 0
        self.changes = Changes()
        self.followed: dict[str, str] = {}  # a decided question -> the one that takes it up again
        self._schema = load_schema("change-1.1.0.schema.json")

    seen = Plant.seen

    def decide(self, command: dict) -> list[dict]:
        fields = _FIELDS.get(command["op"])
        need(fields, f"unknown op {command['op']!r}")
        optional = {"follows"} & command.keys() if command["op"] == "open-change" else set()
        need(command.keys() == _COMMON | fields | optional, f"{command['op']} takes exactly {sorted(_COMMON | fields)}")
        need(isinstance(command["changeId"], str), "changeId is a text")
        now = millis(command["receivedAt"])
        need(now >= self.clock, "receivedAt is earlier than the command before it")
        match command["op"]:
            case "open-change":
                need(isinstance(command["equipment"], str) and _EQUIPMENT.fullmatch(command["equipment"]), "equipment is the path it is planned to have")
                if optional:
                    self._need_followable(command["follows"])
                data = self.changes.open(command, now, need)
            case "propose-option":
                data = self.changes.propose({**command, "target": None}, now, need, lambda model, equipment: None)
            case _:
                data = self.changes.decide(command, now, need)
        error = next(iter(self._schema.iter_errors(data)), None)
        need(error is None, f"change {error and error.json_path}: {error and error.message}")
        return [{"type": "change", "data": data}]

    def apply(self, command: dict, records: list[dict]) -> None:
        self.commands[command["commandId"]] = encode(command)
        self.clock = millis(command["receivedAt"])
        for r in records:
            self.changes.apply(r["data"])
            if "follows" in r["data"]:
                self.followed[r["data"]["follows"]] = r["data"]["changeId"]

    def _need_followable(self, earlier: object) -> None:
        need(isinstance(earlier, str) and "decided" in self.changes.known.get(earlier, {}), f"no decision on {earlier!r} to follow")
        need(earlier not in self.followed, f"{earlier} is followed by {self.followed.get(earlier)} already")

    def why(self, change_id: str) -> dict:
        """The question with everything that was weighed, every question before it, and whether its decision still
        stands: it does until a question that follows it is decided as well."""
        need(change_id in self.changes.known, f"no change {change_id}")
        told, at = [], change_id
        while at:
            change = self.changes.known[at]
            told.append({"question": change["opened"], "options": list(change["options"].values()), "decision": change.get("decided")})
            at = change["opened"].get("follows")
        later = self.followed.get(change_id)
        decided = [i for i in (change_id, later) if i and "decided" in self.changes.known[i]]
        return {"changeId": change_id, "followedBy": later, "stands": decided == [change_id], "history": told}


def export(entries: list[dict], site: str, folder: Path) -> int:
    lines = []
    for number, entry in enumerate(entries, 1):
        for part, r in enumerate(entry["records"], 1):
            at = stamp(r["data"]["at"])
            lines.append(encode({"specversion": "1.0", "id": f"{number:08d}-{part}", "source": f"urn:sindri:planning:{site}", "type": "sindri.change.recorded", "time": at,
                                 "knownat": at, "dataschema": SCHEMA, "datacontenttype": "application/json", "data": r["data"]}) + b"\n")
    folder.mkdir(parents=True, exist_ok=True)
    replace_file(folder / "changes.jsonl", b"".join(lines))
    return len(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sindri.planning")
    parser.add_argument("--data", type=Path, required=True, help="folder of the planning journal, not that of a running plant")
    parser.add_argument("--site", required=True, help="the site that is planned")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("apply", help="record commands").add_argument("files", type=Path, nargs="+")
    verbs.add_parser("export", help="write changes.jsonl").add_argument("--out", type=Path, required=True)
    verbs.add_parser("why", help="what was weighed for a question, and whether the decision still stands").add_argument("change")
    heads.add_verbs(verbs)
    args = parser.parse_args(argv)
    journal = None
    try:
        need(_EQUIPMENT.fullmatch(args.site), "site is a name as it stands in an equipment path")
        planning = Planning()
        journal = Journal(args.data, {"format": 1, "planning": args.site})
        for entry in journal.entries:
            planning.apply(entry["command"], entry["records"])
        if args.verb == "apply":
            print(f"{record(planning, journal, args.files)} recorded", file=sys.stderr)
        elif args.verb == "export":
            print(json.dumps({"change": export(journal.entries, args.site, args.out)}))
        elif args.verb == "why":
            print(json.dumps(planning.why(args.change)))
        else:
            heads.run(args)
        return 0
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    except (approved.ApprovalError, JournalError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        if journal:
            journal.close()


if __name__ == "__main__":
    sys.exit(main())
