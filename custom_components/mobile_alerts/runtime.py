"""Runtime state and coordinator lifecycle helpers for Mobile Alerts."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .api import ApiError, MobileAlertsApi
from .const import CONF_PHONE_ID, DOMAIN
from .coordinator import MobileAlertsCoordinator

_LOGGER = logging.getLogger(__name__)

UI_DEVICES_PHONE_ID = "ui_devices"
YAML_OWNER = "yaml"


def normalize_phone_id(phone_id: str | None) -> str:
    """Return the coordinator key, mapping empty phone IDs to ui_devices."""
    return phone_id or UI_DEVICES_PHONE_ID


def async_get_data(hass: HomeAssistant) -> dict[str, Any]:
    """Return the initialized domain data dictionary."""
    data = hass.data.setdefault(DOMAIN, {})
    data.setdefault("entries", {})
    data.setdefault("coordinators", {})
    data.setdefault("coordinators_by_entry", {})
    data.setdefault("entry_devices", {})
    data.setdefault("coordinator_owners", {})
    data.setdefault("locks", {})
    data.setdefault("pending_seeds", {})
    return data


def get_phone_lock(hass: HomeAssistant, phone_id: str) -> asyncio.Lock:
    """Return the setup/unload lock for a phone ID."""
    locks = async_get_data(hass)["locks"]
    lock = locks.get(phone_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[phone_id] = lock
    return lock


def store_pending_seed(
    hass: HomeAssistant, device_id: str, device_data: dict[str, Any]
) -> None:
    """Remember data fetched by the config flow to avoid a second API call."""
    async_get_data(hass)["pending_seeds"][device_id] = device_data


def get_coordinator_for_entry(
    hass: HomeAssistant, entry_id: str
) -> MobileAlertsCoordinator | None:
    """Return the coordinator assigned to a config entry, if any."""
    return async_get_data(hass)["coordinators_by_entry"].get(entry_id)


def _pop_valid_seed(data: dict[str, Any], device_id: str) -> dict[str, Any] | None:
    """Pop a pending seed only if it belongs to the requested device."""
    seed = data["pending_seeds"].pop(device_id, None)
    if seed is not None and seed.get("deviceid") != device_id:
        return None
    return seed


async def async_setup_entry_coordinator(
    hass: HomeAssistant, entry: ConfigEntry
) -> MobileAlertsCoordinator:
    """Create or reuse the shared coordinator for a config entry.

    Raises:
        ConfigEntryNotReady: If the initial API fetch fails or returns no data.
    """
    data = async_get_data(hass)
    existing = data["coordinators_by_entry"].get(entry.entry_id)
    if existing is not None:
        return existing

    device_id = entry.data.get(CONF_DEVICE_ID)
    if not device_id:
        raise ConfigEntryNotReady("No device_id configured in config entry")

    phone_id = normalize_phone_id(entry.data.get(CONF_PHONE_ID, ""))

    async with get_phone_lock(hass, phone_id):
        coordinator: MobileAlertsCoordinator | None = data["coordinators"].get(phone_id)
        seed = _pop_valid_seed(data, device_id)

        if coordinator is None:
            api = MobileAlertsApi(phone_id=phone_id)
            api.add_device(device_id)
            coordinator = MobileAlertsCoordinator(hass, api)

            if seed is not None:
                api.seed_device(seed)
                coordinator.async_set_updated_data(api.export_data() or {"devices": []})
            else:
                try:
                    await coordinator.async_refresh()
                except ApiError as err:
                    await coordinator.async_shutdown()
                    raise ConfigEntryNotReady(
                        f"Unable to fetch initial data for device {device_id}"
                    ) from err

                if not coordinator.last_update_success:
                    err = coordinator.last_exception
                    await coordinator.async_shutdown()
                    raise ConfigEntryNotReady(
                        f"Unable to fetch initial data for device {device_id}"
                    ) from err

                if api.get_reading(device_id) is None:
                    await coordinator.async_shutdown()
                    raise ConfigEntryNotReady(
                        f"No data returned for device {device_id}"
                    )

            await coordinator.async_register_shutdown()
            data["coordinators"][phone_id] = coordinator
            _LOGGER.debug("Created new coordinator for phone_id=%s", phone_id)
        else:
            api = coordinator.api
            added = api.add_device(device_id)
            if seed is not None:
                api.seed_device(seed)
            else:
                try:
                    await api.async_fetch_device(device_id)
                except ApiError as err:
                    if added:
                        api.remove_device(device_id)
                    raise ConfigEntryNotReady(
                        f"Unable to fetch data for device {device_id}"
                    ) from err

                if api.get_reading(device_id) is None:
                    if added:
                        api.remove_device(device_id)
                    raise ConfigEntryNotReady(
                        f"No data returned for device {device_id}"
                    )

            _LOGGER.debug(
                "Reusing existing coordinator for phone_id=%s, registered device %s",
                phone_id,
                device_id,
            )

        data["coordinator_owners"].setdefault(phone_id, set()).add(entry.entry_id)
        data["entries"][entry.entry_id] = entry
        data["coordinators_by_entry"][entry.entry_id] = coordinator
        data["entry_devices"][entry.entry_id] = (phone_id, device_id)
        return coordinator


async def async_unload_entry_coordinator(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Detach a config entry and shut down its coordinator if unused."""
    data = async_get_data(hass)
    data["entries"].pop(entry.entry_id, None)
    data["coordinators_by_entry"].pop(entry.entry_id, None)
    entry_info = data["entry_devices"].pop(entry.entry_id, None)
    if entry_info is None:
        return

    phone_id, device_id = entry_info
    async with get_phone_lock(hass, phone_id):
        coordinator = data["coordinators"].get(phone_id)
        if coordinator is not None:
            coordinator.api.remove_device(device_id)

        owners = data["coordinator_owners"].get(phone_id)
        if owners is not None:
            owners.discard(entry.entry_id)

        if not owners:
            data["coordinator_owners"].pop(phone_id, None)
            coordinator = data["coordinators"].pop(phone_id, None)
            if coordinator is not None:
                await coordinator.async_shutdown()
                _LOGGER.debug(
                    "Shut down coordinator for phone_id=%s (no entries left)",
                    phone_id,
                )


