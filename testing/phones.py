"""Household phones: mobile_app devices whose Notifications are captured.

A blueprint takes phones as device inputs and notifies each one through
notify.mobile_app_<phone>. Every name here is a placeholder (ADR 0004).
"""

from dataclasses import dataclass
from typing import Any

import pytest
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.util import slugify
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)


@dataclass
class Phone:
    device_id: str
    notify: str
    calls: list[ServiceCall]

    @property
    def notifications(self) -> list[dict[str, Any]]:
        """Each notify call's data, such as message, title and data.push or data.tag."""
        return [dict(call.data) for call in self.calls]


def add_phone(hass: HomeAssistant, name: str) -> Phone:
    slug = slugify(name)
    entry = MockConfigEntry(domain="mobile_app", data={"device_name": name})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("mobile_app", slug)},
        name=name,
    )
    calls = async_mock_service(hass, "notify", f"mobile_app_{slug}")
    return Phone(device.id, f"notify.mobile_app_{slug}", calls)


def record_notify_calls(hass: HomeAssistant) -> list[str]:
    """Every notify service called from now on, as `notify.<service>`, in order.

    The listener is a callback, so it records on the event loop as the call
    is made. A plain function would run in the executor, and a test that
    reads the list right after letting runs start could miss the last call.
    """
    calls: list[str] = []

    @callback
    def record(event: Event) -> None:
        if event.data["domain"] == "notify":
            calls.append(f"notify.{event.data['service']}")

    hass.bus.async_listen("call_service", record)
    return calls


@pytest.fixture
async def recipient(hass: HomeAssistant) -> Phone:
    return add_phone(hass, "Test Phone")


@pytest.fixture
async def other_recipient(hass: HomeAssistant) -> Phone:
    """A second household phone; add it to an automation's recipients to use it."""
    return add_phone(hass, "Other Phone")


@pytest.fixture
async def administrator(hass: HomeAssistant) -> Phone:
    """The Administrator's phone, the only one Infrastructure notifies (ADR 0006)."""
    return add_phone(hass, "Admin Phone")
