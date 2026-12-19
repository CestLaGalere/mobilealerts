"""Tests for Mobile Alerts config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME

from custom_components.mobile_alerts.config_flow import MobileAlertsConfigFlow

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""
    yield


@pytest.mark.asyncio
async def test_config_flow_user_step_invalid_device_id(hass):
    """Test config flow with invalid device ID format."""
    flow = MobileAlertsConfigFlow()
    flow.hass = hass

    user_input = {
        CONF_DEVICE_ID: "123",
        CONF_NAME: "Test Device",
    }

    result = await flow.async_step_user(user_input)

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    assert "errors" in result
    assert result["errors"]["base"] == "invalid_device_id_format"


@pytest.mark.asyncio
async def test_config_flow_user_step_api_error(hass):
    """Test config flow when API call fails."""
    flow = MobileAlertsConfigFlow()
    flow.hass = hass

    with patch(
        "custom_components.mobile_alerts.config_flow.MobileAlertsApi"
    ) as mock_api_class:
        from custom_components.mobile_alerts.api import ApiError

        mock_api = AsyncMock()
        mock_api_class.return_value = mock_api
        # register_device now does the fetch internally
        mock_api.register_device = AsyncMock(side_effect=ApiError("API Error"))

        user_input = {
            CONF_DEVICE_ID: "0B002FA7C3D3",
            CONF_NAME: "Test Device",
        }

        result = await flow.async_step_user(user_input)

        assert result["type"] == "form"
        assert result["step_id"] == "user"
        assert "errors" in result
        assert result["errors"]["base"] == "api_error"


@pytest.mark.asyncio
async def test_config_flow_user_step_stores_pending_seed(hass):
    """Successful validation stores fetched data as a pending setup seed."""
    from custom_components.mobile_alerts.const import DOMAIN

    device_data = {
        "deviceid": "0B002FA7C3D3",
        "lowbattery": False,
        "measurement": {"t1": 20.5},
    }

    with (
        patch(
            "custom_components.mobile_alerts.config_flow.MobileAlertsApi"
        ) as mock_api_class,
        patch(
            "custom_components.mobile_alerts.config_flow.find_all_matching_models",
            return_value=[
                (
                    "MA10100",
                    {
                        "name": "MA 10100",
                        "display_name": "Wireless Thermometer",
                    },
                )
            ],
        ),
    ):
        mock_api = MagicMock()
        mock_api_class.return_value = mock_api
        mock_api.register_device = AsyncMock()
        mock_api.get_reading.return_value = device_data

        init_result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            init_result["flow_id"],
            {
                CONF_DEVICE_ID: "0b002fa7c3d3",
                CONF_NAME: "Test Device",
            },
        )

    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data[CONF_DEVICE_ID] == "0B002FA7C3D3"
    assert hass.data[DOMAIN]["pending_seeds"] == {}
    assert hass.states.get("sensor.test_device_temperature_t1").state == "20.5"
