"""Tests for Mobile Alerts sensor entities."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    CONF_DEVICE_ID,
    CONF_NAME,
    CONF_TYPE,
    PERCENTAGE,
    EntityCategory,
    UnitOfPressure,
)
from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import DOMAIN
from custom_components.mobile_alerts.coordinator import MobileAlertsCoordinator
from custom_components.mobile_alerts.sensor import (
    MEASUREMENT_TYPE_MAP,
    MobileAlertsBatterySensor,
    MobileAlertsHumiditySensor,
    MobileAlertsLastApiUpdateSensor,
    MobileAlertsLastSeenSensor,
    MobileAlertsTemperatureSensor,
)
from custom_components.mobile_alerts.sensor_classes import (
    MobileAlertsACPowerSensor,
    MobileAlertsCO2Sensor,
    MobileAlertsPressureSensor,
)


@pytest.fixture
def mock_coordinator():
    """Create a mock coordinator for testing."""
    mock_coord = MagicMock(spec=MobileAlertsCoordinator)
    mock_coord.get_reading = MagicMock()
    return mock_coord


@pytest.fixture
def sample_device():
    """Create a sample device configuration."""
    return {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "Test Device", CONF_TYPE: "t1"}


@pytest.fixture
def sample_device_info():
    """Create sample device info."""
    return DeviceInfo(
        identifiers={(DOMAIN, "A1B2C3D4E5F6")},
        name="Test Device",
        manufacturer="Mobile Alerts",
        model="Mobile Alerts Sensor",
        serial_number="A1B2C3D4E5F6",
    )


@pytest.mark.asyncio
async def test_temperature_sensor_initialization(
    mock_coordinator, sample_device, sample_device_info
):
    """Test temperature sensor initialization."""
    sensor = MobileAlertsTemperatureSensor(
        mock_coordinator, sample_device, sample_device_info
    )

    assert sensor._device_id == "A1B2C3D4E5F6"
    assert (
        not hasattr(sensor, "_attr_name") or sensor._attr_name is None
    )  # UNDEFINED when translation_key is set
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "temperature_t1"
    assert sensor._type == "t1"
    assert sensor._device_class == SensorDeviceClass.TEMPERATURE
    assert sensor._attr_unique_id == "A1B2C3D4E5F6t1"
    assert sensor._attr_device_info == sample_device_info


@pytest.mark.asyncio
async def test_humidity_sensor_initialization(
    mock_coordinator, sample_device, sample_device_info
):
    """Test humidity sensor initialization."""
    humidity_device = sample_device.copy()
    humidity_device[CONF_TYPE] = "h"

    sensor = MobileAlertsHumiditySensor(
        mock_coordinator, humidity_device, sample_device_info
    )

    assert sensor._device_id == "A1B2C3D4E5F6"
    assert not hasattr(sensor, "_attr_name") or sensor._attr_name is None
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "humidity"
    assert sensor._type == "h"
    assert sensor._device_class == SensorDeviceClass.HUMIDITY
    assert sensor._attr_native_unit_of_measurement == PERCENTAGE


@pytest.mark.asyncio
async def test_battery_sensor_initialization(
    mock_coordinator, sample_device, sample_device_info
):
    """Test battery sensor initialization."""
    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )

    assert sensor._device_id == "A1B2C3D4E5F6"
    assert not hasattr(sensor, "_attr_name") or sensor._attr_name is None
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "battery"
    assert sensor._type == "battery"
    assert sensor._device_class is None  # Generic sensor for string values
    assert sensor._attr_native_unit_of_measurement is None  # String-based, no unit
    assert sensor._attr_unique_id == "A1B2C3D4E5F6_battery"


@pytest.mark.asyncio
async def test_last_seen_sensor_initialization(
    mock_coordinator, sample_device, sample_device_info
):
    """Test last seen sensor initialization."""
    sensor = MobileAlertsLastSeenSensor(
        mock_coordinator, sample_device, sample_device_info
    )

    assert sensor._device_id == "A1B2C3D4E5F6"
    assert not hasattr(sensor, "_attr_name") or sensor._attr_name is None
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "last_seen"
    assert sensor._type == "last_seen"
    assert sensor._device_class == SensorDeviceClass.TIMESTAMP
    assert sensor._attr_unique_id == "A1B2C3D4E5F6_last_seen"


@pytest.mark.asyncio
async def test_last_api_update_sensor_initialization(
    mock_coordinator, sample_device, sample_device_info
):
    """Test last successful API update diagnostic sensor initialization."""
    timestamp = datetime(2027, 1, 1, 18, 30, tzinfo=timezone.utc)
    mock_coordinator.api.last_successful_request = timestamp

    sensor = MobileAlertsLastApiUpdateSensor(
        mock_coordinator, sample_device, sample_device_info
    )

    assert sensor._attr_unique_id == "A1B2C3D4E5F6_last_api_update"
    assert sensor._attr_translation_key == "last_api_update"
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_device_class == SensorDeviceClass.TIMESTAMP
    assert sensor._attr_entity_category == EntityCategory.DIAGNOSTIC
    assert sensor._attr_device_info == sample_device_info
    assert sensor.native_value == timestamp
    assert sensor.available is True


@pytest.mark.asyncio
async def test_last_api_update_sensor_stays_available_on_failure(
    mock_coordinator, sample_device, sample_device_info
):
    """The diagnostic timestamp stays visible while coordinator refreshes fail."""
    timestamp = datetime(2027, 1, 1, 18, 30, tzinfo=timezone.utc)
    mock_coordinator.api.last_successful_request = timestamp
    mock_coordinator.last_update_success = False

    sensor = MobileAlertsLastApiUpdateSensor(
        mock_coordinator, sample_device, sample_device_info
    )

    assert sensor.available is True
    assert sensor.native_value == timestamp

    mock_coordinator.api.last_successful_request = None
    sensor.extract_reading()

    assert sensor.available is True
    assert sensor.native_value is None


@pytest.mark.asyncio
async def test_battery_sensor_extract_reading(
    mock_coordinator, sample_device, sample_device_info
):
    """Test battery sensor data extraction."""
    # Mock API response with battery data
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {
            "ts": 1699000000,
            "t1": 23.5,
            "lowbattery": False,  # Battery OK
            "idx": 123,
        },
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "OK"
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_battery_sensor_extract_reading_normalized(
    mock_coordinator, sample_device, sample_device_info
):
    """Test battery sensor data extraction with low battery."""
    # Mock API response with low battery status
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {
            "ts": 1699000000,
            "t1": 23.5,
            "lowbattery": True,  # Low battery
            "idx": 123,
        },
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "Low"
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_battery_sensor_no_lowbattery_field(
    mock_coordinator, sample_device, sample_device_info
):
    """Test battery sensor when no lowbattery field is present."""
    # Mock API response without lowbattery field
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {
            "ts": 1699000000,
            "t1": 23.5,
            "idx": 123,
            # No lowbattery field
        },
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    # Missing battery information must not be reported as OK
    assert sensor._attr_native_value is None
    assert sensor._attr_available
    assert sensor._attr_icon == "mdi:battery-unknown"


@pytest.mark.asyncio
async def test_battery_sensor_device_level_lowbattery(
    mock_coordinator, sample_device, sample_device_info
):
    """Root-level lowbattery flag and measurement.lb are supported (#60)."""
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "lowbattery": True,
        "measurement": {"lb": True, "ts": 1699000000, "t1": 16.5},
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "Low"
    assert sensor._attr_icon == "mdi:battery-low"
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_battery_sensor_measurement_lb(
    mock_coordinator, sample_device, sample_device_info
):
    """measurement.lb is used when root lowbattery is absent (#60)."""
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"lb": True, "ts": 1699000000, "t1": 16.5},
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "Low"
    assert sensor._attr_icon == "mdi:battery-low"


