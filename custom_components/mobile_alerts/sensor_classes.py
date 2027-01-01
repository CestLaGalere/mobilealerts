"""Sensor entity classes for Mobile Alerts."""

import logging
from datetime import datetime, timezone
from typing import Any, Final, cast

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_NAME,
    CONF_TYPE,
    PERCENTAGE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfLength,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION
from .coordinator import MobileAlertsCoordinator

try:
    from homeassistant.const import UnitOfRatio

    PARTS_PER_MILLION: Final[str] = UnitOfRatio.PARTS_PER_MILLION
except ImportError:
    # Older Home Assistant versions have no UnitOfRatio (and the constant is
    # not deprecated there). Drop this fallback once the minimum HA version
    # ships UnitOfRatio, since the old constant is removed in HA 2027.8.
    from homeassistant.const import (  # type: ignore[attr-defined,no-redef]
        CONCENTRATION_PARTS_PER_MILLION as PARTS_PER_MILLION,
    )

_LOGGER: Final = logging.getLogger(__name__)


def _build_state_attributes(
    coordinator: MobileAlertsCoordinator,
    device_id: str,
    data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build entity attributes and mark retained readings as stale."""
    attributes = dict(data) if data is not None else {}
    if data is not None:
        is_stale = getattr(coordinator, "is_stale", None)
        if callable(is_stale):
            attributes["data_stale"] = bool(is_stale(device_id))
    return attributes


def _parse_low_battery(value: Any) -> bool | None:
    """Parse a battery flag; return None when the value is missing/malformed."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "low"}:
            return True
        if normalized in {"false", "0", "no", "ok"}:
            return False
    return None


class MobileAlertsSensor(CoordinatorEntity, SensorEntity):
    """Base implementation of a Mobile Alerts sensor.

    Template Method Pattern: extract_reading() is called during __init__ and may be
    overridden by subclasses to implement custom data extraction logic.
    """

    coordinator: MobileAlertsCoordinator

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the sensor.

        Args:
            coordinator: Data update coordinator instance
            device: Device configuration dict with CONF_DEVICE_ID, CONF_NAME, CONF_TYPE
            device_info: Home Assistant DeviceInfo for this sensor
        """
        super().__init__(coordinator)
        self._device_id = device[CONF_DEVICE_ID]
        self._device_name = device[CONF_NAME]
        self._attr_device_info = device_info

        self._type = device.get(CONF_TYPE, "t1")
        self._device_class = None
        self._id = self._device_id + self._type
        self._attr_unique_id = self._id

        # Enable entity name translation: HA prepends device name automatically when
        # _attr_has_entity_name=True. _attr_translation_key maps to entity.sensor.{key}.name
        # in the translation files. _attr_name is the English fallback.
        # Must stay in sync with strings.json entity.sensor.* and MEASUREMENT_TYPE_MAP in sensor.py.
        self._attr_has_entity_name = True

        _type_translation_keys = {
            "t1": "temperature_t1",
            "t2": "temperature_t2",
            "t3": "temperature_t3",
            "t4": "temperature_t4",
            "h": "humidity",
            "h1": "humidity_1",
            "h2": "humidity_2",
            "h3": "humidity_3",
            "h4": "humidity_4",
            "r": "rain",
            "rf": "rain_flips",
            "ws": "wind_speed",
            "wg": "wind_gust",
            "wd": "wind_direction",
            "wd_degrees": "wind_direction_degrees",
            "ap": "pressure",
            "ppm": "air_quality",
            "w": "window",
            "battery": "battery",
            "last_seen": "last_seen",
            # Key press sensors (MA 10880 Wireless Switch)
            "kp1t": "kp1_type",
            "kp1c": "kp1_count",
            "kp2t": "kp2_type",
            "kp2c": "kp2_count",
            "kp3t": "kp3_type",
            "kp3c": "kp3_count",
            "kp4t": "kp4_type",
            "kp4c": "kp4_count",
        }
        _type_fallback_names = {
            "t1": "Temperature T1",
            "t2": "Temperature T2",
            "t3": "Temperature T3",
            "t4": "Temperature T4",
            "h": "Humidity",
            "h1": "Humidity 1",
            "h2": "Humidity 2",
            "h3": "Humidity 3",
            "h4": "Humidity 4",
            "r": "Rain",
            "rf": "Rain Counter",
            "ws": "Wind Speed",
            "wg": "Wind Gust",
            "wd": "Wind Direction",
            "wd_degrees": "Wind Direction (Degrees)",
            "ap": "Air Pressure",
            "ppm": "Air Quality",
            "w": "Window Contact",
            "battery": "Battery",
            "last_seen": "Last Seen",
            # Key press sensors (MA 10880 Wireless Switch)
            "kp1t": "Key Press 1 Type",
            "kp1c": "Key Press 1 Counter",
            "kp2t": "Key Press 2 Type",
            "kp2c": "Key Press 2 Counter",
            "kp3t": "Key Press 3 Type",
            "kp3c": "Key Press 3 Counter",
            "kp4t": "Key Press 4 Type",
            "kp4c": "Key Press 4 Counter",
        }

        self._attr_translation_key = _type_translation_keys.get(self._type)
        # IMPORTANT: _attr_name must NOT be set when translation_key is defined.
        # If _attr_name is set to any string, HA uses it directly and ignores
        # translation_key entirely. Only set _attr_name for unknown types without
        # a translation key, as a last-resort fallback.
        if self._attr_translation_key is None:
            self._attr_name = self._type.upper()

        self.extract_reading()
        self._attr_attribution = ATTRIBUTION

        _LOGGER.debug(
            "MobileAlertsSensor::init ID=%s translation_key=%s has_entity_name=%s name=%s",
            self._id,
            self._attr_translation_key,
            self._attr_has_entity_name,
            getattr(self, "_attr_name", "<UNDEFINED>"),
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.extract_reading()
        self.async_write_ha_state()

    def extract_reading(self) -> None:
        """Extract sensor value from coordinator.

        This method may be overridden by subclasses to implement custom
        extraction logic for specific sensor types (e.g., MobileAlertsWaterSensor,
        MobileAlertsLastSeenSensor, MobileAlertsWindDirectionDegreesSensor).
        """
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_native_value = None
        self._attr_available = False
        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]
        state = STATE_UNKNOWN
        available = False

        if len(self._type) == 0:
            # run through measurements to get first non date one and use this
            for measurement, value in measurement_data.items():
                if measurement in ["idx", "ts", "c"]:
                    continue
                state = value
                available = True
                break
        elif self._type in measurement_data:
            state = measurement_data[self._type]
            available = True

        self._attr_native_value = state
        self._attr_available = available

        _LOGGER.debug(
            "MobileAlertsSensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_native_value,
            self._attr_available,
        )


class MobileAlertsTemperatureSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts temperature sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the temperature sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        self.entity_description = SensorEntityDescription(
            key=SensorDeviceClass.TEMPERATURE,
            translation_key="temperature",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        if self._attr_native_value is None:
            return None
        try:
            val = float(str(self._attr_native_value))
            if val > 100 or val < -100:
                return None
            return val
        except ValueError:
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsHumiditySensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts humidity sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the humidity sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.HUMIDITY
        self._attr_native_unit_of_measurement = PERCENTAGE
        self.entity_description = SensorEntityDescription(
            key=SensorDeviceClass.HUMIDITY,
            translation_key="humidity",
            device_class=SensorDeviceClass.HUMIDITY,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        if self._attr_native_value is None:
            return None
        try:
            val = float(str(self._attr_native_value))
            if val > 100 or val < 0:
                return None
            return val
        except ValueError:
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsRainSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts rain sensor (r measurement).

    The 'r' sensor measures the total amount of rain in mm/cm/in since start of counting.
    """

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the rain sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.PRECIPITATION
        self._attr_native_unit_of_measurement = UnitOfLength.MILLIMETERS
        self.entity_description = SensorEntityDescription(
            key=SensorDeviceClass.PRECIPITATION,
            translation_key="rain",
            device_class=SensorDeviceClass.PRECIPITATION,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            return cast(float, self._attr_native_value)
        except ValueError:
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsRainFlowSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts rain flow sensor (rf measurement).

    The 'rf' sensor is a counter that increments every 0.258 mm of rain since start of counting.
    Formula: r = rf × 0.258 (where r is in mm)
    This sensor has NO unit - it's just a counter value.
    """

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the rain flow sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = None  # No device class for counter
        self._attr_native_unit_of_measurement = None  # No unit - it's just a counter
        self.entity_description = SensorEntityDescription(
            key="rain_flips",
            translation_key="rain_flips",
            device_class=None,
            state_class=SensorStateClass.TOTAL_INCREASING,  # Counter that only increases
            native_unit_of_measurement=None,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            if self._attr_native_value is None:
                return None
            # Convert to int since it's a counter
            return int(cast(int | float | str, self._attr_native_value))
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsWindSpeedSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts wind speed sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the wind speed sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.WIND_SPEED
        self._attr_native_unit_of_measurement = UnitOfSpeed.METERS_PER_SECOND
        self.entity_description = SensorEntityDescription(
            key=SensorDeviceClass.WIND_SPEED,
            translation_key="wind_speed",
            device_class=SensorDeviceClass.WIND_SPEED,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            if self._attr_native_value is None:
                return None
            # Convert string values from API to float
            return float(cast(int | float | str, self._attr_native_value))
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsWindDirectionSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts wind direction sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the wind direction sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = None  # No device class for direction
        self._attr_native_unit_of_measurement = None
        self.entity_description = SensorEntityDescription(
            key="wind_direction",
            translation_key="wind_direction",
            device_class=None,
            state_class=None,
            native_unit_of_measurement=None,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor (0-15 for compass directions)."""
        directions = [
            "N",
            "NNE",
            "NE",
            "ENE",
            "E",
            "ESE",
            "SE",
            "SSE",
            "S",
            "SSW",
            "SW",
            "WSW",
            "W",
            "WNW",
            "NW",
            "NNW",
        ]
        try:
            if self._attr_native_value is None:
                return None
            val = int(cast(int | float | str, self._attr_native_value))
            if 0 <= val <= 15:
                return directions[val]
            return None
        except (ValueError, TypeError, IndexError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsWindDirectionDegreesSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts wind direction degrees sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the wind direction degrees sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = None  # No device class for direction
        self._attr_native_unit_of_measurement = "°"
        self.entity_description = SensorEntityDescription(
            key="wind_direction_degrees",
            translation_key="wind_direction_degrees",
            device_class=None,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement="°",
        )

    def extract_reading(self) -> None:
        """Extract wind direction data from coordinator (uses 'wd' key, not 'wd_degrees')."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_native_value = None
        self._attr_available = False
        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]
        state = STATE_UNKNOWN
        available = False

        # Wind direction degrees uses the "wd" measurement key
        if "wd" in measurement_data:
            state = measurement_data["wd"]
            available = True

        self._attr_native_value = state
        self._attr_available = available

        _LOGGER.debug(
            "MobileAlertsWindDirectionDegreesSensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_native_value,
            self._attr_available,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor in degrees (0-337.5)."""
        try:
            if self._attr_native_value is None:
                return None
            val = int(cast(int | float | str, self._attr_native_value))
            if 0 <= val <= 15:
                # Calculate degrees: wd * 22.5
                return round(val * 22.5, 1)
            return None
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsWindGustSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts wind gust sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the wind gust sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.WIND_SPEED
        self._attr_native_unit_of_measurement = UnitOfSpeed.METERS_PER_SECOND
        self.entity_description = SensorEntityDescription(
            key="wind_gust",
            translation_key="wind_gust",
            device_class=SensorDeviceClass.WIND_SPEED,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            if self._attr_native_value is None:
                return None
            # Convert string values from API to float
            return float(cast(int | float | str, self._attr_native_value))
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsPressureSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts air pressure sensor (ap measurement).

    The API reports air pressure in hPa (e.g. MA 10238).
    """

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the air pressure sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.ATMOSPHERIC_PRESSURE
        self._attr_native_unit_of_measurement = UnitOfPressure.HPA
        self.entity_description = SensorEntityDescription(
            key="pressure",
            translation_key="pressure",
            device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.HPA,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            if self._attr_native_value is None:
                return None
            # Convert string values from API to float
            return float(cast(int | float | str, self._attr_native_value))
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsCO2Sensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts CO2 / air quality sensor (ppm measurement).

    The API reports the CO2 concentration in ppm (e.g. MA 10402).
    """

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the CO2 sensor."""
        super().__init__(coordinator, device=device, device_info=device_info)
        self._device_class = SensorDeviceClass.CO2
        self._attr_native_unit_of_measurement = PARTS_PER_MILLION
        self.entity_description = SensorEntityDescription(
            key="air_quality",
            translation_key="air_quality",
            device_class=SensorDeviceClass.CO2,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PARTS_PER_MILLION,
        )

    @property
    def native_value(self) -> StateType:
        """Return the value reported by the sensor."""
        try:
            if self._attr_native_value is None:
                return None
            # Convert string values from API to float
            return float(cast(int | float | str, self._attr_native_value))
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid value for entity %s: %s",
                self.entity_id,
                self._attr_native_value,
            )
            return None


class MobileAlertsBatterySensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts battery sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the battery sensor."""
        # Create a copy of device config with type for battery
        # Don't modify the name - the base class will add the type label
        battery_device = device.copy()
        battery_device[CONF_TYPE] = "battery"

        super().__init__(coordinator, device=battery_device, device_info=device_info)
        # Override unique_id to include sensor type to avoid conflicts
        self._attr_unique_id = f"{device[CONF_DEVICE_ID]}_battery"
        # Use generic sensor without device class for string values
        self._device_class = None
        self._attr_native_unit_of_measurement = None
        # Set battery icon manually since we can't use device_class=BATTERY with string values
        self._attr_icon = "mdi:battery"
        self.entity_description = SensorEntityDescription(
            key="battery_status",
            device_class=None,  # No device class for string-based status
            state_class=None,  # String values don't have state class
            native_unit_of_measurement=None,
            icon="mdi:battery",
        )

    def extract_reading(self) -> None:
        """Extract battery status from coordinator."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_native_value = None
        self._attr_available = False
        self._attr_icon = "mdi:battery"

        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data.get("measurement")
        if not isinstance(measurement_data, dict):
            measurement_data = {}

        # The API exposes lowbattery at device level and "lb" inside the
        # measurement payload. Keep measurement.lowbattery as legacy fallback.
        candidates: list[Any] = []
        if "lowbattery" in data:
            candidates.append(data["lowbattery"])
        if "lb" in measurement_data:
            candidates.append(measurement_data["lb"])
        if "lowbattery" in measurement_data:
            candidates.append(measurement_data["lowbattery"])

        low_battery: bool | None = None
        for candidate in candidates:
            low_battery = _parse_low_battery(candidate)
            if low_battery is not None:
                break

        self._attr_available = True
        if low_battery is None:
            # Missing or malformed battery information must not be reported as OK.
            self._attr_native_value = None
            self._attr_icon = "mdi:battery-unknown"
        elif low_battery:
            self._attr_native_value = "Low"
            self._attr_icon = "mdi:battery-low"
        else:
            self._attr_native_value = "OK"
            self._attr_icon = "mdi:battery"

        _LOGGER.debug(
            "MobileAlertsBatterySensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_native_value,
            self._attr_available,
        )


class MobileAlertsLastSeenSensor(MobileAlertsSensor):
    """Implementation of a Mobile Alerts last seen sensor."""

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the last seen sensor."""
        # Create a copy of device config with type for last seen
        # Don't modify the name - the base class will add the type label
        last_seen_device = device.copy()
        last_seen_device[CONF_TYPE] = "last_seen"

        super().__init__(coordinator, device=last_seen_device, device_info=device_info)
        # Override unique_id to include sensor type to avoid conflicts
        self._attr_unique_id = f"{device[CONF_DEVICE_ID]}_last_seen"
        self._device_class = SensorDeviceClass.TIMESTAMP
        self.entity_description = SensorEntityDescription(
            key=SensorDeviceClass.TIMESTAMP,
            translation_key="last_seen",
            device_class=SensorDeviceClass.TIMESTAMP,
            state_class=None,  # Timestamps don't have state class
        )

    def extract_reading(self) -> None:
        """Extract last seen timestamp from coordinator."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_native_value = None
        self._attr_available = False

        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]

        # Prefer 'c' (time received by the server) over 'ts' (measurement timestamp).
        # Some devices (e.g. MA10870) do not send 'c', so fall back to 'ts'.
        if "c" in measurement_data:
            timestamp_value = measurement_data.get("c")
        else:
            timestamp_value = measurement_data.get("ts")
        if timestamp_value is not None:
            try:
                # Convert timestamp to datetime object with timezone
                if isinstance(timestamp_value, (int, float)):
                    # Unix timestamp - add UTC timezone
                    self._attr_native_value = datetime.fromtimestamp(
                        timestamp_value, tz=timezone.utc
                    )
                elif isinstance(timestamp_value, str):
                    # ISO string or other format
                    try:
                        # Try parsing as ISO format first
                        dt = datetime.fromisoformat(timestamp_value)
                        # If no timezone info, assume UTC
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        self._attr_native_value = dt
                    except ValueError:
                        # Try parsing as unix timestamp string
                        unix_ts = float(timestamp_value)
                        self._attr_native_value = datetime.fromtimestamp(
                            unix_ts, tz=timezone.utc
                        )

                self._attr_available = True

            except (ValueError, TypeError, OSError) as e:
                _LOGGER.warning(
                    "Could not parse last seen timestamp %s: %s",
                    timestamp_value,
                    e,
                )
                self._attr_native_value = None
                self._attr_available = False

        _LOGGER.debug(
            "MobileAlertsLastSeenSensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_native_value,
            self._attr_available,
        )


class MobileAlertsLastApiUpdateSensor(CoordinatorEntity, SensorEntity):
    """Diagnostic sensor for the last successful Mobile Alerts API update."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "last_api_update"
    _attr_attribution = ATTRIBUTION

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the last successful API update sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{device[CONF_DEVICE_ID]}_last_api_update"
        self._attr_device_info = device_info
        self.extract_reading()

    @property
    def available(self) -> bool:
        """Remain available so the last successful update stays visible.

        The default CoordinatorEntity availability follows the last refresh
        result. This diagnostic sensor should keep showing the last successful
        timestamp even while refreshes are failing.
        """
        return True

    def extract_reading(self) -> None:
        """Read the last successful API request timestamp from the API client."""
        api = getattr(self.coordinator, "api", None)
        timestamp = getattr(api, "last_successful_request", None)
        self._attr_native_value = timestamp if isinstance(timestamp, datetime) else None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.extract_reading()
        self.async_write_ha_state()


class MobileAlertsWaterSensor(CoordinatorEntity, BinarySensorEntity):
    """Implementation of a Mobile Alerts water/contact sensor."""

    coordinator: MobileAlertsCoordinator

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the water/contact sensor."""
        super().__init__(coordinator)
        self._device_class = None
        self._type = device.get(CONF_TYPE, "w")

        _LOGGER.debug(
            "MobileAlertsWaterSensor::init - device config: %s",
            device,
        )

        # Use MOISTURE for water detection, but generic for window contact
        # "w" key is used for both - we'll let the device type determine behavior
        self._attr_device_class = BinarySensorDeviceClass.MOISTURE
        self._device_id = device[CONF_DEVICE_ID]
        self._device_name = device[CONF_NAME]
        self._attr_device_info = device_info
        self._id = self._device_id + self._type
        self._attr_unique_id = self._id

        self._attr_has_entity_name = True
        self._attr_translation_key = "water"
        # Do NOT set _attr_name — leaving it UNDEFINED lets HA use translation_key

        self.extract_reading()
        self._attr_attribution = ATTRIBUTION

        _LOGGER.debug(
            "MobileAlertsWaterSensor::init ID=%s translation_key=%s has_entity_name=%s",
            self._id,
            self._attr_translation_key,
            self._attr_has_entity_name,
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.extract_reading()
        self.async_write_ha_state()

    def extract_reading(self) -> None:
        """Extract reading from coordinator."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_available = False
        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]
        state = STATE_UNKNOWN
        available = False

        # Map sensor type to measurement key
        # "water" is a sensor type override, but the actual measurement key is "t2"
        measurement_key = "t2" if self._type == "water" else self._type

        if len(self._type) == 0:
            # run through measurements to get first non date one and use this
            for measurement, value in measurement_data.items():
                if measurement in ["idx", "ts", "c"]:
                    continue
                state = value
                available = True
                break
        elif measurement_key in measurement_data:
            state = measurement_data[measurement_key]
            available = True

        # Convert state to on/off
        # Handles both Boolean (True/False) and int (0/1) formats
        if state is not None and state != STATE_UNKNOWN:
            try:
                if isinstance(state, bool):
                    # Boolean format (True = on/wet/open, False = off/dry/closed)
                    self._attr_is_on = state
                else:
                    # Int format (1 = on/wet/open, 0 = off/dry/closed)
                    self._attr_is_on = int(state) == 1
                self._attr_available = available
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "Invalid water/contact sensor value for %s: %s (type: %s)",
                    getattr(self, "_attr_name", self._id),
                    state,
                    type(state).__name__,
                )
                self._attr_is_on = False
                self._attr_available = False
        else:
            self._attr_is_on = False
            self._attr_available = False

        _LOGGER.debug(
            "MobileAlertsWaterSensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_is_on,
            self._attr_available,
        )


class MobileAlertsACPowerSensor(CoordinatorEntity, BinarySensorEntity):
    """Implementation of a Mobile Alerts AC mains power sensor (MA10870).

    Monitors whether AC mains power is present on the plug.
    The API uses measurement key t2 with inverted logic:
    t2=0 means AC is ON (power present), t2=1 means AC is OFF (power absent).
    """

    coordinator: MobileAlertsCoordinator

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the AC power sensor."""
        super().__init__(coordinator)
        self._device_class = None
        self._type = device.get(CONF_TYPE, "ac_power")

        self._attr_device_class = BinarySensorDeviceClass.POWER
        self._device_id = device[CONF_DEVICE_ID]
        self._device_name = device[CONF_NAME]
        self._attr_device_info = device_info
        self._id = self._device_id + self._type
        self._attr_unique_id = self._id

        self._attr_has_entity_name = True
        self._attr_translation_key = "ac_power"
        # Do NOT set _attr_name — leaving it UNDEFINED lets HA use translation_key

        self.extract_reading()
        self._attr_attribution = ATTRIBUTION

        _LOGGER.debug(
            "MobileAlertsACPowerSensor::init ID=%s translation_key=%s has_entity_name=%s",
            self._id,
            self._attr_translation_key,
            self._attr_has_entity_name,
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.extract_reading()
        self.async_write_ha_state()

    def extract_reading(self) -> None:
        """Extract AC power state from coordinator."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_available = False
        self._attr_is_on = False
        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]
        state = STATE_UNKNOWN
        available = False

        # "ac_power" is a sensor type override; the actual measurement key in the API is "t2"
        measurement_key = "t2" if self._type == "ac_power" else self._type

        if measurement_key in measurement_data:
            state = measurement_data[measurement_key]
            available = True

        # Inverted logic: t2=0 means AC ON (power present), t2=1 means AC OFF
        if state is not None and state != STATE_UNKNOWN:
            try:
                if isinstance(state, bool):
                    # Boolean False = AC ON, True = AC OFF → invert
                    self._attr_is_on = not state
                else:
                    # Int 0 = AC ON, 1 = AC OFF → is_on when t2 == 0
                    self._attr_is_on = int(state) == 0
                self._attr_available = available
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "Invalid AC power sensor value for %s: %s (type: %s)",
                    getattr(self, "_attr_name", self._id),
                    state,
                    type(state).__name__,
                )
                self._attr_is_on = False
                self._attr_available = False
        else:
            self._attr_is_on = False
            self._attr_available = False

        _LOGGER.debug(
            "MobileAlertsACPowerSensor::extract_reading %s is_on=%s available=%s",
            getattr(self, "_attr_name", self._id),
            self._attr_is_on,
            self._attr_available,
        )


