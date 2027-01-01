"""Mobile Alerts API communication module."""

import json
import logging
import os
from asyncio import timeout
from datetime import UTC, datetime
from typing import Any, Final

import aiohttp

_LOGGER: Final = logging.getLogger(__name__)


class ApiError(Exception):
    """Mobile Alerts API Error."""


class MobileAlertsApi:
    """Interact with Mobile Alerts API."""

    # Allow overriding API URL via environment variable (for testing)
    API_URL = os.getenv(
        "MOBILE_ALERTS_API_URL",
        "https://www.data199.com/api/pv1/device/lastmeasurement",
    )

    def __init__(self, phone_id: str) -> None:
        """Initialize the API client.

        Args:
            phone_id: The Mobile Alerts phone/app id, or the sentinel
                ``"ui_devices"`` for users who configured devices via the HA
                UI without supplying a phone id.

        Note:
            The ``phone_id`` is **only** used by :meth:`discover_devices`.
            The ``lastmeasurement`` endpoint deliberately omits it (see
            ``_fetch_device`` / ``_fetch_batch`` below) because the upstream
            API returns ``HTTP 400`` for some accounts when ``phoneid`` is
            included alongside ``deviceids`` (issue #54). The ``phone_id`` is
            still stored on the instance so a future feature (e.g. surfacing
            alert flags per issue #22) can opt back in without re-plumbing
            configuration.
        """
        self._phone_id = phone_id
        self._device_ids: list[str] = []
        self._data: list[dict[str, Any]] | None = None
        # Device IDs that were present in the most recent successful API
        # response. Used to distinguish fresh readings from retained/stale ones.
        self._fresh_device_ids: set[str] = set()
        # Timestamp of the last successful API response. Exposed as a
        # diagnostic sensor so users can tell an API/network failure apart from
        # a device that simply has not reported new data.
        self.last_successful_request: datetime | None = None

    def add_device(self, device_id: str) -> bool:
        """Register a device ID without fetching its data.

        Returns:
            True if the device was newly added, False if it was already known.
        """
        if device_id in self._device_ids:
            return False
        self._device_ids.append(device_id)
        _LOGGER.debug("Device %s registered", device_id)
        return True

    def remove_device(self, device_id: str) -> None:
        """Remove a device and its retained data from the API client."""
        if device_id in self._device_ids:
            self._device_ids.remove(device_id)
            _LOGGER.debug("Device %s unregistered", device_id)
        if self._data is not None:
            self._data = [
                device_data
                for device_data in self._data
                if device_data.get("deviceid") != device_id
            ]
            if not self._data:
                self._data = None
        self._fresh_device_ids.discard(device_id)

    async def register_device(self, device_id: str) -> None:
        """Register a device and fetch its data immediately.

        This is kept for the config flow validation and backwards compatibility.
        Setup of config entries uses add_device()/async_fetch_device() instead so
        failures can be rolled back cleanly.

        Args:
            device_id: The device ID to register and fetch

        Raises:
            ApiError: If fetching device data fails
        """
        added = self.add_device(device_id)
        try:
            await self._fetch_device(device_id)
        except ApiError:
            if added:
                self.remove_device(device_id)
            raise

    async def async_fetch_device(self, device_id: str) -> None:
        """Fetch data for a single registered device.

        Raises:
            ApiError: If fetching device data fails
        """
        await self._fetch_device(device_id)

    def seed_device(self, device_data: dict[str, Any]) -> None:
        """Merge already fetched device data into the cache.

        Used by the config flow to avoid an extra API request right after
        validation. Existing readings for other devices are preserved.
        """
        device_id = device_data.get("deviceid")
        if not device_id:
            return
        self._merge_devices([device_data])
        self._fresh_device_ids.add(device_id)
        # Seed data was just fetched from the API by the config flow.
        self.last_successful_request = datetime.now(UTC)

    def is_stale(self, device_id: str) -> bool:
        """Return True if no fresh reading was received for the device."""
        return device_id not in self._fresh_device_ids

    def export_data(self) -> dict[str, Any] | None:
        """Return coordinator-compatible data snapshot, if data is available."""
        if self._data:
            return {"devices": self._data}
        return None

    def get_reading(self, device_id: str) -> dict[str, Any] | None:
        """Get sensor reading for a specific device.

        Args:
            device_id: The device ID to fetch data for

        Returns:
            Device data dictionary or None if not found
        """
        if self._data is None:
            _LOGGER.debug("No sensor data available yet")
            return None

        for sensor_data in self._data:
            if device_id == sensor_data.get("deviceid"):
                return sensor_data

        _LOGGER.debug("Device %s not found in API response", device_id)
        return None

    def _merge_devices(self, devices: list[dict[str, Any]]) -> None:
        """Merge device payloads into the cached data by deviceid."""
        if not devices:
            return
        if self._data is None:
            self._data = []
        index = {
            device_data.get("deviceid"): position
            for position, device_data in enumerate(self._data)
            if device_data.get("deviceid")
        }
        for device_data in devices:
            device_id = device_data.get("deviceid")
            if not device_id:
                continue
            if device_id in index:
                self._data[index[device_id]] = device_data
            else:
                index[device_id] = len(self._data)
                self._data.append(device_data)

    async def fetch_data(self, is_initial: bool = False) -> dict[str, Any] | None:
        """Fetch latest measurement data from Mobile Alerts API.

        For regular 10-minute updates, always uses batch mode to fetch all devices
        in a single request.

        Args:
            is_initial: Currently unused - kept for backward compatibility

        Returns:
            dict with API response containing devices data, or None if empty

        Raises:
            ApiError: If API communication fails
        """
        await self._fetch_batch()
        return self.export_data()

    async def _fetch_device(self, device_id: str) -> None:
        """Fetch data for a single device during setup.

        Called from register_device() to fetch the newly registered device's data
        without re-fetching all previously registered devices.

        Note:
            We intentionally do **not** send ``phoneid`` with ``lastmeasurement``
            requests. The Mobile Alerts API is inconsistent across accounts:
            when the supplied ``phoneid`` is not linked to the queried
            ``deviceids`` in MA's database the endpoint returns ``HTTP 400``
            (issue #54). The ``phoneid`` is only required by
            :meth:`discover_devices` and is therefore only attached there.

            Side effect: response ``measurement`` payloads will not include
            the alert-flag fields that are gated behind ``phoneid``. The HA
            integration does not currently expose those flags as entities, so
            this is a no-op for users. Re-introducing ``phoneid`` here is a
            future opt-in (issue #22 follow-up) and should be guarded against
            the same ``HTTP 400`` case before being shipped.

        Args:
            device_id: The device ID to fetch

        Raises:
            ApiError: If API communication fails
        """
        _LOGGER.debug("Fetching initial data for device %s", device_id)
        request_payload = {"deviceids": device_id}

        try:
            response_data = await self._post_api_request(request_payload)
        except ApiError:
            self._fresh_device_ids.discard(device_id)
            raise

        devices = response_data.get("devices", []) if response_data else []
        matched_devices = [
            device_data
            for device_data in devices
            if device_data.get("deviceid") == device_id
        ]
        if matched_devices:
            self._merge_devices(matched_devices)
            self._fresh_device_ids.add(device_id)
            _LOGGER.debug("Got initial data for device %s", device_id)
        else:
            self._fresh_device_ids.discard(device_id)
            _LOGGER.warning("No data returned for device %s", device_id)

    async def _fetch_batch(self) -> None:
        """Fetch all registered devices in a single batch request.

        This is used for regular 10-minute updates to minimize API calls.

        Note:
            Same rationale as :meth:`_fetch_device`: ``phoneid`` is omitted to
            avoid ``HTTP 400`` for accounts where the phoneid is not linked to
            the queried devices in MA's database (issue #54).
        """
        _LOGGER.debug("Fetching data from Mobile Alerts API (batch mode)")

        if not self._device_ids:
            _LOGGER.debug("No devices registered for data fetching")
            return

        request_payload = {"deviceids": ",".join(self._device_ids)}

        try:
            response_data = await self._post_api_request(request_payload)
        except ApiError:
            # Keep retained data but mark everything as stale until the next
            # successful response.
            self._fresh_device_ids.clear()
            raise

        devices = response_data.get("devices", []) if response_data else []
        if not isinstance(devices, list):
            self._fresh_device_ids.clear()
            raise ApiError("Invalid devices payload in API response")

        self._merge_devices(devices)
        self._fresh_device_ids = {
            device_data["deviceid"]
            for device_data in devices
            if device_data.get("deviceid")
        }

        if devices:
            _LOGGER.debug(
                "Successfully fetched data for %d devices",
                len(devices),
            )
            # Log device details for debugging
            for device in devices:
                device_id = device.get("deviceid")
                measurement = device.get("measurement", {})
                if measurement:
                    meas_keys = list(measurement.keys())
                    _LOGGER.debug(
                        "Device %s: measurement_keys=%s, data=%s",
                        device_id,
                        meas_keys,
                        measurement,
                    )
        else:
            _LOGGER.warning(
                "API returned no devices; keeping previous readings as stale"
            )

    async def _post_api_request(
        self, request_payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Post a request to the Mobile Alerts API and handle the response.

        This is a private helper method to avoid code duplication between
        single device and batch fetches.

        Args:
            request_payload: The request payload (deviceids and optional phoneid)

        Returns:
            The parsed JSON response, or None if there was an error

        Raises:
            ApiError: If API communication fails
        """
        headers = {"Content-Type": "application/json"}
        json_data = json.dumps(request_payload)

        _LOGGER.debug("API Request: %s", json_data)

        try:
            async with timeout(30):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as session:
                    async with session.post(
                        self.API_URL, data=json_data, headers=headers
                    ) as response:
                        if response.status != 200:
                            _LOGGER.error(
                                "API error: HTTP %s, URL: %s",
                                response.status,
                                self.API_URL,
                            )
                            raise ApiError(f"HTTP {response.status}")

                        response_text = await response.text()
                        sensor_response = json.loads(response_text)

                        if not sensor_response.get("success", False):
                            error_code = sensor_response.get("errorcode")
                            error_msg = sensor_response.get("errormessage")
                            _LOGGER.error("API error: %s - %s", error_code, error_msg)
                            raise ApiError(f"API error {error_code}: {error_msg}")

                        self.last_successful_request = datetime.now(UTC)
                        return sensor_response

        except ApiError:
            raise
        except TimeoutError as err:
            _LOGGER.warning("Timeout connecting to Mobile Alerts API")
            raise ApiError("Connection timeout") from err
        except aiohttp.ClientError as err:
            _LOGGER.warning("Connection error to Mobile Alerts API: %s", err)
            raise ApiError("Connection error") from err
        except json.JSONDecodeError as err:
            _LOGGER.warning("Invalid JSON response from API: %s", err)
            raise ApiError("Invalid JSON response") from err
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("Unexpected error fetching data: %s", err)
            raise ApiError(f"Unexpected error: {err}") from err

    async def discover_devices(self) -> list[dict[str, Any]]:
        """Discover all available devices for this phone_id.

        This is used during setup to find all devices associated with the account.
        Unlike fetch_data(), this doesn't require pre-registered devices.

        Returns:
            List of device dictionaries with 'deviceid' and other fields

        Raises:
            ApiError: If API communication fails
        """
        try:
            _LOGGER.debug(
                "Discovering devices for phone_id %s from Mobile Alerts API",
                self._phone_id,
            )

            # For discovery, send request with phone_id and empty deviceids
            # This tells the API to return all devices for this phone_id
            request_payload = {
                "phoneid": self._phone_id,
                "deviceids": "",  # Empty string to get all devices
            }

            headers = {"Content-Type": "application/json"}
            json_data = json.dumps(request_payload)

            _LOGGER.debug("Discovery Request payload: %s", json_data)

            async with timeout(30):
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as session:
                    async with session.post(
                        self.API_URL, data=json_data, headers=headers
                    ) as response:
                        response_text = await response.text()
                        _LOGGER.debug(
                            "Discovery API Response: status=%s, body=%s",
                            response.status,
                            response_text[:200] if response_text else "empty",
                        )

                        if response.status != 200:
                            _LOGGER.error(
                                "API error: HTTP %s, URL: %s, body: %s",
                                response.status,
                                self.API_URL,
                                response_text[:200],
                            )
                            raise ApiError(f"HTTP {response.status}")

                        sensor_response = json.loads(response_text)

                        if not sensor_response.get("success", False):
                            error_code = sensor_response.get("errorcode")
                            error_msg = sensor_response.get("errormessage")
                            _LOGGER.error("API error: %s - %s", error_code, error_msg)
                            return []

                        devices = sensor_response.get("devices", [])
                        if devices:
                            _LOGGER.debug(
                                "Successfully discovered %d devices",
                                len(devices),
                            )
                        else:
                            _LOGGER.warning(
                                "No devices found for phone_id %s",
                                self._phone_id,
                            )

                        return devices

        except ApiError:
            raise
        except TimeoutError as err:
            _LOGGER.warning("Timeout during device discovery")
            raise ApiError("Connection timeout") from err
        except aiohttp.ClientError as err:
            _LOGGER.warning("Connection error during device discovery: %s", err)
            raise ApiError("Connection error") from err
        except json.JSONDecodeError as err:
            _LOGGER.warning("Invalid JSON response during device discovery: %s", err)
            raise ApiError("Invalid JSON response") from err
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("Unexpected error during device discovery: %s", err)
            raise ApiError(f"Unexpected error: {err}") from err
