import subprocess
from pathlib import Path

import pytest
from insteon_fakes import FakeHa, FakeIox, PASSWORD, Rec, SSH_PASSWORD, SSH_USER, SshEndpoint, TOKEN, USER
from insteon_fakes import eisy_ssh, fake_ha, fake_iox, fake_ssh, ha_url, iox_url  # noqa: F401 (fixtures)

from insteon.add import AddResult, add, render
from insteon.ha import HaClient
from insteon.iox import IoxClient, IoxError, IoxFiles
from insteon.rails import IoxBackup, Rails
from insteon.resolve import ResolveError

NEW = (
    '<node flag="128" nodeDefId="DimmerLampSwitch_ADV"><address>7A 7B 7C 1</address><name>7A.7B.7C.1</name>'
    "<type>1.32.65.0</type><enabled>true</enabled><pnode>7A 7B 7C 1</pnode></node>"
)


@pytest.fixture
def addable(fake_iox: FakeIox, fake_ha: FakeHa) -> FakeIox:
    fake_iox.addable["7A 7B 7C"] = NEW
    fake_ha.entities.append(
        {"entity_id": "light.example_new_dimmer", "unique_id": "00:00:00:00:00:00_7A 7B 7C 1", "platform": "isy994", "device_id": None}
    )
    return fake_iox


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "example.yaml").write_text("entity: switch.example_old_relay\n")
    subprocess.run(["git", "-C", str(repo), "add", "example.yaml"], check=True)
    return repo


async def run(
    iox_url: str, ha_url: str, ssh: SshEndpoint, tmp_path: Path, address: str = "7a.7b.7c", *, apply: bool, answers=None,
    name: str = "Example New Dimmer", **options
) -> AddResult:
    files = IoxFiles("127.0.0.1", SSH_USER, SSH_PASSWORD, port=ssh.port, known_hosts=ssh.known_hosts)
    rails = Rails(apply=apply, lock_path=tmp_path / "insteon.lock", backup_root=tmp_path / "insteon-backups")
    replies = list(answers or [])
    async with IoxClient(iox_url, USER, PASSWORD) as iox, HaClient(ha_url, TOKEN) as ha:
        return await add(
            iox, ha, rails, IoxBackup(files, tmp_path / "eisy" / "backups"), address, name, repo=tmp_path / "repo",
            prompt=lambda message: replies.pop(0) if replies else "", **options,
        )


async def test_a_dry_run_says_it_would_erase_the_links_and_writes_nothing(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    result = await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=False)

    assert addable.writes() == [] and fake_ha.writes() == []
    assert "Would add 7A.7B.7C Example New Dimmer, erasing its Links." in render(result)


async def test_adding_erases_its_links_by_default_then_reloads_ha_and_prints_its_entities(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    result = await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True)

    assert addable.writes() == [
        ("AddNode", {"id": "7A 7B 7C", "name": "Example New Dimmer", "type": "", "flag": "1"}),
        ("RenameNode", {"id": "7A 7B 7C 1", "name": "Example New Dimmer"}),
    ]
    assert fake_ha.writes()[0]["service"] == "reload_config_entry"
    assert "Its HA entities: light.example_new_dimmer" in render(result)


async def test_building_from_its_links_is_only_on_request(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True, from_links=True)

    assert addable.writes()[0][1]["flag"] == "3"


async def test_an_address_the_controller_already_has_is_refused(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    with pytest.raises(ResolveError, match="already has AA.BB.CC: Example Dimmer"):
        await run(iox_url, ha_url, eisy_ssh, tmp_path, "AA.BB.CC", apply=True)

    assert addable.writes() == []


async def test_a_device_iox_could_not_add_fails_before_ha_is_touched(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, fake_iox: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    with pytest.raises(IoxError, match="IoX did not add 7A.7B.7C"):
        await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True)

    assert fake_ha.writes() == []


async def test_a_battery_device_is_added_only_once_the_administrator_holds_set(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    result = await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True, battery=True, answers=["s"])

    assert addable.writes() == []
    assert "was not added" in render(result)


async def test_a_powered_device_whose_links_match_after_a_trailing_wh_has_no_pending_writes(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    addable.expected["7A 7B 7C 1"] = addable.actual["7A 7B 7C 1"] = [Rec(0xA2, 0, 0x2A2B2C)]
    addable.trailing_wh.add("7A 7B 7C 1")

    result = await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True)

    assert addable.device_reads() == ["7A 7B 7C 1"]
    assert "Pending Writes remain" not in render(result)


async def test_a_powered_device_whose_links_still_differ_reports_pending_writes_without_asking_for_set(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    addable.expected["7A 7B 7C 1"], addable.actual["7A 7B 7C 1"] = [Rec(0xA2, 0, 0x2A2B2C)], []
    addable.trailing_wh.add("7A 7B 7C 1")

    text = render(await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True))

    assert "Pending Writes remain: its Links still differ from the Controller's" in text
    assert "Set" not in text


async def test_iox_ignores_addnodes_name_so_the_device_is_renamed_before_ha_reloads(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    result = await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True)

    assert [element for element, _ in addable.writes()] == ["AddNode", "RenameNode"]
    assert addable.rename_seen_before_reload(fake_ha)
    assert result.device is not None and result.device.name == "Example New Dimmer"
    assert "Added 7A.7B.7C Example New Dimmer" in render(result)


async def test_a_device_iox_named_as_asked_is_not_renamed(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path
) -> None:
    addable.addable["7A 7B 7C"] = NEW.replace("7A.7B.7C.1", "Example New Dimmer")

    await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True)

    assert [element for element, _ in addable.writes()] == ["AddNode"]


async def test_a_name_longer_than_iox_keeps_is_refused_before_anything_is_written(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    with pytest.raises(ResolveError, match="IoX keeps only 29"):
        await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=False, name="Example Name Thirty Characters")

    assert addable.writes() == [] and fake_ha.writes() == []


async def test_entity_ids_ha_gives_back_from_the_addresss_earlier_life_are_flagged_with_their_references(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path, repo: Path
) -> None:
    fake_ha.entities.append(
        {"entity_id": "switch.example_old_relay", "unique_id": "00:00:00:00:00:00_7A 7B 7C 1_enabled",
         "platform": "isy994", "device_id": None, "created_at": 0.0}
    )
    fake_ha.related["switch.example_old_relay"] = {"automation": ["automation.example_old_relay"]}

    text = render(await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True))

    given_back = text[text.index("HA gave back"):]
    assert "switch.example_old_relay" in given_back
    assert "automation: automation.example_old_relay" in given_back
    assert "example.yaml:1" in given_back
    assert "light.example_new_dimmer" not in given_back


async def test_new_entities_are_not_flagged_as_given_back(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, tmp_path: Path, repo: Path
) -> None:
    assert "HA gave back" not in render(await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True))


async def test_a_rename_iox_refuses_is_reported_and_ha_is_still_reconciled(
    iox_url: str, ha_url: str, eisy_ssh: SshEndpoint, addable: FakeIox, fake_ha: FakeHa, tmp_path: Path
) -> None:
    addable.refuse.add("RenameNode")

    text = render(await run(iox_url, ha_url, eisy_ssh, tmp_path, apply=True))

    assert fake_ha.writes()[0]["service"] == "reload_config_entry"
    assert "IoX kept the name '7A.7B.7C.1', not 'Example New Dimmer': rename it in eisy-ui." in text
