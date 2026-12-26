"""Two coils, three panel lots, ten bodies: the answer table is written by hand from examples/materials.jsonl."""

import json

import pytest

from sindri.plant import Refused
from tests.line import MATERIALS, sindri
from tests.test_rules import Line, at, refused

# Lot L1 is pressed from coil C1 and lot L3 from C2, and their panels are read one by one. Lot L2 mixes both
# coils in one rack and only its count is known.
C1_CONFIRMED, C1_CANDIDATE = {1, 2, 3, 9, 10}, {7, 8}
C2_CONFIRMED, C2_CANDIDATE = {4, 5, 6, 9}, {7, 8, 10}


def unit(n):
    return f"urn:sindri:unit:UNIT{n:013d}"


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    data = tmp_path_factory.mktemp("materials")
    assert sindri(data, "apply", MATERIALS) == 0
    return data


def trace(data, material, capsys):
    capsys.readouterr()
    assert sindri(data, "trace", material) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("coil, confirmed, candidate", [("C1", C1_CONFIRMED, C1_CANDIDATE), ("C2", C2_CONFIRMED, C2_CANDIDATE)])
def test_from_a_coil_to_the_bodies(data, capsys, coil, confirmed, candidate):
    found = trace(data, f"urn:sindri:coil:{coil}", capsys)["madeInto"]
    for name, expected in (("confirmed", confirmed), ("candidate", candidate)):
        assert {m for m in found[name] if ":unit:" in m} == {unit(n) for n in expected}


@pytest.mark.parametrize("n", range(1, 11))
def test_from_a_body_back_to_the_coils(data, capsys, n):
    found = trace(data, unit(n), capsys)["madeOf"]
    coils = {name: {m[-2:] for m in found[name] if ":coil:" in m} for name in found}
    assert coils == {"confirmed": {c for c, units in (("C1", C1_CONFIRMED), ("C2", C2_CONFIRMED)) if n in units},
                     "candidate": {c for c, units in (("C1", C1_CANDIDATE), ("C2", C2_CANDIDATE)) if n in units}}


def test_an_unknown_material_has_no_answer(data, capsys):
    assert sindri(data, "trace", "urn:sindri:coil:C9") == 1


COILS = ["urn:sindri:coil:C1", "urn:sindri:coil:C2"]
PANELS = ["urn:sindri:panel:P1", "urn:sindri:panel:P2"]
LOT = "urn:sindri:lot:L"


def made(inputs=(), lots=(), outputs=(), out_lots=(), when=500):
    return {"happenedAt": at(when), "inputEPCList": list(inputs), "inputQuantityList": [{"epcClass": c, "quantity": q} for c, q in lots],
            "outputEPCList": list(outputs), "outputQuantityList": [{"epcClass": c, "quantity": q} for c, q in out_lots]}


@pytest.fixture
def press():
    line = Line()
    line.do("receive-coils", happenedAt=at(100), epcList=COILS)
    line.do("transform", **made(COILS[:1], outputs=PANELS, when=200))
    line.do("transform", **made(COILS, out_lots=[(LOT, 2)], when=200))
    line.do("transform", **made(PANELS[:1], outputs=[unit(1)], when=300))
    return line


@pytest.mark.parametrize("event, why", [
    (made(["urn:sindri:coil:C9"], outputs=[unit(2)]), "is not recorded"),
    (made(PANELS[:1], outputs=[unit(2)]), "is already used"),
    (made(PANELS[1:], outputs=[unit(1)]), "is already recorded"),
    (made([unit(1)], outputs=PANELS[1:]), "is already recorded"),
    (made(PANELS[1:], outputs=PANELS[1:]), "is already recorded"),
    (made(PANELS[1:], outputs=[unit(2)], when=150), "did not exist yet"),
    (made(PANELS[1:], outputs=[unit(2)], when=3000), "happened after it was received"),
    (made(lots=[(LOT, 3)], outputs=[unit(2)]), "has 2 pieces left"),
    (made(lots=[(LOT, 1), (LOT, 1)], outputs=[unit(2)]), "named twice"),
    (made(lots=[(LOT, 0)], outputs=[unit(2)]), "genealogy"),
    (made(PANELS[1:]), "genealogy"),
    (made(outputs=[unit(2)]), "genealogy"),
    (made(PANELS[1:], outputs=["urn:sindri:unit:car-2"]), "not a unit id"),
    (made(["urn:other:thing"], outputs=[unit(2)]), "genealogy"),
])
def test_refused_material(press, event, why):
    refused(press, press.command("transform", **event), why)


def test_two_inputs_and_two_outputs_leave_a_choice(press):
    press.do("transform", **made(COILS, outputs=["urn:sindri:panel:Q1", "urn:sindri:panel:Q2"]))
    assert press.plant.genealogy.made_of("urn:sindri:panel:Q1") == dict.fromkeys(COILS, False)


def test_a_coil_is_received_once(press):
    with pytest.raises(Refused, match="already recorded"):
        press.do("receive-coils", happenedAt=at(100), epcList=COILS[:1])
