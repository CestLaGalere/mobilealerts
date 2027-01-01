"""Integration tests for coordinator lifecycle, retries and shared state."""

import asyncio
from copy import deepcopy
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.mobile_alerts.api import ApiError, MobileAlertsApi
from custom_components.mobile_alerts.const import CONF_MODEL_ID, CONF_PHONE_ID, DOMAIN
from custom_components.mobile_alerts.runtime import (
    async_setup_entry_coordinator,
    async_setup_yaml_coordinator,
    store_pending_seed,
)

DEVICE_A = "A1B2C3D4E5F6"
DEVICE_B = "B2C3D4E5F6A7"


class FakeApiBackend:
    """Fake Mobile Alerts API used by patching _post_api_request."""

    def __init__(
        self,
        devices: dict[str, dict],
        *,
        delay: float = 0,
    ) -> None:
        self.devices = devices
        self.delay = delay
        self.calls: list[dict] = []

    async def __call__(self, request_payload: dict) -> dict:
        self.calls.append(request_payload)
        if self.delay:
            await asyncio.sleep(self.delay)
        device_ids = [
            device_id
            for device_id in request_payload.get("deviceids", "").split(",")
            if device_id
        ]
        return {
            "success": True,
            "devices": [
                deepcopy(self.devices[device_id])
                for device_id in device_ids
                if device_id in self.devices
            ],
        }


def make_device_data(device_id: str, temperature: float = 20.0) -> dict:
    """Build a device payload matching the Mobile Alerts API shape."""
    return {
        "deviceid": device_id,
        "lastseen": 1761498841,
        "lowbattery": False,
        "measurement": {
            "idx": 1,
            "ts": 1761498838,
            "c": 1761498841,
            "b": 100,
            "t1": temperature,
            "t2": 19.0,
            "h": 50.0,
        },
    }


def make_entry(entry_id: str, device_id: str, name: str) -> MockConfigEntry:
    """Build a Mobile Alerts config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        unique_id=device_id,
        title=name,
        data={
            CONF_DEVICE_ID: device_id,
            CONF_NAME: name,
            CONF_MODEL_ID: "MA10300",
            CONF_PHONE_ID: "ui_devices",
        },
    )


def device_temperature_entity_id(hass: HomeAssistant, device_id: str) -> str:
    """Return the entity ID of the t1 temperature sensor for a device."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{device_id}t1")
    assert entity_id is not None
    return entity_id


@pytest.mark.asyncio
async def test_setup_retries_after_api_error(hass: HomeAssistant):
    """A temporary API failure leaves the entry in SETUP_RETRY (#66)."""
    entry = make_entry("entry_a", DEVICE_A, "Device A")
    entry.add_to_hass(hass)

    with patch.object(
        MobileAlertsApi,
        "_post_api_request",
        side_effect=ApiError("Connection error"),
    ):
        result = await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert result is False
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert DEVICE_A not in hass.data[DOMAIN]["entries"]
    assert hass.data[DOMAIN]["coordinators"] == {}
    assert hass.data[DOMAIN]["coordinators_by_entry"] == {}

    backend = FakeApiBackend({DEVICE_A: make_device_data(DEVICE_A)})
    entry.async_cancel_retry_setup()
    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        async with entry.setup_lock:
            await entry.async_setup(hass)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert "ui_devices" in hass.data[DOMAIN]["coordinators"]
    assert (
        hass.data[DOMAIN]["coordinators_by_entry"][entry.entry_id]
        is hass.data[DOMAIN]["coordinators"]["ui_devices"]
    )


@pytest.mark.asyncio
async def test_parallel_setups_share_one_coordinator(hass: HomeAssistant):
    """Concurrent setups with the same phone_id create one coordinator (#62.2)."""
    entries = [
        make_entry("entry_a", DEVICE_A, "Device A"),
        make_entry("entry_b", DEVICE_B, "Device B"),
    ]
    backend = FakeApiBackend(
        {
            DEVICE_A: make_device_data(DEVICE_A),
            DEVICE_B: make_device_data(DEVICE_B),
        },
        delay=0.05,
    )

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        coordinators = await asyncio.gather(
            *(async_setup_entry_coordinator(hass, entry) for entry in entries)
        )

    data = hass.data[DOMAIN]
    assert len(data["coordinators"]) == 1
    coordinator = data["coordinators"]["ui_devices"]
    assert coordinators[0] is coordinator
    assert coordinators[1] is coordinator
    for entry in entries:
        assert data["coordinators_by_entry"][entry.entry_id] is coordinator
        assert entry.entry_id in data["coordinator_owners"]["ui_devices"]
    assert set(coordinator.api._device_ids) == {DEVICE_A, DEVICE_B}