@pytest.mark.asyncio
async def test_battery_sensor_explicit_false_is_ok(
    mock_coordinator, sample_device, sample_device_info
):
    """Explicit false from root or measurement.lb reports OK."""
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "lowbattery": False,
        "measurement": {"lb": False, "ts": 1699000000, "t1": 16.5},
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "OK"
    assert sensor._attr_icon == "mdi:battery"


@pytest.mark.asyncio
async def test_battery_sensor_malformed_value_is_unknown(
    mock_coordinator, sample_device, sample_device_info
):
    """Malformed battery values report unknown instead of OK."""
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"lb": "maybe", "ts": 1699000000, "t1": 16.5},
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value is None
    assert sensor._attr_icon == "mdi:battery-unknown"
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_battery_sensor_icon_logic(
    mock_coordinator, sample_device, sample_device_info
):
    """Test battery sensor icon changes based on status."""
    # Test Low battery
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"ts": 1699000000, "t1": 23.5, "lowbattery": True, "idx": 123},
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value == "Low"
    assert sensor._attr_icon == "mdi:battery-low"

    # Test OK battery
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"ts": 1699000000, "t1": 23.5, "lowbattery": False, "idx": 123},
    }

    sensor.extract_reading()

    assert sensor._attr_native_value == "OK"
    assert sensor._attr_icon == "mdi:battery"


