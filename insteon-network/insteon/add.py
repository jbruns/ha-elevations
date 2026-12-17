"""`insteon add ADDRESS NAME`: add a Device to the Controller, then Reconcile HA.

By default IoX erases the Device's Links and writes its own (`AddNode` flag 1),
so nothing from the Device's past life survives. `--from-links` instead keeps
its Links and has IoX add the Devices they name and build Scenes from them
(flag 3). A dry run unless given `--apply`. Applying takes the lock and backs
up IoX and HA's registries first. For a Battery Device (`--battery`), the
Administrator holds its Set button before IoX adds it. Afterwards HA reloads
the isy994 integration, and the new entity IDs are printed.

IoX ignores the name `AddNode` is sent and names the Device after its address
(`1A.2B.3C.1`), so the tool renames it (`RenameNode`) before HA reloads: HA
takes its entity IDs from the name it first sees. IoX also cuts a name to
`MAX_NAME` characters without saying so, so a longer NAME is refused.

HA gives an entity back its old ID and settings when its unique ID returns,
so an address HA has had before (a used Device) can come back as, say,
`switch.example_porch`, still named by automations and dashboards. Entities
created before the add began are such, and are reported with their
References.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from insteon.address import InsteonAddress
from insteon.ha import HaClient
from insteon.iox import IoxClient, IoxError
from insteon.network import Device, Network
from insteon.prune import PruneResult, reconcile
from insteon.refs import RefsReport, render as render_refs, report as refs_report
from insteon.rails import DeviceWrite, HaRegistryBackup, IoxBackup, Rails, confirm_write, hold_set
from insteon.resolve import ResolveError, ha_entity_ids

ERASE_LINKS, FROM_LINKS = 1, 3
MAX_NAME = 29
"""The longest name IoX keeps; it cuts a longer one short without an error (seen on IoX 6)."""
CLOCK_ALLOWANCE = 60
"""Seconds an entity's `created_at` must predate the add by to count as given back, for clock skew with HA."""


@dataclass
class AddResult:
    address: InsteonAddress
    name: str
    from_links: bool
    battery: bool
    applied: bool = False
    skipped: bool = False
    device: Device | None = None
    write: DeviceWrite | None = None
    reconciled: PruneResult | None = None
    entity_ids: tuple[str, ...] = ()
    renamed: bool = False
    """Whether IoX ignored the name and the tool renamed the Device."""
    given_back: RefsReport | None = None
    """The entities HA gave back old IDs to, with their References; None when there are none."""
    iox_backup: Path | None = None
    backup: Path | None = None


async def add(
    iox: IoxClient,
    ha: HaClient,
    rails: Rails,
    iox_backup: IoxBackup,
    address_text: str,
    name: str,
    *,
    from_links: bool = False,
    battery: bool = False,
    prompt: Callable[[str], str] = input,
    repo: Path,
    progress: Callable[[str], None] = lambda message: None,
) -> AddResult:
    address = InsteonAddress.try_parse(address_text)
    if address is None:
        raise ResolveError(f"{address_text!r} is not an Insteon Address")
    if not name.strip():
        raise ResolveError("a Device needs a name")
    if len(name) > MAX_NAME:
        raise ResolveError(f"{name!r} is {len(name)} characters; IoX keeps only {MAX_NAME}, so give a shorter name")
    result = AddResult(address, name, from_links, battery)
    _check_new(await iox.network(), address)
    if not rails.apply:
        return result

    async with rails.changing("add", [iox_backup, HaRegistryBackup(ha)]) as folder:
        result.iox_backup, result.backup = iox_backup.path, folder
        _check_new(await iox.network(), address)  # again, under the lock
        if battery:
            if hold_set(f"{address} {name}", prompt, other="type s to stop").startswith("s"):
                result.skipped = True
                return result
        progress(f"Adding {address} {name}" + (", building Scenes from its Links" if from_links else ", erasing its Links"))
        started = time.time()
        write = await iox.add_device(address, name, flag=FROM_LINKS if from_links else ERASE_LINKS, until_clear=battery)
        network = await iox.network()
        result.device = network.device(address)
        if result.device is None:
            raise IoxError(
                f"IoX did not add {address}. Check it is powered and in range; a new Device may need its Set "
                "button held (pass --battery to be prompted)"
            )
        result.write = await confirm_write(iox, result.device, write)
        if result.device.name != name:
            progress(f"Renaming {result.device.name} to {name}: IoX ignores the name it is added with")
            try:  # the Device is added either way, so a failed rename is reported and HA still Reconciled
                await iox.rename_node(result.device.primary, name)
            except IoxError as error:
                progress(f"IoX did not rename it: {error}")
            else:
                network = await iox.network()
                result.device = network.device(address) or result.device
                result.renamed = True
        progress("Reconciling HA: reloading the isy994 integration, then pruning")
        result.reconciled = await reconcile(iox, ha)
        registry = await ha.registry()
        result.entity_ids = ha_entity_ids(result.device, network, registry)
        given_back = _given_back(result.entity_ids, registry.entities, before=started - CLOCK_ALLOWANCE)
        if given_back:
            result.given_back = await refs_report(ha, result.device, network, registry, repo=repo, only=given_back)
        result.applied = True
    return result


