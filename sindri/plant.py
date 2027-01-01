"""The rules of the system: which commands are accepted, and which records they produce.

``decide`` checks a command against the present state and returns records without changing anything.
``apply`` folds records into the state. After a restart the state comes from the recorded records, so
a later change of the rules does not rewrite what was recorded.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from importlib.resources import files

from jsonschema import Draft202012Validator

from sindri.approved import Approved, ApprovalError
from sindri.carriers import IDENTITY, PAINT, Carriers
from sindri.changes import Changes
from sindri.checks import WITHDRAWN
from sindri.continuity import BAD, CHECK, COMPONENT, COUNTER, READING, SERIAL, UNPRINTABLE, URI
from sindri.genealogy import LOCATION, NUMBER, START, UNIT, Genealogy
from sindri.journal import encode
from sindri.quality import CHARACTERISTIC, CONFORMS, REPAIRED

ARRIVING = "urn:epcglobal:cbv:bizstep:arriving"
DEPARTING = "urn:epcglobal:cbv:bizstep:departing"
PART = "urn:sindri:part:"
ASSET = "urn:sindri:asset:"
INCORRECT_DATA = "urn:epcglobal:cbv:er:incorrect_data"
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
_COMMON = {"commandId", "receivedAt", "op"}
_OPTIONAL = {"define-product": {"parts", "inspections", "coats", "changeId"}, "create-order": {"operations", "model"}, "check-tool": {"reading"}, "transform": {"model", "partNumber", "station", "startedAt"},
             "paint": {"repaintReason", "station", "startedAt", "layer"}}
_NAME = re.compile(r"[A-Za-z0-9.-]+")
_UNECE = re.compile(r"[A-Z0-9]{2,3}")


class Refused(Exception):
    """The command breaks a rule. Nothing was recorded."""


def need(condition: object, why: str) -> None:
    if not condition:
        raise Refused(why)


def millis(stamp: object) -> int:
    need(isinstance(stamp, str) and _STAMP.fullmatch(stamp), f"not a UTC time with milliseconds: {stamp!r}")
    try:
        at = datetime.fromisoformat(stamp)
    except ValueError as e:
        raise Refused(f"no such time: {stamp}") from e
    return (at - datetime(1970, 1, 1, tzinfo=UTC)) // (datetime.resolution * 1000)


def stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"


def _number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _printable(value: object) -> bool:
    """No text holds a line break, another control character or half a character."""
    if isinstance(value, dict):
        return all(_printable(k) and _printable(v) for k, v in value.items())
    return all(map(_printable, value)) if isinstance(value, list) else not isinstance(value, str) or value.isprintable()


def load_schema(name: str, sha256: str | None = None) -> Draft202012Validator:
    raw = files("sindri").joinpath("schemas", name).read_bytes()
    if sha256 is not None and hashlib.sha256(raw).hexdigest() != sha256:
        raise ApprovalError(f"the approved binding names another version of {name}")
    return Draft202012Validator(json.loads(raw))


class Plant:
    def __init__(self, approved: Approved):
        self.approved = approved
        self._schemas = {
            "occupancy": load_schema("occupancy-1.0.0.schema.json", approved.occupancy["format"]["schemaSha256"]),
            "incident": load_schema("incident-1.0.0.schema.json", approved.incident["format"]["schemaSha256"]),
            "genealogy": load_schema("genealogy-1.8.0.schema.json"),
            "change": load_schema("change-1.0.0.schema.json"),
            "incident-check": load_schema("incident-check-1.0.0.schema.json"),
            "counter-break": load_schema("counter-break-1.0.0.schema.json")}
        self._unit_id = re.compile(approved.occupancy["identity"]["pattern"])
        self._source, = approved.occupancy["sources"]
        self.commands: dict[str, bytes] = {}
        self.clock = 0
        self.orders: dict[str, dict] = {}       # order id -> latest order record
        self.order_of: dict[str, str] = {}      # unit id -> order id
        self.products: dict[str, dict] = {}     # car model -> latest revision of its joining processes
        self.visits: list[dict] = []            # arrival and, once it is known, the valid departure
        self._visit_of: dict[str, dict] = {}    # event id -> its visit
        self._events = 0
        self.incidents: dict[str, list[dict]] = {}
        self.permits: dict[tuple[str, str], dict] = {}   # (arrival event, tool) -> work permit
        self.attested: dict[tuple[str, str], dict] = {}  # the same key -> the one command co-signed for that permit
        self.cleared: dict[tuple[str, int], set[str]] = {}  # (incident, its revision) -> units somebody checked and cleared
        self.genealogy = Genealogy()
        self.changes = Changes()

    # -- commands ------------------------------------------------------------------------------------

    def seen(self, command: dict) -> bool:
        """True if this very command is already recorded: a retry changes nothing."""
        need(_printable(command), "a text holds a character that cannot be printed")
        for name in ("commandId", "op"):
            need(isinstance(command.get(name), str) and command[name], f"{name} is a text")
        known = self.commands.get(command["commandId"])
        need(known is None or known == encode(command), f"command id {command['commandId']} was used for another command")
        return known is not None

    def decide(self, command: dict) -> list[dict]:
        handler, fields = {
            "define-product": (self._define_product, {"model", "operations"}),
            "create-order": (self._create_order, {"orderId", "unitId"}),
            "release-order": (self._release_order, {"orderId"}),
            "end-order": (self._end_order, {"orderId"}),
            "arrive": (self._arrive, {"unitId", "station", "scannedAt"}),
            "depart": (self._depart, {"unitId", "station", "scannedAt"}),
            "correct-departure": (self._correct_departure, {"eventId", "scannedAt"}),
            "issue-permit": (self._issue_permit, {"unitId", "equipment"}),
            "attest-command": (self._attest, {"arrivalEventId", "equipment", "payloadSha256"}),
            "report-incident": (self._report, {"incidentId", "source", "equipment", "kind", "detectedAt", "suspectFrom",
                                               "suspectTo", "evidenceRef"}),
            "revise-incident": (self._revise, {"incidentId", "suspectFrom", "suspectTo"}),
            "withdraw-incident": (self._withdraw, {"incidentId"}),
            "clear-unit": (self._clear_unit, {"incidentId", "unitId", "evidenceRef"}),
            "inspect": (self._inspect, {"happenedAt", "startedAt", "station", "unitId", "results"}),
            "rework": (self._rework, {"happenedAt", "startedAt", "station", "unitId", "characteristics"}),
            "check-tool": (self._check_tool, {"happenedAt", "startedAt", "equipment", "asset", "gauge", "procedure", "results", "counter"}),
            "withdraw-check": (self._withdraw_check, {"eventId", "withdrawnBy", "why"}),
            "link-check": (self._link_check, {"source", "incidentId", "revision", "failedCheck", "linkedBy", "why"}),
            "report-counter-break": (self._report_break, {"equipment", "asset", "happenedFrom", "happenedTo", "why", "reportedBy", "evidenceRef"}),
            "withdraw-counter-break": (self._withdraw_break, {"breakId", "withdrawnBy", "why"}),
            "ship": (self._ship, {"happenedAt", "unitId"}),
            "receive-coils": (self._receive_coils, {"happenedAt", "epcList"}),
            "transform": (self._transform, {"happenedAt", "inputEPCList", "inputQuantityList", "outputEPCList",
                                            "outputQuantityList"}),
            "receive-parts": (self._receive_parts, {"happenedAt", "epcList", "partNumber"}),
            "install": (self._install, {"happenedAt", "startedAt", "station", "parent", "parts"}),
            "remove": (self._remove, {"happenedAt", "startedAt", "station", "parent", "parts"}),
            "receive-paint": (self._receive_paint, {"happenedAt", "batch", "colour"}),
            "load-carrier": (self._load_carrier, {"happenedAt", "carrier", "unit"}),
            "unload-carrier": (self._unload_carrier, {"happenedAt", "carrier"}),
            "paint": (self._coat, {"happenedAt", "carrier", "batches"}),
            "read-identity": (self._read_identity, {"happenedAt", "carrier", "unit", "readingRef"}),
            "withdraw-reading": (self._withdraw_reading, {"eventId"}),
            "correct-carriers": (self._correct_carriers, {"happenedAt", "carried"}),
            "open-change": (self._open_change, {"changeId", "equipment", "question", "openedBy", "evidenceRef"}),
            "propose-option": (self._propose_option, {"changeId", "option", "proposedBy", "summary", "why", "expected", "target"}),
            "decide-change": (self._decide_change, {"changeId", "adopted", "decidedBy", "why", "notAdopted", "noOtherOption", "check"}),
            "report-change": (self._report_change, {"changeId", "equipment", "reportedBy", "why", "evidenceRef", "observed"}),
            "link-incident": (self._link_incident, {"changeId", "source", "incidentId", "linkedBy", "why"}),
        }.get(command["op"], (None, None))
        need(handler, f"unknown op {command['op']!r}")
        optional = _OPTIONAL.get(command["op"], set()) & command.keys()
        need(command.keys() == _COMMON | fields | optional, f"{command['op']} takes exactly {sorted(_COMMON | fields)}")
        for name in ("orderId", "unitId", "station", "eventId", "incidentId", "equipment", "arrivalEventId", "payloadSha256", "changeId"):
            need(isinstance(command.get(name, ""), str), f"{name} is a text")
        for name in ("model", "colour", "repaintReason", "partNumber", "layer"):
            need(name not in command or isinstance(command[name], str) and _NAME.fullmatch(command[name]),
                 f"{name} is letters, digits, dots and hyphens")
        now = millis(command["receivedAt"])
        need(now >= self.clock, "receivedAt is earlier than the command before it")
        records = handler(command, now)
        for record in records:
            if record["type"] in self._schemas:
                error = next(iter(self._schemas[record["type"]].iter_errors(record["data"])), None)
                need(error is None, f"{record['type']} {error and error.json_path}: {error and error.message}")
        return records

    def apply(self, command: dict, records: list[dict]) -> None:
        self.commands[command["commandId"]] = encode(command)
        self.clock = millis(command["receivedAt"])
        for record in records:
            data = record["data"]
            match record["type"]:
                case "product":
                    self.products[data["model"]] = data
                    if "changeId" in data:
                        self.changes.used(data["changeId"])
                case "order":
                    self.orders[data["orderId"]] = data
                    self.order_of[data["unitId"]] = data["orderId"]
                case "occupancy":
                    self._apply_occupancy(data)
                case "incident":
                    self.incidents.setdefault(data["incidentId"], []).append(data)
                case "permit":
                    self.permits[data["arrivalEventId"], data["equipment"]] = data
                case "attestation":
                    self.attested[data["arrivalEventId"], data["equipment"]] = data
                case "clearance":
                    self.cleared.setdefault((data["incidentId"], data["revision"]), set()).add(data["unitId"])
                case "genealogy":
                    self.genealogy.apply(data)
                case "change":
                    self.changes.apply(data)
                case "incident-check":
                    self.genealogy.checks.links[data["source"], data["incidentId"]] = data
                case "counter-break":
                    self.genealogy.checks.apply_break(data)

    # -- work orders ---------------------------------------------------------------------------------
    # State names from OPC UA Job Control (OPC 10031-4).

    @staticmethod
    def _order(order: dict, state: str, now: int) -> dict:
        return {"type": "order", "data": {**order, "state": state, "at": now}}

    def _operations(self, given: object) -> list[dict]:
        """The joining process each tool must run for this unit. A tool is an approved equipment directly in a station of the line."""
        need(isinstance(given, list) and given, "operations is a list with at least one entry")
        for operation in given:
            need(isinstance(operation, dict) and operation.keys() == {"equipment", "joiningProcessId"}
                 and all(isinstance(v, str) and v for v in operation.values()),
                 "an operation takes exactly equipment and joiningProcessId, both texts")
            tool = operation["equipment"]
            need(tool in self.approved.equipment and tool.rpartition(":")[0] in self.approved.tooled,
                 f"{tool} is not an approved tool of a station of the line")
        tools = [operation["equipment"] for operation in given]
        need(len(set(tools)) == len(tools), "one tool has two operations")
        return given

    def _define_product(self, c: dict, now: int) -> list[dict]:
        """Which joining process each tool runs for a car model, which parts it gets where, which layers of paint it gets, and
        what is inspected before it leaves. Orders keep the revision they were checked against."""
        known, operations = self.products.get(c["model"]), self._operations(c["operations"])
        more = {k: check(c[k]) for k, check in (("parts", self._part_list), ("inspections", self._inspection_list), ("coats", self._coat_list)) if k in c}
        need(known is None or self._by_tool(known["operations"]) != self._by_tool(operations)
             or any(known.get(k) != more.get(k) for k in ("parts", "inspections", "coats")), "the definition changes nothing")
        listed = {"parts": {p["partNumber"] for p in more.get("parts", [])}, "coats": {w["layer"] for w in more.get("coats", [])}}
        for entry in more.get("inspections", []):
            for kind, names in entry.get("doubtedBy", {}).items():
                need(listed[kind].issuperset(names), f"what makes {entry['characteristic']} doubtful is among the {kind} of the definition")
        if "changeId" in c:
            tool, target = self.changes.adopted(c["changeId"], need)
            need(known and target["model"] == c["model"], f"change {c['changeId']} is about {target['model']}")
            before = self._by_tool(known["operations"])
            need(before.get(tool) == target["from"], f"{c['model']} no longer has {target['from']} at {tool}, which was to be changed")
            need(self._by_tool(operations) == before | {tool: target["joiningProcessId"]} and all(known.get(k) == more.get(k) for k in ("parts", "inspections", "coats")),
                 f"change {c['changeId']} was adopted for {target['joiningProcessId']} at {tool} and nothing else")
            more["changeId"] = c["changeId"]
        return [{"type": "product", "data": {"model": c["model"], "revision": known["revision"] + 1 if known else 1,
                                             "operations": operations, **more, "at": now}}]

    # -- why the line is changed -----------------------------------------------------------------------

    def _tool(self, tool: str) -> None:
        need(tool in self.approved.equipment, f"{tool} is not in the approved hierarchy")

    def _open_change(self, c: dict, now: int) -> list[dict]:
        self._tool(c["equipment"])
        return [{"type": "change", "data": self.changes.open(c, now, need)}]

    def _propose_option(self, c: dict, now: int) -> list[dict]:
        present = lambda model, tool: self._by_tool(self.products.get(model, {"operations": []})["operations"]).get(tool)
        return [{"type": "change", "data": self.changes.propose(c, now, need, present)}]

    def _decide_change(self, c: dict, now: int) -> list[dict]:
        return [{"type": "change", "data": self.changes.decide(c, now, need)}]

    def _report_change(self, c: dict, now: int) -> list[dict]:
        self._tool(c["equipment"])
        return [{"type": "change", "data": self.changes.report(c, now, need, millis)}]

    def _link_incident(self, c: dict, now: int) -> list[dict]:
        return [{"type": "change", "data": self.changes.link_incident(c, now, need)}]

    def _part_list(self, given: object) -> list[dict]:
        """Part numbers with their count, the stations that put them on and, for a part of a part, what it goes into."""
        need(isinstance(given, list) and given, "parts is a list with at least one entry")
        into: dict[str, str | None] = {}
        for entry in given:
            need(isinstance(entry, dict) and entry.keys() - {"into"} == {"partNumber", "quantity", "stations"},
                 "a part takes exactly partNumber, quantity, stations and, if it goes into a part, into")
            number, stations = entry["partNumber"], entry["stations"]
            need(isinstance(number, str) and _NAME.fullmatch(number), "partNumber is letters, digits, dots and hyphens")
            need(number not in into, f"{number} is listed twice")
            need(type(entry["quantity"]) is int and entry["quantity"] > 0, "quantity is a whole number above zero")
            need(isinstance(stations, list) and stations and all(isinstance(s, str) and s in self.approved.stations for s in stations),
                 f"the stations of {number} are approved stations")
            need(entry.get("into", "") is not None, "into is a part number")
            into[number] = entry.get("into")
        for number in into:
            at, seen = into[number], {number}
            while at is not None:
                need(isinstance(at, str) and at in into, f"{number} goes into {at}, which is not listed")
                need(at not in seen, f"{number} goes into itself")
                seen.add(at)
                at = into[at]
        return given

    def _inspection_list(self, given: object) -> list[dict]:
        """What is inspected and where. A measured characteristic has a unit, as EPCIS asks a UN/CEFACT code, and at least one limit.
        doubtedBy names the parts and layers whose later work asks for another inspection. Without it any later work does."""
        need(isinstance(given, list) and given, "inspections is a list with at least one entry")
        for entry in given:
            need(isinstance(entry, dict) and entry.keys() - {"min", "max", "uom", "doubtedBy"} == {"characteristic", "stations"},
                 "an inspection takes exactly characteristic, stations, doubtedBy if not all later work bears on it and, if it is measured, uom with min, max or both")
            name, stations, limits = entry["characteristic"], entry["stations"], [entry[k] for k in ("min", "max") if k in entry]
            need(isinstance(name, str) and _NAME.fullmatch(name), "characteristic is letters, digits, dots and hyphens")
            need(isinstance(stations, list) and stations and all(isinstance(s, str) and s in self.approved.scanned for s in stations),
                 f"{name} is inspected at approved stations where cars are scanned")
            need(("uom" in entry) == bool(limits) and all(map(_number, limits)) and limits == sorted(limits), f"the limits of {name} are numbers with a unit")
            need(not limits or isinstance(entry["uom"], str) and _UNECE.fullmatch(entry["uom"]), "uom is a UN/CEFACT code")
            bears = entry.get("doubtedBy", {"parts": [], "coats": []})
            need(isinstance(bears, dict) and bears.keys() == {"parts", "coats"} and all(
                isinstance(names, list) and all(isinstance(n, str) for n in names) and len(set(names)) == len(names) for names in bears.values()),
                f"what makes {name} doubtful is given as parts and coats, two lists of different names")
        names = [entry["characteristic"] for entry in given]
        need(len(set(names)) == len(names), "a characteristic is listed twice")
        return given

    def _coat_list(self, given: object) -> list[dict]:
        """The layers in the order in which they are applied, where that is done and, if a layer is baked, where and how long."""
        need(isinstance(given, list) and given, "coats is a list with at least one entry")
        for entry in given:
            need(isinstance(entry, dict) and entry.keys() - {"cure"} == {"layer", "stations"}, "a coat takes exactly layer, stations and, if it is baked, cure")
            name, cure = entry["layer"], entry.get("cure", {"stations": [], "seconds": 1})
            need(isinstance(name, str) and _NAME.fullmatch(name), "layer is letters, digits, dots and hyphens")
            need(isinstance(cure, dict) and cure.keys() == {"stations", "seconds"} and type(cure["seconds"]) is int and cure["seconds"] > 0,
                 "cure takes exactly stations and seconds, a whole number above zero")
            for stations, known in ((entry["stations"], self.approved.stations), (cure["stations"], self.approved.scanned)):
                need(isinstance(stations, list) and all(isinstance(s, str) and s in known for s in stations) and (stations or "cure" not in entry),
                     f"{name} is applied at approved stations and baked where cars are scanned")
            need(entry["stations"], f"{name} is applied somewhere")
        names = [entry["layer"] for entry in given]
        need(len(set(names)) == len(names), "a layer is listed twice")
        return given

    @staticmethod
    def _by_tool(operations: list[dict]) -> dict[str, str]:
        return {o["equipment"]: o["joiningProcessId"] for o in operations}

    def _create_order(self, c: dict, now: int) -> list[dict]:
        need(c["orderId"] and c["orderId"] not in self.orders, f"order {c['orderId']} exists")
        need(self._unit_id.fullmatch(c["unitId"]), f"{c['unitId']} is not a unit id of this line")
        need(c["unitId"] not in self.order_of, f"unit {c['unitId']} already has an order")
        order = {"orderId": c["orderId"], "unitId": c["unitId"]}
        if "operations" in c:
            order["operations"] = self._operations(c["operations"])
        built = self.genealogy.models.get(UNIT + c["unitId"])
        if "model" in c:
            product = self.products.get(c["model"])
            need(product, f"no product {c['model']}")
            need(built == c["model"], f"unit {c['unitId']} is {built or 'not recorded as a body with a model'}, not {c['model']}")
            need(self._by_tool(order.get("operations", [])) == self._by_tool(product["operations"]),
                 f"the operations are not those of {c['model']} revision {product['revision']}")
            order |= {"model": c["model"], "productRevision": product["revision"]}
            order |= {k: product[k] for k in ("parts", "inspections", "coats") if k in product}
        else:
            need(built is None, f"unit {c['unitId']} is a {built}: its order names the model")
        return [self._order(order, "NotAllowedToStart", now)]

    def _known_order(self, order_id: str, *states: str) -> dict:
        order = self.orders.get(order_id)
        need(order, f"no order {order_id}")
        need(order["state"] in states, f"order {order_id} is {order['state']}")
        return order

    def _release_order(self, c: dict, now: int) -> list[dict]:
        order = self._known_order(c["orderId"], "NotAllowedToStart")
        return [self._order(order, "AllowedToStart", now)]

    def _end_order(self, c: dict, now: int) -> list[dict]:
        order = self._known_order(c["orderId"], "Running")
        need(not self._open(unitId=order["unitId"]), f"unit {order['unitId']} is still in a station")
        short = self.genealogy.assembly.missing(UNIT + order["unitId"], order.get("parts", []))
        need(short is None, f"unit {order['unitId']} lacks {short}")
        self._need_good(order)
        return [self._order(order, "Ended", now)]

    def _need_good(self, order: dict) -> None:
        unit = UNIT + order["unitId"]
        last = {layer: e["eventTime"] for layer, e in self.genealogy.carriers.last_coats(unit).items()}
        why = self._paint_problem(unit, order.get("coats", [])) or self.genealogy.quality.problem(
            unit, order.get("inspections", []), self.genealogy.assembly, last)
        need(why is None, f"unit {order['unitId']} may not leave: {why}")

    # -- work permits --------------------------------------------------------------------------------
    # A tool may run a joining process for the unit that stands at it, once per visit.

    def _issue_permit(self, c: dict, now: int) -> list[dict]:
        unit, tool = c["unitId"], c["equipment"]
        need(unit in self.order_of, f"unit {unit} has no order")
        order = self._known_order(self.order_of[unit], "Running")
        process = next((o["joiningProcessId"] for o in order.get("operations", []) if o["equipment"] == tool), None)
        need(process, f"order {order['orderId']} has no operation for {tool}")
        visit = self._open(unitId=unit, readPoint=tool.rpartition(":")[0])
        need(visit, f"unit {unit} is not at {tool}")
        arrival = visit["arrival"]["eventId"]
        need((arrival, tool) not in self.permits, f"{tool} already has a permit for this visit")
        return [{"type": "permit", "data": {"orderId": order["orderId"], "unitId": unit, "equipment": tool, "joiningProcessId": process,
                                            "arrivalEventId": arrival}}]

    def _attest(self, c: dict, now: int) -> list[dict]:
        permit = self.permits.get((c["arrivalEventId"], c["equipment"]))
        need(permit, "no such work permit")
        need((c["arrivalEventId"], c["equipment"]) not in self.attested, "another command was co-signed for this permit")
        need(self._visit_of[permit["arrivalEventId"]]["departure"] is None, f"unit {permit['unitId']} has left")
        need(re.fullmatch("[0-9a-f]{64}", c["payloadSha256"]), "payloadSha256 is a SHA-256")
        return [{"type": "attestation", "data": {k: c[k] for k in ("arrivalEventId", "equipment", "payloadSha256")}}]

    # -- station visits ------------------------------------------------------------------------------

    def _open(self, **where: str) -> dict | None:
        return next((v for v in self.visits if v["departure"] is None
                     and all(v["arrival"][k] == x for k, x in where.items())), None)

    def _event(self, number: int, **fields: object) -> dict:
        return {"type": "occupancy", "data": {"eventId": f"{self._source}-{self._events + number:08d}", "action": "OBSERVE",
                                              "source": self._source, **fields}}

    def _arrive(self, c: dict, now: int) -> list[dict]:
        unit, station, at = c["unitId"], c["station"], millis(c["scannedAt"])
        need(station in self.approved.scanned, f"{station} is not an approved station of the line")
        need(unit in self.order_of, f"unit {unit} has no order")
        order = self._known_order(self.order_of[unit], "AllowedToStart", "Running")
        event = self._arrival(unit, station, at, now)
        start = [self._order(order, "Running", now)] if order["state"] == "AllowedToStart" else []
        return [*start, event]

    def _arrival(self, unit: str, station: str, at: int, now: int) -> dict:
        need(not self._open(unitId=unit), f"unit {unit} is still in a station")
        here = [v for v in self.visits if v["arrival"]["readPoint"] == station]
        room = self.approved.capacity.get(station, 1)
        need(sum(v["departure"] is None for v in here) < room, f"{station} is occupied")
        need(at <= now, "scanned after it was received")
        need(all(v["departure"]["eventTime"] <= at for v in self.visits if v["arrival"]["unitId"] == unit)
             and sum(v["departure"] is None or v["departure"]["eventTime"] > at for v in here) < room, "scanned before an earlier visit ended")
        seq = 1 + sum(v["arrival"]["readPoint"] == station for v in self.visits)
        return self._event(1, bizStep=ARRIVING, readPoint=station, unitId=unit, visitSeq=seq, eventTime=at, recordTime=now)

    def _depart(self, c: dict, now: int) -> list[dict]:
        need(c["station"] in self.approved.stations, f"{c['station']} is not an approved station")
        visit = self._open(unitId=c["unitId"], readPoint=c["station"])
        need(visit, f"unit {c['unitId']} did not arrive at {c['station']}")
        at = millis(c["scannedAt"])
        need(visit["arrival"]["eventTime"] < at <= now, "a departure lies after its arrival and is not in the future")
        need(at >= self._work_ended(visit["arrival"]), "work on the unit ended later than that")
        return [self._departure(1, visit["arrival"], at, now)]

    def _work_ended(self, arrival: dict) -> int:
        """When the last work was done during the visit: on parts, an inspection, a repair or a coat. 0 if none was."""
        place, unit = {"id": LOCATION + arrival["readPoint"]}, UNIT + arrival["unitId"]
        done = [e for e, root in self.genealogy.assembly.events if root == unit] + self.genealogy.quality.events.get(unit, []) \
            + [e for e in self.genealogy.carriers.coats_of(unit) if "readPoint" in e]
        return max((millis(e["eventTime"]) for e in done if e["readPoint"] == place and millis(e[START]) >= arrival["eventTime"]), default=0)

    def _departure(self, number: int, arrival: dict, at: int, now: int) -> dict:
        kept = {k: arrival[k] for k in ("readPoint", "unitId", "visitSeq")}
        return self._event(number, bizStep=DEPARTING, arrivalEventId=arrival["eventId"], eventTime=at, recordTime=now, **kept)

    def _correct_departure(self, c: dict, now: int) -> list[dict]:
        """EPCIS: the wrong event is declared an error under its own id, and a new event takes its place."""
        visit = self._visit_of.get(c["eventId"])
        need(visit and visit["departure"] and visit["departure"]["eventId"] == c["eventId"], f"{c['eventId']} is not a valid departure")
        arrival, at = visit["arrival"], millis(c["scannedAt"])
        need(arrival["readPoint"] in self.approved.scanned, "this departure is the end of the work that made the body")
        need(at != visit["departure"]["eventTime"], "the corrected time is the recorded one")
        need(arrival["eventTime"] < at <= now, "a departure lies after its arrival and is not in the future")
        need(at >= self._work_ended(arrival), "work on the unit ended later than that")
        later = [v["arrival"] for v in self.visits if v is not visit and arrival["eventTime"] < v["arrival"]["eventTime"] < at]
        here = [v for v in self.visits if v is not visit and v["arrival"]["readPoint"] == arrival["readPoint"]]
        for other in later:
            inside = sum(v["arrival"]["eventTime"] <= other["eventTime"] and (v["departure"] is None or v["departure"]["eventTime"] > other["eventTime"])
                         for v in here) if other["readPoint"] == arrival["readPoint"] else 0
            need(other["unitId"] != arrival["unitId"] and inside < self.approved.capacity.get(arrival["readPoint"], 1),
                 "the corrected time lies in the next visit")
        new = self._departure(1, arrival, at, now)
        declared = {**visit["departure"], "recordTime": now, "errorDeclaration": {
            "declarationTime": now, "reason": INCORRECT_DATA, "correctiveEventIDs": [new["data"]["eventId"]]}}
        return [{"type": "occupancy", "data": declared}, new]

    def _apply_occupancy(self, event: dict) -> None:
        if "errorDeclaration" in event:
            self._visit_of[event["eventId"]]["departure"] = None
            return
        self._events += 1
        if event["bizStep"] == ARRIVING:
            visit = {"arrival": event, "departure": None}
            self.visits.append(visit)
        else:
            visit = self._visit_of[event["arrivalEventId"]]
            visit["departure"] = event
        self._visit_of[event["eventId"]] = visit

    # -- quality incidents ---------------------------------------------------------------------------

    @staticmethod
    def _suspect(c: dict, now: int) -> dict:
        start, end = millis(c["suspectFrom"]), None if c["suspectTo"] is None else millis(c["suspectTo"])
        need(start <= now and (end is None or start < end <= now), "the suspect interval is empty or in the future")
        return {"suspectFrom": start, "suspectTo": end, "status": "open" if end is None else "closed"}

    def _station_of(self, equipment: str) -> str:
        need(equipment in self.approved.equipment, f"{equipment} is not in the approved hierarchy")
        station = next((s for s in self.approved.stations if (equipment + ":").startswith(s + ":")), None)
        need(station, f"{equipment} is not in a station")
        return station

    def _report(self, c: dict, now: int) -> list[dict]:
        need(c["incidentId"] not in self.incidents, f"incident {c['incidentId']} exists")
        station = self._station_of(c["equipment"])
        need(c["kind"] in self.approved.incident["kinds"], f"kind {c['kind']!r} is not approved for this line")
        detected = millis(c["detectedAt"])
        need(detected <= now, "detected after it was received")
        return [{"type": "incident", "data": {
            "incidentId": c["incidentId"], "revision": 1, "stationRef": station, "equipmentRef": c["equipment"], "kind": c["kind"],
            "detectedAt": detected, "revisionEventTime": detected, **self._suspect(c, now), "evidenceRef": c["evidenceRef"],
            "source": c["source"]}}]

    def _next_revision(self, c: dict, now: int, **changed: object) -> list[dict]:
        known = self.incidents.get(c["incidentId"])
        need(known, f"no incident {c['incidentId']}")
        last = known[-1]
        need(last["status"] != "withdrawn", f"incident {c['incidentId']} is withdrawn")
        need(now > last["revisionEventTime"], "a revision is later than the one before it")
        need(any(last[k] != v for k, v in changed.items()), "the revision changes nothing")
        return [{"type": "incident", "data": {**last, "revision": last["revision"] + 1, "revisionEventTime": now, **changed}}]

    def _revise(self, c: dict, now: int) -> list[dict]:
        return self._next_revision(c, now, **self._suspect(c, now))

    def _withdraw(self, c: dict, now: int) -> list[dict]:
        return self._next_revision(c, now, status="withdrawn")

    def hold(self, incident_id: str) -> dict:
        """What to hold for an incident. Cars are seen in a station of the line and in one that makes bodies; which of them
        the suspect tool worked on is Forseti's question. If parts are made in such a station too, the cars that hold one made
        then are named as well, wherever they were. Any other station works on what a car is made of, on a part that is
        off its car, or on a body that is known by its skid, so the genealogy answers, with how sure it is."""
        need(incident_id in self.incidents, f"no incident {incident_id}")
        i = self.incidents[incident_id][-1]
        station = i["stationRef"]
        if station in self.approved.scanned or any(v["arrival"]["readPoint"] == station for v in self.visits):
            holding = self._holding_parts(i)
            units = sorted({*self._units_in(i), *holding})
            return {"units": units, **({"holdingParts": holding} if holding else {}), **self._left(units, incident_id)}
        found = self.genealogy.worked_on(station, stamp(i["suspectFrom"]), None if i["suspectTo"] is None else stamp(i["suspectTo"]))
        need(found is not None, f"no work is recorded at {station}: the records do not say which units to hold")
        if i["status"] == "withdrawn":
            found = {}
        names = {unit.removeprefix(UNIT): sure for unit, sure in found.items()}
        return {"units": sorted(names), "confirmed": sorted(u for u, sure in names.items() if sure),
                "candidate": sorted(u for u, sure in names.items() if not sure), **self._left(names, incident_id)}

    def _holding_parts(self, i: dict) -> list[str]:
        """Cars that got a part which was made in the station then. Such a car may have come later, or never."""
        if i["status"] == "withdrawn":
            return []
        found = self.genealogy.worked_on(i["stationRef"], stamp(i["suspectFrom"]), None if i["suspectTo"] is None else stamp(i["suspectTo"]), parts_only=True)
        return sorted(unit.removeprefix(UNIT) for unit in found or {})

    def _left(self, units: list[str] | dict, incident_id: str) -> dict[str, list[str]]:
        """Which of them were cleared of the incident as it stands, and which have left the plant. Nothing if none was."""
        cleared, shipped = self.cleared.get((incident_id, self.incidents[incident_id][-1]["revision"]), ()), self.genealogy.quality.shipped
        found = {"cleared": sorted(u for u in units if u in cleared), "shipped": sorted(u for u in units if UNIT + u in shipped)}
        return {k: v for k, v in found.items() if v}

    def _clear_unit(self, c: dict, now: int) -> list[dict]:
        """Somebody checked a held car and says it is good. That holds for the incident as it stands: a revision asks again."""
        need(isinstance(c["evidenceRef"], str) and c["evidenceRef"], "evidenceRef is a text")
        held = self.hold(c["incidentId"])
        need(c["unitId"] in held["units"], f"unit {c['unitId']} is not held for incident {c['incidentId']}")
        need(c["unitId"] not in held.get("cleared", []), f"unit {c['unitId']} is already cleared")
        return [{"type": "clearance", "data": {"incidentId": c["incidentId"], "revision": self.incidents[c["incidentId"]][-1]["revision"],
                                               "unitId": c["unitId"], "evidenceRef": c["evidenceRef"], "at": now}}]

    def _units_in(self, i: dict) -> list[str]:
        if i["status"] == "withdrawn":
            return []
        return sorted({v["arrival"]["unitId"] for v in self.visits if v["arrival"]["readPoint"] == i["stationRef"]
                       and (i["suspectTo"] is None or v["arrival"]["eventTime"] < i["suspectTo"])
                       and (v["departure"] is None or v["departure"]["eventTime"] > i["suspectFrom"])})

    # -- material ------------------------------------------------------------------------------------

    def _material(self, c: dict, now: int, kind: str, **fields: object) -> list[dict]:
        at = millis(c["happenedAt"])
        need(at <= now, "happened after it was received")
        return [{"type": "genealogy", "data": {
            "type": kind, "eventID": f"urn:sindri:event:{self.approved.stream}:{len(self.genealogy.events) + 1:08d}",
            "eventTime": stamp(at), "recordTime": stamp(now), "eventTimeZoneOffset": "+00:00", **fields}}]

    def _place(self, c: dict, unit: str | None = None, parts: bool = False) -> dict:
        """Where the work was done and when it began. Both are given or neither: an incident is about a station and a time.
        unit: a body that may be worked on where cars are scanned, during its visit. parts: only parts are made, which may also be
        done where cars are scanned, whether one is there or not."""
        need(("station" in c) == ("startedAt" in c), "station and startedAt are given together")
        if "station" not in c:
            return {}
        station, began = c["station"], millis(c["startedAt"])
        need(began < millis(c["happenedAt"]), "the work ended before it began")
        if unit and station in self.approved.scanned:
            self._need_there(unit, station, began, millis(c["happenedAt"]))
        else:
            need(station in self.approved.stations and (parts or station not in self.approved.scanned), f"{station} is not an approved station for this work")
        return {"readPoint": {"id": LOCATION + station}, START: stamp(began)}

    def _receive_coils(self, c: dict, now: int) -> list[dict]:
        records = self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="receiving", epcList=c["epcList"])
        return self._checked_material(records)

    def _transform(self, c: dict, now: int) -> list[dict]:
        lists = {k: c[k] for k in ("inputEPCList", "inputQuantityList", "outputEPCList", "outputQuantityList") if c[k]}
        if "model" in c:
            need("outputQuantityList" not in lists and isinstance(c["outputEPCList"], list)
                 and all(isinstance(m, str) and m.startswith(UNIT) for m in c["outputEPCList"]), "only bodies have a model")
            need(not any(m.removeprefix(UNIT) in self.order_of for m in c["outputEPCList"]), "the unit already has an order without a model")
            lists["ilmd"] = {"sindri:model": c["model"]}
        parts = [m for m in c["outputEPCList"] if isinstance(m, str) and m.startswith(PART)] if isinstance(c["outputEPCList"], list) else []
        need(bool(parts) == ("partNumber" in c), "parts that are made have a part number, and nothing else has one")
        if parts:
            need(len(parts) == len(c["outputEPCList"]) and "outputQuantityList" not in lists and "model" not in c, "parts are made by themselves")
            need("station" in c, "parts are made in a station")
            lists["ilmd"] = {NUMBER: c["partNumber"]}
        records = self._checked_material(self._material(c, now, "TransformationEvent", **lists, **self._place(c, parts=bool(parts))))
        if parts:
            for m in [*c["inputEPCList"], *(q["epcClass"] for q in c["inputQuantityList"])]:
                need(self.genealogy.existed(m, stamp(millis(c["startedAt"]))), f"{m} did not exist yet when the work began")
        bodies = [m.removeprefix(UNIT) for m in c["outputEPCList"] if m.startswith(UNIT)]
        seen = any(v["arrival"]["readPoint"] not in self.approved.scanned for v in self.visits)
        need("station" in c or not (bodies and seen), "bodies are recorded with their station by now: one without would be missed")
        if "station" in c and bodies:  # the body was in the station while it was made
            need(len(bodies) == len(c["outputEPCList"]) + len(c["outputQuantityList"]) == 1, "a station makes one body at a time")
            arrival = self._arrival(bodies[0], c["station"], millis(c["startedAt"]), now)
            records += [arrival, self._departure(2, arrival["data"], millis(c["happenedAt"]), now)]
        return records

    def _well_formed(self, event: dict) -> None:
        error = next(iter(self._schemas["genealogy"].iter_errors(event)), None)
        need(error is None, f"genealogy {error and error.json_path}: {error and error.message}")

    def _checked_material(self, records: list[dict]) -> list[dict]:
        event = records[0]["data"]
        self._well_formed(event)
        why = self.genealogy.problem(event)
        need(why is None, why)
        for unit in event.get("outputEPCList", []):
            if unit.startswith(UNIT):
                need(self._unit_id.fullmatch(unit.rsplit(":", 1)[1]), f"{unit} is not a unit id of this line")
        return records

    # -- parts on cars --------------------------------------------------------------------------------
    # EPCIS 7.4.6: a part that stays with the car is an association, a body on a skid is an aggregation. CBV: installing
    # puts an object into a composite object that exists already, removing is its opposite.

    def _receive_parts(self, c: dict, now: int) -> list[dict]:
        need(isinstance(c["epcList"], list) and all(isinstance(p, str) and p.startswith(PART) for p in c["epcList"]), "epcList is a list of part ids")
        return self._checked_material(self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="receiving", epcList=c["epcList"],
                                                     **{NUMBER: c["partNumber"]}))

    def _install(self, c: dict, now: int) -> list[dict]:
        records, unit = self._association(c, now, "ADD", "installing")
        parent, assembly = c["parent"], self.genealogy.assembly
        wanted = {p["partNumber"]: p for p in self._parts_wanted(unit)}
        for part in c["parts"]:
            need(part not in assembly.on, f"{part} is on {assembly.on.get(part)}")
            need(assembly.home.get(part, parent) == parent, f"{part} belongs to {assembly.home.get(part)}")
        for number in sorted({assembly.numbers[p] for p in c["parts"]}):
            entry = wanted.get(number)
            need(entry and entry.get("into") == assembly.numbers.get(parent), f"the definition puts no {number} on {parent}")
            need(c["station"] in entry["stations"], f"{number} is not put on at {c['station']}")
            there = {*assembly.belonging(parent, number), *(p for p in c["parts"] if assembly.numbers[p] == number)}
            need(len(there) <= entry["quantity"], f"{parent} takes {entry['quantity']} of {number}, and those that were taken off go back")
        return records

    def _remove(self, c: dict, now: int) -> list[dict]:
        records, unit = self._association(c, now, "DELETE", "removing")
        self._need_not_ended(unit)
        for part in c["parts"]:
            need(self.genealogy.assembly.on.get(part) == c["parent"], f"{part} is not on {c['parent']}")
        return records

    def _association(self, c: dict, now: int, action: str, step: str) -> tuple[list[dict], str]:
        """The event and the car it is about. The work lies in a visit of the car, or the part is off the car and in another station."""
        need(c["station"] in self.approved.stations, f"{c['station']} is not an approved station")
        began, ended = millis(c["startedAt"]), millis(c["happenedAt"])
        need(began < ended, "the work ended before it began")
        records = self._material(c, now, "AssociationEvent", action=action, bizStep=step, parentID=c["parent"], childEPCs=c["parts"],
                                 readPoint={"id": LOCATION + c["station"]}, **{START: stamp(began)})
        self._well_formed(records[0]["data"])
        assembly, parent = self.genealogy.assembly, c["parent"]
        for part in c["parts"]:
            need(self.genealogy.existed(part, stamp(began)), f"{part} was not received yet")
            need(assembly.free_since(part, moved=True) <= stamp(began), f"something later is recorded for {part}")
        need(self.genealogy.existed(parent, stamp(ended)), f"{parent} did not exist yet")
        need(assembly.free_since(parent, moved=False) <= stamp(began), f"something later is recorded for {parent}")
        at, unit = assembly.root(parent), assembly.owner(parent)
        need(unit.startswith(UNIT), f"{parent} belongs to no car yet")
        if at == unit:
            self._need_there(unit, c["station"], began, ended)
        else:
            need(c["station"] not in self.approved.scanned, f"{at} is off its car, and {c['station']} works on cars")
        return records, unit

    def _need_there(self, unit: str, station: str, began: int, ended: int) -> None:
        """The work lies within one visit of the car."""
        need(any(v["arrival"]["unitId"] == unit.removeprefix(UNIT) and v["arrival"]["readPoint"] == station and v["arrival"]["eventTime"] <= began
                 and (v["departure"] is None or ended <= v["departure"]["eventTime"]) for v in self.visits), f"{unit} was not in {station} then")

    def _need_not_ended(self, unit: str) -> dict | None:
        order = self.orders.get(self.order_of.get(unit.removeprefix(UNIT), ""))
        need(order is None or order["state"] != "Ended", f"the order of {unit} has ended")
        return order

    def _parts_wanted(self, unit: str) -> list[dict]:
        """The parts of the car: those of its order or, before it has one, of its model."""
        order = self._need_not_ended(unit)
        wanted = (order or self.products.get(self.genealogy.models.get(unit, ""), {})).get("parts")
        need(wanted, f"no parts are defined for {unit}")
        return wanted

    # -- inspection, repair and shipping --------------------------------------------------------------
    # CBV: inspecting with the disposition conformant or non_conformant, repairing, shipping. The results are EPCIS sensor reports.

    def _on_car(self, c: dict, now: int, step: str, **fields: object) -> list[dict]:
        """An event on a car that is still being built, in the order of time: which inspection was last is never a guess."""
        unit, began, ended = UNIT + c["unitId"], millis(c["startedAt"]), millis(c["happenedAt"])
        need(began < ended, "the work ended before it began")
        self._need_there(unit, c["station"], began, ended)
        need(self.genealogy.quality.last(unit) <= stamp(began), f"something later is recorded for {unit}")
        return self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep=step, epcList=[unit], readPoint={"id": LOCATION + c["station"]},
                              **{START: stamp(began)}, **fields)

    def _running(self, unit: str) -> dict:
        need(unit in self.order_of, f"unit {unit} has no order")
        return self._known_order(self.order_of[unit], "Running")

    def _inspect(self, c: dict, now: int) -> list[dict]:
        """The limits are those of the order, so whoever reports a value does not decide whether it is good."""
        wanted = {w["characteristic"]: w for w in self._running(c["unitId"]).get("inspections", [])}
        need(isinstance(c["results"], list) and c["results"] and all(isinstance(r, dict) for r in c["results"]), "results is a list with at least one entry")
        reports = []
        for r in c["results"]:
            w = wanted.get(r.get("characteristic")) if isinstance(r.get("characteristic"), str) else None
            need(w and c["station"] in w["stations"], f"the definition inspects no {r.get('characteristic')} at {c['station']}")
            measured = "uom" in w
            need(r.keys() == {"characteristic", "value" if measured else "passed"} and (_number(r["value"]) if measured else isinstance(r["passed"], bool)),
                 f"{w['characteristic']} takes a " + ("value" if measured else "passed that is true or false"))
            report = {"type": CHARACTERISTIC + w["characteristic"]}
            if measured:
                limits = {k: w[k] for k in ("min", "max") if k in w}
                good = limits.get("min", r["value"]) <= r["value"] <= limits.get("max", r["value"])
                report |= {"value": r["value"], "uom": w["uom"], "sindri:limits": limits}
            else:
                good = r["passed"]
                report["booleanValue"] = good
            reports.append({**report, CONFORMS: good})
        need(len({r["type"] for r in reports}) == len(reports), "a characteristic has two results")
        good = all(r[CONFORMS] for r in reports)
        return self._on_car(c, now, "inspecting", disposition="conformant" if good else "non_conformant", sensorElementList=[{"sensorReport": reports}])

    # -- checks of tools ------------------------------------------------------------------------------
    # EPCIS and CBV as for a car: inspecting, conformant or non_conformant. What is inspected is the tool, by its asset number.

    def _check_tool(self, c: dict, now: int) -> list[dict]:
        """A check of a tool, good or not, with what the tool had counted. A count that could not be read is null: the check counts anyway."""
        station, began = self._station_of(c["equipment"]), millis(c["startedAt"])
        need(began < millis(c["happenedAt"]), "the check ended before it began")
        for name in ("asset", "gauge", "procedure"):
            need(isinstance(c[name], str) and _NAME.fullmatch(c[name]), f"{name} is letters, digits, dots and hyphens")
        need(isinstance(c["results"], list) and c["results"], "results is a list with at least one entry")
        reports = [self._tool_result(r) for r in c["results"]]
        need(len({r["type"] for r in reports}) == len(reports), "a characteristic has two results")
        counted, more = c["counter"], {}
        if counted is not None:
            need(isinstance(counted, dict) and counted.keys() - {"resultId"} == {"operationCycles", "readAt", "quality", "source"},
                 "counter takes exactly operationCycles, readAt, quality, source and, if there is one, resultId, or is null")
            need(type(counted["operationCycles"]) is int and counted["operationCycles"] >= 0, "operationCycles is a whole number")
            # A tool whose clock is ahead must not cost the check. Without a reading it is refused as it always was.
            need(millis(counted["readAt"]) <= now or "reading" in c, "the count was read after it was received")
            more[COUNTER] = counted
        if "reading" in c:
            more[READING] = self._reading(c["reading"], counted)
        return self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="inspecting", epcList=[ASSET + c["asset"]],
                              disposition="conformant" if all(r[CONFORMS] for r in reports) else "non_conformant", readPoint={"id": LOCATION + station},
                              sensorElementList=[{"sensorReport": reports}], **{START: stamp(began), CHECK: {k: c[k] for k in ("equipment", "gauge", "procedure")}}, **more)

    @staticmethod
    def _reading(r: object, counted: dict | None) -> dict:
        """Which component counted, and when the server was asked. What is null and not in unread is what the component does not give."""
        need(isinstance(r, dict) and r.keys() - {"serverStartedAt"} == {"observedAt", "source", "identity", "unread"},
             "reading takes exactly observedAt, source, identity, unread and, if it was read, serverStartedAt")
        for at in ([] if r["observedAt"] is None else [r["observedAt"]]) + ([r["serverStartedAt"]] if "serverStartedAt" in r else []):
            millis(at)
        need(isinstance(r["source"], str) and r["source"], "source of the reading is a text")
        need(counted is None or counted["source"] == r["source"], "the count and the reading have two sources")
        given, unread = r["identity"], r["unread"]
        need(isinstance(given, dict) and given.keys() == set(COMPONENT), f"identity takes exactly {', '.join(COMPONENT)}")
        for name, value in given.items():
            text = value
            if name not in (URI, SERIAL) and value is not None:
                need(isinstance(value, dict) and value.keys() == {"text", "locale"}, f"{name} takes exactly text and locale, or is null")
                text = value["text"]
                need(value["locale"] is None or isinstance(value["locale"], str), f"locale of {name} is a text or null")
            need(text is None and value is None or isinstance(text, str) and text, f"{name} is a text or null")
        need(isinstance(unread, dict) and unread.keys() <= set(COMPONENT) and all(why in (BAD, UNPRINTABLE) for why in unread.values()),
             f"unread says {BAD} or {UNPRINTABLE} for what is in identity")
        need(all(given[name] is None for name in unread), "a value that was not kept is null")
        return r

    @staticmethod
    def _tool_result(r: object) -> dict:
        """A value within its limits is good. Those are of the procedure, which this system does not hold, so they are recorded with the value."""
        need(isinstance(r, dict) and isinstance(r.get("characteristic"), str) and _NAME.fullmatch(r["characteristic"]), "characteristic is letters, digits, dots and hyphens")
        report = {"type": CHARACTERISTIC + r["characteristic"]}
        if "passed" in r:
            need(r.keys() == {"characteristic", "passed"} and isinstance(r["passed"], bool), "a result takes characteristic and passed, or value, uom and min, max or both")
            return {**report, "booleanValue": r["passed"], CONFORMS: r["passed"]}
        limits = {k: r[k] for k in ("min", "max") if k in r}
        need(limits and r.keys() - limits.keys() == {"characteristic", "value", "uom"}, "a result takes characteristic and passed, or value, uom and min, max or both")
        need(all(map(_number, (r["value"], *limits.values()))) and list(limits.values()) == sorted(limits.values()), "value and limits are numbers")
        need(isinstance(r["uom"], str) and _UNECE.fullmatch(r["uom"]), "uom is a UN/CEFACT code")
        good = limits.get("min", r["value"]) <= r["value"] <= limits.get("max", r["value"])
        return {**report, "value": r["value"], "uom": r["uom"], "sindri:limits": limits, CONFORMS: good}

    def _withdraw_check(self, c: dict, now: int) -> list[dict]:
        """EPCIS: the check is declared an error. So is a good one whose gauge turns out to be off."""
        event = self.genealogy.checks.events.get(c["eventId"])
        need(event, f"{c['eventId']} is not a valid check")
        need(all(isinstance(c[k], str) and c[k] for k in ("withdrawnBy", "why")), "withdrawnBy and why are texts")
        return [{"type": "genealogy", "data": {**self._wrong(event, now), WITHDRAWN: {"by": c["withdrawnBy"], "why": c["why"]}}}]

    def _link_check(self, c: dict, now: int) -> list[dict]:
        """Which failed check an incident is about. The good one before it is not given but found, so nobody picks a better one."""
        checks, known = self.genealogy.checks, self.incidents.get(c["incidentId"])
        need(all(isinstance(c[k], str) and c[k] for k in ("source", "failedCheck", "linkedBy", "why")), "source, failedCheck, linkedBy and why are texts")
        need(known and known[-1]["source"] == c["source"], f"no incident {c['incidentId']} of {c['source']}")
        i = known[-1]
        need(i["status"] != "withdrawn", f"incident {c['incidentId']} is withdrawn")
        need(i["kind"] == "tool-check-failed", f"incident {c['incidentId']} is not about a tool check")
        need(type(c["revision"]) is int and c["revision"] == i["revision"], f"incident {c['incidentId']} is at revision {i['revision']}")
        failed = checks.events.get(c["failedCheck"])
        need(failed, f"{c['failedCheck']} is not a valid check")
        need(failed["disposition"] == "non_conformant", f"{c['failedCheck']} did not fail")
        need(failed[CHECK]["equipment"] == i["equipmentRef"], f"{c['failedCheck']} is about {failed[CHECK]['equipment']}")
        last, passed = checks.links.get((c["source"], c["incidentId"])), checks.passed_before(failed)
        need(last is None or last["failedCheck"] != c["failedCheck"] or checks.stale(last, i), "that check is linked already")
        return [{"type": "incident-check", "data": {k: c[k] for k in ("source", "incidentId", "revision", "failedCheck")}
                 | {"passedCheck": passed and passed["eventID"], "linkedBy": c["linkedBy"], "why": c["why"], "at": now}}]

    def _report_break(self, c: dict, now: int) -> list[dict]:
        """The part that counts was replaced or its count was set back. Who does not know when gives the time it may have been in."""
        self._station_of(c["equipment"])
        need(isinstance(c["asset"], str) and _NAME.fullmatch(c["asset"]), "asset is letters, digits, dots and hyphens")
        need(all(isinstance(c[k], str) and c[k] for k in ("why", "reportedBy", "evidenceRef")), "why, reportedBy and evidenceRef are texts")
        need(millis(c["happenedFrom"]) <= millis(c["happenedTo"]) <= now, "it began before it ended, and ended before it was received")
        number = self.genealogy.checks.reported + 1
        return [{"type": "counter-break", "data": {
            "breakId": f"urn:sindri:counter-break:{self.approved.stream}:{number:08d}", "status": "reported", "equipment": c["equipment"],
            "asset": ASSET + c["asset"], **{k: c[k] for k in ("happenedFrom", "happenedTo", "why", "reportedBy", "evidenceRef")}, "at": now}}]

    def _withdraw_break(self, c: dict, now: int) -> list[dict]:
        need(all(isinstance(c[k], str) and c[k] for k in ("breakId", "withdrawnBy", "why")), "breakId, withdrawnBy and why are texts")
        need(c["breakId"] in self.genealogy.checks.breaks, f"{c['breakId']} is not a valid break")
        return [{"type": "counter-break", "data": {"breakId": c["breakId"], "status": "withdrawn", "withdrawnBy": c["withdrawnBy"], "why": c["why"], "at": now}}]

    def between_checks(self, incident_id: str) -> dict:
        need(incident_id in self.incidents, f"no incident {incident_id}")
        i = self.incidents[incident_id][-1]
        return {"revision": i["revision"], **self.genealogy.checks.between(i, stamp)}

    def _rework(self, c: dict, now: int) -> list[dict]:
        self._running(c["unitId"])
        names, failed = c["characteristics"], self.genealogy.quality.failed(UNIT + c["unitId"])
        need(isinstance(names, list) and names and all(isinstance(n, str) for n in names) and len(set(names)) == len(names),
             "characteristics is a list of different texts")
        for name in names:
            need(name in failed, f"{name} did not fail, or was repaired already")
        return self._on_car(c, now, "repairing", **{REPAIRED: names})

    def _ship(self, c: dict, now: int) -> list[dict]:
        """A car leaves once: complete, inspected, its order ended, and cleared of every incident that holds it."""
        unit, at = c["unitId"], millis(c["happenedAt"])
        need(unit in self.order_of, f"unit {unit} has no order")
        need(UNIT + unit not in self.genealogy.quality.shipped, f"unit {unit} has left already")
        order = self.orders[self.order_of[unit]]
        self._need_good(order)
        need(order["state"] == "Ended", f"order {order['orderId']} is {order['state']}")
        need(all(v["departure"]["eventTime"] <= at for v in self.visits if v["arrival"]["unitId"] == unit), f"unit {unit} was still in a station")
        for name in self.incidents:
            held = self.hold(name)
            need(unit not in held["units"] or unit in held.get("cleared", []), f"unit {unit} is held for incident {name}")
        return self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="shipping", disposition="in_transit", epcList=[UNIT + unit])

    # -- skids and paint -----------------------------------------------------------------------------
    # EPCIS: loading and unloading are aggregations, a coat and a reading are observations of a body that
    # already exists. CBV has no business step for painting, so a coat is "other" with our own extension.

    def _receive_paint(self, c: dict, now: int) -> list[dict]:
        records = self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="receiving", quantityList=[{"epcClass": c["batch"]}],
                                 **{"sindri:colour": c["colour"]})
        return self._checked_material(records)

    def _aggregation(self, c: dict, now: int, action: str, carrier: str, unit: str) -> list[dict]:
        records = self._material(c, now, "AggregationEvent", action=action, bizStep="loading" if action == "ADD" else "unloading",
                                 parentID=carrier, childEPCs=[unit])
        self._well_formed(records[0]["data"])
        return records

    def _load_carrier(self, c: dict, now: int) -> list[dict]:
        records = self._aggregation(c, now, "ADD", c["carrier"], c["unit"])
        at, carriers = records[0]["data"]["eventTime"], self.genealogy.carriers
        need(self.genealogy.existed(c["unit"], at), f"{c['unit']} did not exist yet")
        for name in (c["carrier"], c["unit"]):
            need(at > carriers.last_seen(name), f"something later is recorded for {name}")
        need(not carriers.load_at(at, carrier=c["carrier"]), f"{c['carrier']} carries another body")
        need(not carriers.load_at(at, unit=c["unit"]), f"{c['unit']} is on another skid")
        return records

    def _unload_carrier(self, c: dict, now: int) -> list[dict]:
        load = self._carried(c)
        need(load.off is None and stamp(millis(c["happenedAt"])) > max(map(self.genealogy.carriers.last_seen, (load.carrier, load.unit))),
             f"something later is recorded for {load.carrier}")
        return self._aggregation(c, now, "DELETE", load.carrier, load.unit)

    def _carried(self, c: dict):
        load = self.genealogy.carriers.load_at(stamp(millis(c["happenedAt"])), carrier=c["carrier"])
        need(load, f"{c['carrier']} carried nothing at that time")
        return load

    def _coat(self, c: dict, now: int) -> list[dict]:
        """A coat is reported for a skid, never for a body: the record says which body that was."""
        batches, at = c["batches"], stamp(millis(c["happenedAt"]))
        need(isinstance(batches, list) and batches and all(isinstance(b, str) for b in batches), "batches is a list of texts")
        for batch in batches:
            need(batch in self.genealogy.colours and self.genealogy.existed(batch, at), f"paint {batch} was not received yet")
        colours = {self.genealogy.colours[b] for b in batches}
        need(len(colours) == 1, "the batches differ in colour")
        load = self._carried(c)
        earlier = self.genealogy.carriers.coats_of(load.unit)
        need(not earlier or earlier[-1]["eventTime"] < at, f"a later coat is recorded for {load.unit}")
        self._layer(c, load.unit, earlier)
        same = [e for e in earlier if e[PAINT].get("layer") == c.get("layer")]
        need(bool(same) == ("repaintReason" in c), "a repaint has a reason, a first coat has none")
        more = {k: c[k] for k in ("repaintReason", "layer") if k in c}
        records = self._material(c, now, "ObjectEvent", action="OBSERVE", bizStep="other", epcList=[load.unit], **{
            PAINT: {"carrier": load.carrier, "batches": batches, "colour": colours.pop(), "coat": len(same) + 1, **more}}, **self._place(c, load.unit if "layer" in c else None))
        self._well_formed(records[0]["data"])
        return records

    def _layer(self, c: dict, unit: str, earlier: list[dict]) -> None:
        """A model that lists its layers gets no other, each where it is applied and none before the ones below it."""
        order = self._need_not_ended(unit)
        wanted = (order or self.products.get(self.genealogy.models.get(unit, ""), {})).get("coats", [])
        if not wanted:
            return
        entry = next((w for w in wanted if w["layer"] == c.get("layer")), None)
        need(entry, f"the definition has no layer {c.get('layer')}")
        need(c.get("station") in entry["stations"], f"{entry['layer']} is not applied at {c.get('station')}")
        there = {e[PAINT].get("layer") for e in earlier}
        below = next((w["layer"] for w in wanted[:wanted.index(entry)] if w["layer"] not in there), None)
        need(below is None, f"{entry['layer']} goes over {below}, which {unit} does not have")

    def _paint_problem(self, unit: str, wanted: list[dict]) -> str | None:
        """Why the paint is not finished, or None. A layer is applied again after the one below it, and baked after its own last coat."""
        coats, below = self.genealogy.carriers.last_coats(unit), None
        for w in wanted:
            coat = coats.get(w["layer"])
            if coat is None:
                return f"{w['layer']} was not applied"
            if below and coat["eventTime"] < below["eventTime"]:
                return f"{w['layer']} was not applied after the last coat of {below[PAINT]['layer']}"
            if "cure" in w and not any(
                    v["arrival"]["unitId"] == unit.removeprefix(UNIT) and v["arrival"]["readPoint"] in w["cure"]["stations"] and v["departure"]
                    and v["departure"]["eventTime"] - max(v["arrival"]["eventTime"], millis(coat["eventTime"])) >= w["cure"]["seconds"] * 1000 for v in self.visits):
                return f"{w['layer']} was not baked for {w['cure']['seconds']} s after its last coat"
            below = coat
        return None

    def _read_identity(self, c: dict, now: int) -> list[dict]:
        """Somebody else's reading of a skid and the body on it. It never changes what we recorded, only how sure we are of it."""
        at = stamp(millis(c["happenedAt"]))
        load = self.genealogy.carriers.load_at(at, carrier=c["carrier"])
        recorded = {"recordedUnit": load.unit} if load else {}
        differs = {} if load and load.unit == c["unit"] else {"disposition": "mismatch_instance"}
        records = self._material(c, now, "ObjectEvent", action="OBSERVE", epcList=[c["carrier"], c["unit"]], **differs, **{
            IDENTITY: {"carrier": c["carrier"], "unit": c["unit"], "readingRef": c["readingRef"], **recorded}})
        self._well_formed(records[0]["data"])
        need(self.genealogy.existed(c["unit"], at), f"{c['unit']} did not exist yet")
        return records

    @staticmethod
    def _wrong(event: dict, now: int, *right: dict) -> dict:
        ids = {"correctiveEventIDs": [e["eventID"] for e in right]} if right else {}
        return {**event, "recordTime": stamp(now), "errorDeclaration": {"declarationTime": stamp(now), "reason": "incorrect_data", **ids}}

    def _withdraw_reading(self, c: dict, now: int) -> list[dict]:
        event = self.genealogy.carriers.readings.get(c["eventId"])
        need(event, f"{c['eventId']} is not a valid reading")
        return [{"type": "genealogy", "data": self._wrong(event, now)}]

    def _correct_carriers(self, c: dict, now: int) -> list[dict]:
        """From the given time these skids carried these bodies. Wrong events are declared errors, and the coats follow the bodies."""
        carried, at = c["carried"], stamp(millis(c["happenedAt"]))
        need(isinstance(carried, list) and carried and all(isinstance(e, dict) and e.keys() == {"carrier", "unit"} for e in carried),
             "carried is a list of carrier and unit")
        need(all(isinstance(v, str) for e in carried for v in e.values()), "carrier and unit are texts")
        need(len({e["carrier"] for e in carried}) == len(carried), "a skid is named twice")
        trial: Carriers = copy.deepcopy(self.genealogy.carriers)
        new: list[dict] = []
        wrong: list[tuple[dict, dict]] = []

        def add(when: str, **fields: object) -> dict:
            event = self._material({"happenedAt": when}, now, **fields)[0]["data"]
            event["eventID"] = event["eventID"].rpartition(":")[0] + f":{len(self.genealogy.events) + len(new) + 1:08d}"
            self._well_formed(event)
            new.append(event)
            return event

        def move(when: str, action: str, carrier: str, unit: str) -> dict:
            return add(when, kind="AggregationEvent", action=action, bizStep="loading" if action == "ADD" else "unloading",
                       parentID=carrier, childEPCs=[unit])

        moved: set[str] = set()
        for carrier, unit in ((e["carrier"], e["unit"]) for e in carried):
            load = trial.load_at(at, carrier=carrier)
            need(load, f"{carrier} carried nothing at that time")
            need(load.unit != unit, f"{carrier} is already recorded with {unit}")
            need(self.genealogy.existed(unit, at), f"{unit} did not exist yet")
            if load.start == at:
                wrong.append((load.event, move(at, "ADD", carrier, unit)))
            else:
                move(at, "DELETE", carrier, load.unit)
                move(at, "ADD", carrier, unit)
            if load.off:
                wrong.append((load.off, move(load.off["eventTime"], "DELETE", carrier, unit)))
            moved |= {load.unit, unit}
        for event, right in sorted(wrong, key=lambda w: w[0]["action"], reverse=True):  # an unload before its load
            trial.apply(self._wrong(event, now, right))
        for event in new:
            trial.apply(event)
        for unit in moved:
            stays = sorted((x for x in trial.loads if x.unit == unit), key=lambda x: x.start)
            need(all(a.off and a.off["eventTime"] <= b.start for a, b in zip(stays, stays[1:], strict=False)), f"{unit} would be on two skids")
        for e in carried:
            need(not trial.contradicted(trial.load_at(at, carrier=e["carrier"])), f"a reading contradicts {e['unit']} on {e['carrier']}")
        count: dict[tuple[str, str | None], int] = {}
        for coat in sorted(trial.coats.values(), key=lambda e: e["eventTime"]):
            unit = trial.load_at(coat["eventTime"], carrier=coat[PAINT]["carrier"]).unit
            if unit not in moved:
                continue
            layer = unit, coat[PAINT].get("layer")
            count[layer] = count.get(layer, 0) + 1
            if coat["epcList"] != [unit] or coat[PAINT]["coat"] != count[layer]:
                wrong.append((coat, add(coat["eventTime"], kind="ObjectEvent", action="OBSERVE", bizStep="other", epcList=[unit],
                                        **{PAINT: {**coat[PAINT], "coat": count[layer]}}, **{k: coat[k] for k in ("readPoint", START) if k in coat})))
        declared = [self._wrong(event, now, right) for event, right in sorted(wrong, key=lambda w: w[0]["action"], reverse=True)]
        return [{"type": "genealogy", "data": event} for event in [*declared, *new]]