@pytest.mark.asyncio
async def test_last_seen_sensor_extract_reading(
    mock_coordinator, sample_device, sample_device_info
):
    """Test last seen sensor data extraction."""
    # Mock API response with timestamp data
    test_timestamp = 1699000000
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {
            "ts": 1699000000,
            "t1": 23.5,
            "c": test_timestamp,  # Last seen timestamp
            "idx": 123,
        },
    }

    sensor = MobileAlertsLastSeenSensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert isinstance(sensor._attr_native_value, datetime)
    assert sensor._attr_native_value == datetime.fromtimestamp(
        test_timestamp, tz=timezone.utc
    )
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_last_seen_sensor_fallback_to_ts(
    mock_coordinator, sample_device, sample_device_info
):
    """Test last seen sensor falls back to 'ts' when 'c' is absent (e.g. MA10870)."""
    test_timestamp = 1772833234
    mock_coordinator.get_reading.return_value = {
        "deviceid": "173A4E25385D",
        "measurement": {
            "ts": test_timestamp,
            "t1": 17.5,
            "t2": 0.0,
            # No 'c' field - MA10870 behaviour
        },
    }

    sensor = MobileAlertsLastSeenSensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert isinstance(sensor._attr_native_value, datetime)
    assert sensor._attr_native_value == datetime.fromtimestamp(
        test_timestamp, tz=timezone.utc
    )
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_sensor_no_data(mock_coordinator, sample_device, sample_device_info):
    """Test sensor behavior when no data is available."""
    mock_coordinator.get_reading.return_value = None

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value is None
    assert not sensor._attr_available


@pytest.mark.asyncio
async def test_sensor_no_measurement_data(
    mock_coordinator, sample_device, sample_device_info
):
    """Test sensor behavior when measurement data is missing."""
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        # No "measurement" key
    }

    sensor = MobileAlertsBatterySensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_native_value is None
    assert not sensor._attr_available


@pytest.mark.asyncio
async def test_mobile_alerts_api_initialization():
    """Test MobileAlertsApi initialization."""
    api = MobileAlertsApi("123456")

    assert api._phone_id == "123456"
    assert len(api._device_ids) == 0

    # Register devices (directly, for unit test)
    if "ABC123" not in api._device_ids:
        api._device_ids.append("ABC123")
    if "DEF456" not in api._device_ids:
        api._device_ids.append("DEF456")

    assert len(api._device_ids) == 2
    assert "ABC123" in api._device_ids
    assert "DEF456" in api._device_ids


