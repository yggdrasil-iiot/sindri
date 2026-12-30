"""``python -m sindri <verb>``. Exit codes: 0 done, 1 a command was refused, 2 the files cannot be used."""

from __future__ import annotations

import argparse
import heapq
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from sindri import approved
from sindri.attest import attest
from sindri.export import export
from sindri.genealogy import LOCATION
from sindri.journal import Journal, JournalError, replace_file
from sindri.plant import Plant, Refused, millis, stamp
from sindri.quality import REPAIRED, results


def _unique(pairs: list[tuple[str, object]]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a field is given twice")
    return dict(pairs)


def _commands(path: Path) -> Iterator[tuple[int, str, dict]]:
    with open(path, "rb") as lines:
        for number, line in enumerate(lines, 1):
            where = f"{path.name}:{number}"
            try:
                command = json.loads(line, object_pairs_hook=_unique)
                if not isinstance(command, dict):
                    raise ValueError("not an object")
                yield millis(command.get("receivedAt")), where, command
            except (ValueError, Refused) as e:
                raise Refused(f"{where}: {e}") from e


def _apply(plant: Plant, journal: Journal, files: list[Path]) -> int:
    """Commands of all files in the order they were received; those received together in the order of the files."""
    recorded = 0
    for _, where, command in heapq.merge(*map(_commands, files), key=lambda c: c[0]):
        try:
            if plant.seen(command):
                continue
            records = plant.decide(command)
        except Refused as e:
            raise Refused(f"{where}: {e}") from e
        journal.append(command, records)
        plant.apply(command, records)
        recorded += 1
        print(command["commandId"], flush=True)
    return recorded


def _trace(plant: Plant, material: str) -> dict:
    if not plant.genealogy.knows(material):
        raise Refused(f"{material} is not recorded")
    answer = {"material": material}
    for name, found in (("madeOf", plant.genealogy.made_of(material)), ("madeInto", plant.genealogy.made_from(material))):
        answer[name] = {"confirmed": sorted(m for m, sure in found.items() if sure), "candidate": sorted(m for m, sure in found.items() if not sure)}
    carriers = plant.genealogy.carriers
    if coats := carriers.coats_of(material):  # only those recorded for this body; madeOf also has what it may have got instead of another
        answer["coats"] = [{"time": e["eventTime"], **e["sindri:paint"], "confirmed": len(e["sindri:paint"]["batches"]) == 1 and carriers.units(e)[material]}
                           for e in coats]
    if work := plant.genealogy.assembly.history(material):
        answer["assembly"] = [{"time": e["eventTime"], "action": e["bizStep"], "parent": e["parentID"], "parts": e["childEPCs"],
                               "station": e["readPoint"]["id"].removeprefix(LOCATION)} for e in work]
    quality = plant.genealogy.quality
    if material in quality.events:
        answer["quality"] = [{"time": e["eventTime"], "station": e["readPoint"]["id"].removeprefix(LOCATION),
                              **({"repaired": e[REPAIRED]} if REPAIRED in e else {"passed": results(e)})} for e in quality.events[material]]
    if material in quality.shipped:
        answer["shipped"] = quality.shipped[material]
    return answer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sindri")
    parser.add_argument("--data", type=Path, required=True, help="folder of the journal")
    parser.add_argument("--release", type=Path, required=True, help="folder of the release Bifrost published")
    parser.add_argument("--approval", type=Path, required=True, help="the approval attestation of that release")
    parser.add_argument("--trusted-keys", type=Path, required=True, help="public keys the operator trusts")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("apply", help="record commands").add_argument("files", type=Path, nargs="+")
    verbs.add_parser("export", help="write the files other systems read").add_argument("--out", type=Path, required=True)
    verbs.add_parser("trace", help="what a material is made of and went into").add_argument("material")
    verbs.add_parser("hold", help="units to hold for an incident").add_argument("incident")
    verbs.add_parser("checks", help="the two checks of the tool an incident lies between").add_argument("incident")
    verb = verbs.add_parser("attest", help="co-sign a command that carries one of our work permits")
    verb.add_argument("proposal", type=Path)
    verb.add_argument("--as", dest="principal", required=True, help="the name our key is registered under")
    verb.add_argument("--key", type=Path, required=True, help="our Ed25519 private key, PKCS#8 in Base64")
    verb.add_argument("--at", help="when the proposal was received; now if left out")
    verb.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    journal = None
    try:
        rules = approved.load(args.release, args.approval, args.trusted_keys)
        plant = Plant(rules)
        journal = Journal(args.data, {"format": 1, "stream": rules.stream, "approvalSha256": rules.approval_sha256})
        for entry in journal.entries:
            plant.apply(entry["command"], entry["records"])
        if args.verb == "apply":
            print(f"{_apply(plant, journal, args.files)} recorded", file=sys.stderr)
        elif args.verb == "export":
            print(json.dumps(export(journal.entries, rules.stream, args.out)))
        elif args.verb == "attest":
            at = args.at or stamp(time.time_ns() // 1_000_000)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            replace_file(args.out, attest(plant, journal, args.proposal.read_bytes(), args.principal, args.key, args.trusted_keys, at))
        elif args.verb == "trace":
            print(json.dumps(_trace(plant, args.material)))
        elif args.verb == "checks":
            print(json.dumps({"incident": args.incident, **plant.between_checks(args.incident)}))
        else:
            print(json.dumps({"incident": args.incident, **plant.hold(args.incident)}))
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