@pytest.mark.asyncio
async def test_reload_shared_entry_keeps_coordinator_alive(hass: HomeAssistant):
    """Reloading one shared entry must not shut down the coordinator (#61)."""
    entry_a = make_entry("entry_a", DEVICE_A, "Device A")
    entry_b = make_entry("entry_b", DEVICE_B, "Device B")
    backend = FakeApiBackend(
        {
            DEVICE_A: make_device_data(DEVICE_A, 20.0),
            DEVICE_B: make_device_data(DEVICE_B, 21.0),
        }
    )

    for entry in (entry_a, entry_b):
        entry.add_to_hass(hass)

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        assert await hass.config_entries.async_setup(entry_a.entry_id)
        await hass.async_block_till_done()
        assert entry_b.state is ConfigEntryState.LOADED

        coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]
        assert await hass.config_entries.async_reload(entry_a.entry_id)
        await hass.async_block_till_done()

        assert hass.data[DOMAIN]["coordinators"]["ui_devices"] is coordinator
        assert coordinator._shutdown_requested is False
        assert set(coordinator.api._device_ids) == {DEVICE_A, DEVICE_B}
        assert (
            hass.data[DOMAIN]["coordinators_by_entry"][entry_a.entry_id] is coordinator
        )
        assert (
            hass.data[DOMAIN]["coordinators_by_entry"][entry_b.entry_id] is coordinator
        )

        entity_a = device_temperature_entity_id(hass, DEVICE_A)
        entity_b = device_temperature_entity_id(hass, DEVICE_B)
        assert hass.states.get(entity_a).state == "20.0"
        assert hass.states.get(entity_b).state == "21.0"

        backend.devices[DEVICE_A]["measurement"]["t1"] = 22.5
        backend.devices[DEVICE_B]["measurement"]["t1"] = 23.5
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert hass.states.get(entity_a).state == "22.5"
    assert hass.states.get(entity_b).state == "23.5"


@pytest.mark.asyncio
async def test_unload_one_entry_keeps_shared_coordinator(hass: HomeAssistant):
    """Unloading one entry removes only its device and keeps the coordinator."""
    entry_a = make_entry("entry_a", DEVICE_A, "Device A")
    entry_b = make_entry("entry_b", DEVICE_B, "Device B")
    backend = FakeApiBackend(
        {
            DEVICE_A: make_device_data(DEVICE_A),
            DEVICE_B: make_device_data(DEVICE_B),
        }
    )

    for entry in (entry_a, entry_b):
        entry.add_to_hass(hass)

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        assert await hass.config_entries.async_setup(entry_a.entry_id)
        await hass.async_block_till_done()
        assert entry_b.state is ConfigEntryState.LOADED

        coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]
        assert await hass.config_entries.async_unload(entry_a.entry_id)
        await hass.async_block_till_done()

        data = hass.data[DOMAIN]
        assert entry_a.entry_id not in data["entries"]
        assert entry_a.entry_id not in data["coordinators_by_entry"]
        assert entry_a.entry_id not in data["entry_devices"]
        assert data["coordinators"]["ui_devices"] is coordinator
        assert coordinator._shutdown_requested is False
        assert coordinator.api._device_ids == [DEVICE_B]
        assert coordinator.api.get_reading(DEVICE_A) is None
        assert coordinator.api.get_reading(DEVICE_B) is not None

        response = await hass.services.async_call(
            DOMAIN,
            "dump_raw_response",
            {},
            blocking=True,
            return_response=True,
        )
        assert set(response["data"]) == {entry_b.entry_id}