@pytest.mark.asyncio
async def test_temperature_sensor_value_validation(sample_device_info):
    """Test temperature sensor value validation."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"t1": 23.5, "ts": 1699000000},
    }

    sensor = MobileAlertsTemperatureSensor(
        mock_coordinator,
        {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "Test Temp", CONF_TYPE: "t1"},
        sample_device_info,
    )

    sensor.extract_reading()

    # Test native_value property validation
    assert sensor.native_value == 23.5

    # Test extreme values
    sensor._attr_native_value = 150  # Too high
    assert sensor.native_value is None

    sensor._attr_native_value = -150  # Too low
    assert sensor.native_value is None


@pytest.mark.asyncio
async def test_humidity_sensor_value_validation(sample_device_info):
    """Test humidity sensor value validation."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"h": 65.5, "ts": 1699000000},
    }

    sensor = MobileAlertsHumiditySensor(
        mock_coordinator,
        {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "Test Humidity", CONF_TYPE: "h"},
        sample_device_info,
    )

    sensor.extract_reading()

    # Test native_value property validation
    assert sensor.native_value == 65.5

    # Test extreme values
    sensor._attr_native_value = 150  # Too high
    assert sensor.native_value is None

    sensor._attr_native_value = -10  # Too low
    assert sensor.native_value is None


@pytest.mark.asyncio
async def test_ac_power_sensor_initialization(mock_coordinator, sample_device_info):
    """Test AC power sensor (MA10870) initialization."""
    device = {
        CONF_DEVICE_ID: "173A4E25ABCD",
        CONF_NAME: "Voltage Monitor",
        CONF_TYPE: "ac_power",
    }

    from homeassistant.components.binary_sensor import BinarySensorDeviceClass

    sensor = MobileAlertsACPowerSensor(mock_coordinator, device, sample_device_info)

    assert sensor._device_id == "173A4E25ABCD"
    assert not hasattr(sensor, "_attr_name") or sensor._attr_name is None
    assert sensor._attr_has_entity_name is True
    assert sensor._attr_translation_key == "ac_power"
    assert sensor._type == "ac_power"
    assert sensor._attr_device_class == BinarySensorDeviceClass.POWER
    assert sensor._attr_unique_id == "173A4E25ABCDac_power"


@pytest.mark.asyncio
async def test_ac_power_sensor_ac_on(sample_device_info):
    """Test AC power sensor when AC is ON (t2=0)."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "173A4E25ABCD",
        "measurement": {"t1": 15.9, "t2": 0.0, "ts": 1772004382},
    }

    device = {
        CONF_DEVICE_ID: "173A4E25ABCD",
        CONF_NAME: "Voltage Monitor",
        CONF_TYPE: "ac_power",
    }
    sensor = MobileAlertsACPowerSensor(mock_coordinator, device, sample_device_info)
    sensor.extract_reading()

    assert sensor._attr_is_on is True  # t2=0 → AC is ON (power present)
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_ac_power_sensor_ac_off(sample_device_info):
    """Test AC power sensor when AC is OFF (t2=1)."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "173A4E25ABCD",
        "measurement": {"t1": 65295, "t2": 1, "ts": 1772225691},
    }

    device = {
        CONF_DEVICE_ID: "173A4E25ABCD",
        CONF_NAME: "Voltage Monitor",
        CONF_TYPE: "ac_power",
    }
    sensor = MobileAlertsACPowerSensor(mock_coordinator, device, sample_device_info)
    sensor.extract_reading()

    assert sensor._attr_is_on is False  # t2=1 → AC is OFF (power absent)
    assert sensor._attr_available


