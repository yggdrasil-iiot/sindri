"""Nothing is recorded unless the hierarchy and the bindings are the approved ones."""

import base64
import json
import shutil

import pytest

from sindri import approved
from tests.line import LINE2, RELEASE, arguments, main


@pytest.fixture
def release(tmp_path):
    return shutil.copytree(RELEASE, tmp_path / "release")


def load(release):
    return approved.load(release, release / "approval.dsse.json", release / "trusted-keys.jsonl")


def test_the_published_release_is_approved(release):
    line = load(release)
    assert line.stream == "line2" and len(line.stations) == 3 and len(line.equipment) == 13


def test_the_painted_body_store_is_equipment_and_not_a_station(release):
    line = load(release)
    store = {e for e in line.equipment if ":pbs" in e}
    assert len(store) == 6 and not store & set(line.stations)


@pytest.mark.parametrize("name", [approved.HIERARCHY, approved.OCCUPANCY_BINDING, approved.INCIDENT_BINDING])
def test_a_changed_byte_is_noticed(release, tmp_path, name, capsys):
    path = release / name
    path.write_bytes(path.read_bytes() + b" ")
    argv = arguments(tmp_path / "data", "apply", *LINE2)
    argv[argv.index("--release") + 1] = str(release)
    assert main(argv) == 2
    assert "is not the approved file" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


def _keys(release, change):
    path = release / "trusted-keys.jsonl"
    path.write_text("".join(json.dumps(k) + "\n" for k in change([json.loads(x) for x in path.read_text().splitlines()])))


def test_both_signatures_are_needed(release):
    _keys(release, lambda keys: [k for k in keys if k["principal"] == "proposer"])
    with pytest.raises(approved.ApprovalError, match="no signature of approver"):
        load(release)


def test_one_key_cannot_sign_for_both(release):
    _keys(release, lambda keys: [{**keys[1], "principal": k["principal"]} for k in keys])
    with pytest.raises(approved.ApprovalError, match="one key signed"):
        load(release)


def test_a_changed_statement_is_noticed(release):
    path = release / "approval.dsse.json"
    envelope = json.loads(path.read_text())
    envelope["payload"] = base64.b64encode(base64.b64decode(envelope["payload"]).replace(b'"line2"', b'"line3"')).decode()
    path.write_text(json.dumps(envelope))
    with pytest.raises(approved.ApprovalError, match="no signature"):
        load(release)