async def async_setup_yaml_coordinator(
    hass: HomeAssistant, phone_id: str, device_ids: list[str]
) -> MobileAlertsCoordinator:
    """Create or reuse a coordinator for YAML-configured devices.

    Raises:
        ApiError: If fetching initial data fails.
    """
    data = async_get_data(hass)
    normalized_phone_id = normalize_phone_id(phone_id)

    async with get_phone_lock(hass, normalized_phone_id):
        coordinator = data["coordinators"].get(normalized_phone_id)
        if coordinator is None:
            api = MobileAlertsApi(phone_id=normalized_phone_id)
            for device_id in device_ids:
                api.add_device(device_id)
            coordinator = MobileAlertsCoordinator(hass, api)
            try:
                await coordinator.async_refresh()
                if not coordinator.last_update_success or api.export_data() is None:
                    raise ApiError("Initial refresh failed") from (
                        coordinator.last_exception
                    )
            except Exception:
                await coordinator.async_shutdown()
                raise
            await coordinator.async_register_shutdown()
            data["coordinators"][normalized_phone_id] = coordinator
        else:
            api = coordinator.api
            added = [device_id for device_id in device_ids if api.add_device(device_id)]
            try:
                for device_id in added:
                    await api.async_fetch_device(device_id)
            except ApiError:
                for device_id in added:
                    api.remove_device(device_id)
                raise

        data["coordinator_owners"].setdefault(normalized_phone_id, set()).add(
            YAML_OWNER
        )
        return coordinator