@pytest.mark.asyncio
async def test_ac_power_sensor_no_data(sample_device_info):
    """Test AC power sensor behavior when no data available."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = None

    device = {
        CONF_DEVICE_ID: "173A4E25ABCD",
        CONF_NAME: "Voltage Monitor",
        CONF_TYPE: "ac_power",
    }
    sensor = MobileAlertsACPowerSensor(mock_coordinator, device, sample_device_info)
    sensor.extract_reading()

    assert sensor._attr_is_on is False
    assert not sensor._attr_available


def test_pressure_and_co2_types_use_dedicated_classes():
    """Test ap and ppm are mapped to classes that define units."""
    assert MEASUREMENT_TYPE_MAP["ap"] is MobileAlertsPressureSensor
    assert MEASUREMENT_TYPE_MAP["ppm"] is MobileAlertsCO2Sensor


@pytest.mark.asyncio
async def test_pressure_sensor_initialization(sample_device_info):
    """Test air pressure sensor reports hPa with the pressure device class."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"t1": 21.0, "h": 50, "ap": 1019.8, "ts": 1699000000},
    }

    sensor = MobileAlertsPressureSensor(
        mock_coordinator,
        {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "Barometer", CONF_TYPE: "ap"},
        sample_device_info,
    )

    assert sensor._attr_translation_key == "pressure"
    assert sensor._attr_unique_id == "A1B2C3D4E5F6ap"
    assert sensor.device_class == SensorDeviceClass.ATMOSPHERIC_PRESSURE
    assert sensor.state_class == SensorStateClass.MEASUREMENT
    assert sensor.native_unit_of_measurement == UnitOfPressure.HPA
    assert sensor.native_value == 1019.8
    assert sensor._attr_available is True


@pytest.mark.asyncio
async def test_pressure_sensor_value_conversion(sample_device_info):
    """Test air pressure sensor converts strings and rejects invalid values."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = None

    sensor = MobileAlertsPressureSensor(
        mock_coordinator,
        {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "Barometer", CONF_TYPE: "ap"},
        sample_device_info,
    )
    assert sensor.native_value is None

    sensor._attr_native_value = "1013.25"
    assert sensor.native_value == 1013.25

    sensor._attr_native_value = "invalid"
    assert sensor.native_value is None


@pytest.mark.asyncio
async def test_co2_sensor_initialization(sample_device_info):
    """Test CO2 sensor reports ppm with the CO2 device class."""
    mock_coordinator = MagicMock()
    mock_coordinator.get_reading.return_value = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"t1": 21.0, "t2": 20.4, "h": 50, "ppm": 750, "ts": 1699000000},
    }

    sensor = MobileAlertsCO2Sensor(
        mock_coordinator,
        {CONF_DEVICE_ID: "A1B2C3D4E5F6", CONF_NAME: "CO2 Monitor", CONF_TYPE: "ppm"},
        sample_device_info,
    )

    assert sensor._attr_translation_key == "air_quality"
    assert sensor._attr_unique_id == "A1B2C3D4E5F6ppm"
    assert sensor.device_class == SensorDeviceClass.CO2
    assert sensor.state_class == SensorStateClass.MEASUREMENT
    assert sensor.native_unit_of_measurement == "ppm"
    assert sensor.native_value == 750.0
    assert sensor._attr_available is True

    sensor._attr_native_value = "not a number"
    assert sensor.native_value is None


@pytest.mark.asyncio
async def test_sensor_marks_retained_reading_as_stale(
    mock_coordinator, sample_device, sample_device_info
):
    """Entities expose whether their reading is retained/stale (#62)."""
    sample_reading = {
        "deviceid": "A1B2C3D4E5F6",
        "measurement": {"t1": 21.0, "ts": 1699000000},
    }
    mock_coordinator.get_reading.return_value = sample_reading
    mock_coordinator.is_stale.return_value = True

    sensor = MobileAlertsTemperatureSensor(
        mock_coordinator, sample_device, sample_device_info
    )
    sensor.extract_reading()

    assert sensor._attr_extra_state_attributes["data_stale"] is True
    assert "data_stale" not in sample_reading

    mock_coordinator.is_stale.return_value = False
    sensor.extract_reading()
    assert sensor._attr_extra_state_attributes["data_stale"] is False