class MobileAlertsContactSensor(CoordinatorEntity, BinarySensorEntity):
    """Implementation of a Mobile Alerts contact sensor (window/door).

    Contact sensors report True/False for open/closed state.
    Examples: MA10800 Wireless Contact Sensor
    """

    coordinator: MobileAlertsCoordinator

    def __init__(
        self,
        coordinator: MobileAlertsCoordinator,
        device: dict[str, str],
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the contact sensor."""
        super().__init__(coordinator)
        self._device_class = None
        # Contact sensor uses 'w' measurement key
        self._type = device.get(CONF_TYPE, "w")
        self._attr_device_class = BinarySensorDeviceClass.OPENING
        self._device_id = device[CONF_DEVICE_ID]
        self._device_name = device[CONF_NAME]
        self._attr_has_entity_name = True
        self._attr_translation_key = "contact"
        # Do NOT set _attr_name — leaving it UNDEFINED lets HA use translation_key
        self._attr_device_info = device_info
        self._id = self._device_id + self._type
        self._attr_unique_id = self._id
        self.extract_reading()
        self._attr_attribution = ATTRIBUTION

        _LOGGER.debug(
            "MobileAlertsContactSensor::init ID %s, type=%s", self._id, self._type
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.extract_reading()
        self.async_write_ha_state()

    def extract_reading(self) -> None:
        """Extract contact state from coordinator."""
        data = self.coordinator.get_reading(self._device_id)
        self._attr_extra_state_attributes = _build_state_attributes(
            self.coordinator, self._device_id, data
        )
        self._attr_available = False
        if data is None:
            return
        if "measurement" not in data:
            return

        measurement_data = data["measurement"]
        state = STATE_UNKNOWN
        available = False

        if len(self._type) == 0:
            # run through measurements to get first non-date one
            for measurement, value in measurement_data.items():
                if measurement in ["idx", "ts", "c"]:
                    continue
                state = value
                available = True
                break
        elif self._type in measurement_data:
            state = measurement_data[self._type]
            available = True

        # Convert state to on/off
        # Contact sensors: True/False (API) or 1/0 (legacy format)
        # True/1 = Open, False/0 = Closed
        if state is not None and state != STATE_UNKNOWN:
            try:
                if isinstance(state, bool):
                    # Boolean format from API (True = open, False = closed)
                    self._attr_is_on = state
                else:
                    # Int format (1 = open, 0 = closed)
                    self._attr_is_on = int(state) == 1
                self._attr_available = available
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "Invalid contact sensor value for %s: %s (type: %s)",
                    getattr(self, "_attr_name", self._id),
                    state,
                    type(state).__name__,
                )
                self._attr_is_on = False
                self._attr_available = False
        else:
            self._attr_is_on = False
            self._attr_available = False

        _LOGGER.debug(
            "MobileAlertsContactSensor::extract_reading %s %s:%s",
            getattr(self, "_attr_name", self._id),
            self._attr_is_on,
            self._attr_available,
        )