def _given_back(entity_ids: tuple[str, ...], entities: Sequence[dict[str, Any]], *, before: float) -> frozenset[str]:
    """The entities HA created before `before`: so given back from a deleted entity, not new.

    HA's `created_at` is 0 for an entity older than the field.
    """
    wanted = set(entity_ids)
    return frozenset(
        str(e["entity_id"]) for e in entities
        if e.get("entity_id") in wanted and e.get("created_at") is not None and float(e["created_at"]) < before
    )


def _check_new(network: Network, address: InsteonAddress) -> None:
    existing = network.device(address)
    if existing is not None:
        raise ResolveError(f"the Controller already has {address}: {existing.name}")


def render(result: AddResult) -> str:
    how = "keeping its Links and building Scenes from them" if result.from_links else "erasing its Links"
    if not result.applied and not result.skipped:
        lines = [f"Would add {result.address} {result.name}, {how}."]
        if result.battery:
            lines.append("  A Battery Device: you will be asked to hold its Set button first.")
        lines.append("Then Reconcile HA: reload the isy994 integration, and list the new entities.")
        lines.append("Dry run: nothing changed. Pass --apply to add it.")
        return "\n".join(lines) + "\n"
    if result.skipped:
        return f"Stopped at the prompt: {result.address} was not added.\n"
    device = result.device
    assert device is not None
    lines = [f"Added {device.label} ({device.model}, {len(device.buttons)} Buttons), {how}."]
    if result.write is not None and result.write.outcome:
        lines.append(f"  {result.write.outcome}.")
    elif device.battery and not result.battery:
        lines.append(
            "  It is a Battery Device, so IoX may hold Pending Writes for it: hold its Set button and run "
            "`insteon restore` on it."
        )
    if device.name != result.name:
        lines.append(f"  IoX kept the name {device.name!r}, not {result.name!r}: rename it in eisy-ui.")
    elif result.renamed:
        lines.append("  IoX ignored the name it was added with, so the tool renamed it.")
    lines.append("Its HA entities: " + (", ".join(result.entity_ids) or "none yet; check the isy994 integration"))
    if result.given_back is not None:
        ids = ", ".join(entity.entity_id for entity in result.given_back.entities)
        lines.append(
            f"HA gave back entity IDs from an earlier Device at {device.address}, with their old settings: {ids}. "
            "Rename them in HA if this Device does a different job, and fix their References:"
        )
        lines.append(render_refs(result.given_back).rstrip("\n"))
    if result.iox_backup is not None:
        lines.append(f"IoX backup: {result.iox_backup}")
    return "\n".join(lines) + "\n"