@pytest.mark.asyncio
async def test_unload_last_entry_shuts_down_coordinator(hass: HomeAssistant):
    """Unloading the last entry shuts down and removes the coordinator."""
    entry_a = make_entry("entry_a", DEVICE_A, "Device A")
    backend = FakeApiBackend({DEVICE_A: make_device_data(DEVICE_A)})
    entry_a.add_to_hass(hass)

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        assert await hass.config_entries.async_setup(entry_a.entry_id)
        await hass.async_block_till_done()
        coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]

        assert await hass.config_entries.async_unload(entry_a.entry_id)
        await hass.async_block_till_done()

        data = hass.data[DOMAIN]
        assert data["coordinators"] == {}
        assert data["coordinators_by_entry"] == {}
        assert data["coordinator_owners"] == {}
        assert data["entry_devices"] == {}
        assert coordinator._shutdown_requested is True


@pytest.mark.asyncio
async def test_reload_sole_entry_creates_new_coordinator(hass: HomeAssistant):
    """Reloading the only entry replaces the coordinator cleanly."""
    entry = make_entry("entry_a", DEVICE_A, "Device A")
    backend = FakeApiBackend({DEVICE_A: make_device_data(DEVICE_A)})
    entry.add_to_hass(hass)

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        old_coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        new_coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]
        assert new_coordinator is not old_coordinator
        assert old_coordinator._shutdown_requested is True
        assert new_coordinator._shutdown_requested is False
        assert new_coordinator.api._device_ids == [DEVICE_A]
        assert (
            hass.data[DOMAIN]["coordinators_by_entry"][entry.entry_id]
            is new_coordinator
        )


@pytest.mark.asyncio
async def test_setup_uses_pending_seed_without_api_call(hass: HomeAssistant):
    """Config flow seed data is consumed during setup without another call."""
    entry = make_entry("entry_a", DEVICE_A, "Device A")
    seeded = make_device_data(DEVICE_A, 12.5)
    store_pending_seed(hass, DEVICE_A, seeded)
    entry.add_to_hass(hass)

    with patch.object(
        MobileAlertsApi,
        "_post_api_request",
        side_effect=AssertionError("API must not be called for seeded setup"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.data[DOMAIN]["pending_seeds"] == {}
    coordinator = hass.data[DOMAIN]["coordinators"]["ui_devices"]
    assert coordinator.api.get_reading(DEVICE_A)["measurement"]["t1"] == 12.5
    entity_id = device_temperature_entity_id(hass, DEVICE_A)
    assert hass.states.get(entity_id).state == "12.5"


@pytest.mark.asyncio
async def test_setup_creates_last_api_update_sensor(hass: HomeAssistant):
    """Each configured device gets a diagnostic last API update sensor."""
    entry = make_entry("entry_a", DEVICE_A, "Device A")
    backend = FakeApiBackend({DEVICE_A: make_device_data(DEVICE_A)})
    entry.add_to_hass(hass)

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{DEVICE_A}_last_api_update"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes.get("device_class") == "timestamp"
    assert state.state == "unknown"


@pytest.mark.asyncio
async def test_yaml_helper_shares_and_updates_coordinator(hass: HomeAssistant):
    """YAML helper registers devices on an existing shared coordinator."""
    backend = FakeApiBackend(
        {
            DEVICE_A: make_device_data(DEVICE_A),
            DEVICE_B: make_device_data(DEVICE_B),
        }
    )

    with patch.object(MobileAlertsApi, "_post_api_request", new=backend):
        coordinator = await async_setup_yaml_coordinator(hass, "", [DEVICE_A])
        again = await async_setup_yaml_coordinator(hass, "", [DEVICE_B])
        await hass.async_block_till_done()

    assert again is coordinator
    data = hass.data[DOMAIN]
    assert data["coordinators"]["ui_devices"] is coordinator
    assert data["coordinator_owners"]["ui_devices"] == {"yaml"}
    assert set(coordinator.api._device_ids) == {DEVICE_A, DEVICE_B}
    assert coordinator.api.get_reading(DEVICE_A) is not None
    assert coordinator.api.get_reading(DEVICE_B) is not None
