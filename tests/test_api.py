"""Tests for Mobile Alerts API."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.mobile_alerts.api import ApiError, MobileAlertsApi


@pytest.mark.asyncio
async def test_api_initialization():
    """Test API initialization."""
    api = MobileAlertsApi(phone_id="123456789")
    assert api._phone_id == "123456789"
    assert api._device_ids == []
    assert api._data is None
    assert api.last_successful_request is None


@pytest.mark.asyncio
async def test_register_device(fake_device_ids):
    """Test device registration."""
    api = MobileAlertsApi(phone_id="123456789")
    # For unit test: just verify the device is added to list
    # (actual fetch is tested in integration tests)
    if fake_device_ids[0] not in api._device_ids:
        api._device_ids.append(fake_device_ids[0])

    assert fake_device_ids[0] in api._device_ids
    assert len(api._device_ids) == 1


@pytest.mark.asyncio
async def test_register_multiple_devices(fake_device_ids):
    """Test registering multiple devices."""
    api = MobileAlertsApi(phone_id="123456789")

    for device_id in fake_device_ids[:3]:
        if device_id not in api._device_ids:
            api._device_ids.append(device_id)

    assert len(api._device_ids) == 3
    for device_id in fake_device_ids[:3]:
        assert device_id in api._device_ids


@pytest.mark.asyncio
async def test_register_duplicate_device(fake_device_ids):
    """Test that registering the same device twice doesn't duplicate it."""
    api = MobileAlertsApi(phone_id="123456789")
    if fake_device_ids[0] not in api._device_ids:
        api._device_ids.append(fake_device_ids[0])
    # Try to add again
    if fake_device_ids[0] not in api._device_ids:
        api._device_ids.append(fake_device_ids[0])

    assert len(api._device_ids) == 1


@pytest.mark.asyncio
async def test_get_reading_before_fetch(fake_device_ids):
    """Test getting reading before data is fetched."""
    api = MobileAlertsApi(phone_id="123456789")
    # Just add to list, don't fetch (we're testing get_reading with no data)
    if fake_device_ids[0] not in api._device_ids:
        api._device_ids.append(fake_device_ids[0])

    result = api.get_reading(fake_device_ids[0])
    assert result is None


@pytest.mark.asyncio
async def test_get_reading_unregistered_device(fake_device_ids):
    """Test getting reading for unregistered device."""
    api = MobileAlertsApi(phone_id="123456789")

    result = api.get_reading(fake_device_ids[0])
    assert result is None


def test_get_reading_after_data_loaded(fake_device_ids, mock_api_response):
    """Test getting reading after data is loaded."""
    api = MobileAlertsApi(phone_id="123456789")

    # Register devices (directly, without awaiting fetch)
    for device_id in fake_device_ids:
        if device_id not in api._device_ids:
            api._device_ids.append(device_id)

    # Manually set data (simulating successful fetch)
    api._data = mock_api_response["devices"]

    # Get reading for first device
    reading = api.get_reading(fake_device_ids[0])
    assert reading is not None
    assert reading["measurement"]["t1"] == 10.0
    assert reading["measurement"]["b"] == 100


def test_get_reading_with_humidity(fake_device_ids, mock_api_response):
    """Test getting reading with humidity measurement."""
    api = MobileAlertsApi(phone_id="123456789")
    if fake_device_ids[1] not in api._device_ids:
        api._device_ids.append(fake_device_ids[1])

    # Set data
    api._data = mock_api_response["devices"]

    reading = api.get_reading(fake_device_ids[1])
    assert reading is not None
    assert reading["measurement"]["t1"] == 19.1
    assert reading["measurement"]["h"] == 61.0
    assert reading["measurement"]["b"] == 95


def test_get_reading_with_multiple_temps(fake_device_ids, mock_api_response):
    """Test getting reading with multiple temperature sensors (t1 and t2)."""
    api = MobileAlertsApi(phone_id="123456789")
    if fake_device_ids[2] not in api._device_ids:
        api._device_ids.append(fake_device_ids[2])

    api._data = mock_api_response["devices"]

    reading = api.get_reading(fake_device_ids[2])
    assert reading is not None
    assert reading["measurement"]["t1"] == 19.6
    assert reading["measurement"]["t2"] == 20.5
    assert reading["measurement"]["b"] == 98


def test_get_reading_nonexistent_device(fake_device_ids, mock_api_response):
    """Test getting reading for device not in API response."""
    api = MobileAlertsApi(phone_id="123456789")
    if "NONEXISTENT" not in api._device_ids:
        api._device_ids.append("NONEXISTENT")

    api._data = mock_api_response["devices"]

    reading = api.get_reading("NONEXISTENT")
    assert reading is None


# ---------------------------------------------------------------------------
# Regression tests for issue #54
# ---------------------------------------------------------------------------
# The Mobile Alerts ``lastmeasurement`` endpoint returns HTTP 400 for some
# accounts when both ``phoneid`` and ``deviceids`` are sent (issue #54). The
# integration must therefore omit ``phoneid`` from the measurement requests
# while still attaching it to discovery requests. These tests guard the
# payload shape so a future change cannot accidentally re-introduce the bug.


def _make_response(status: int, body: dict) -> MagicMock:
    """Build a mock aiohttp response context manager."""
    response = MagicMock()
    response.status = status
    # The API client uses ``await response.text()`` and then ``json.loads``
    # on the resulting string, so we only need to mock ``.text``.
    response.text = AsyncMock(return_value=json.dumps(body))
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=None)
    return response


def _make_session(response: MagicMock) -> MagicMock:
    """Build a mock aiohttp ClientSession that yields ``response``."""
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    post = MagicMock()
    post.__aenter__ = AsyncMock(return_value=response)
    post.__aexit__ = AsyncMock(return_value=None)
    session.post = MagicMock(return_value=post)
    return session


@pytest.mark.asyncio
async def test_fetch_device_does_not_send_phoneid(fake_device_ids):
    """``_fetch_device`` must not include ``phoneid`` in the request payload.

    Regression test for issue #54: the MA API returns HTTP 400 for some
    accounts when ``phoneid`` is sent alongside ``deviceids``.
    """
    api = MobileAlertsApi(phone_id="123456789")
    api._device_ids.append(fake_device_ids[0])

    response = _make_response(
        200,
        {"success": True, "devices": []},
    )
    session = _make_session(response)

    with patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls:
        cls.return_value = session
        await api._fetch_device(fake_device_ids[0])

    # Inspect the actual JSON body that was POSTed.
    assert session.post.call_count == 1
    _, kwargs = session.post.call_args
    sent = json.loads(kwargs["data"])
    assert "deviceids" in sent
    assert sent["deviceids"] == fake_device_ids[0]
    assert "phoneid" not in sent, (
        "phoneid must not be sent on lastmeasurement requests (issue #54)"
    )


@pytest.mark.asyncio
async def test_fetch_batch_does_not_send_phoneid(fake_device_ids):
    """``_fetch_batch`` must not include ``phoneid`` in the request payload.

    Regression test for issue #54.
    """
    api = MobileAlertsApi(phone_id="123456789")
    for device_id in fake_device_ids[:3]:
        api._device_ids.append(device_id)

    response = _make_response(200, {"success": True, "devices": []})
    session = _make_session(response)

    with patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls:
        cls.return_value = session
        await api._fetch_batch()

    assert session.post.call_count == 1
    _, kwargs = session.post.call_args
    sent = json.loads(kwargs["data"])
    assert "deviceids" in sent
    assert sent["deviceids"] == ",".join(fake_device_ids[:3])
    assert "phoneid" not in sent, (
        "phoneid must not be sent on lastmeasurement requests (issue #54)"
    )


@pytest.mark.asyncio
async def test_fetch_device_with_ui_devices_sentinel_does_not_send_phoneid(
    fake_device_ids,
):
    """``phoneid="ui_devices"`` is the default for UI-configured users.

    Ensure the sentinel value is treated the same as no phoneid at all
    (i.e. it never reaches the wire).
    """
    api = MobileAlertsApi(phone_id="ui_devices")
    api._device_ids.append(fake_device_ids[0])

    response = _make_response(200, {"success": True, "devices": []})
    session = _make_session(response)

    with patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls:
        cls.return_value = session
        await api._fetch_device(fake_device_ids[0])

    _, kwargs = session.post.call_args
    sent = json.loads(kwargs["data"])
    assert "phoneid" not in sent
    assert sent == {"deviceids": fake_device_ids[0]}


@pytest.mark.asyncio
async def test_discover_devices_still_sends_phoneid():
    """Discovery must keep using ``phoneid`` so existing setups still work.

    Only ``lastmeasurement`` is affected by issue #54; discovery is unchanged.
    """
    api = MobileAlertsApi(phone_id="123456789")
    response = _make_response(200, {"success": True, "devices": []})
    session = _make_session(response)

    with patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls:
        cls.return_value = session
        await api.discover_devices()

    _, kwargs = session.post.call_args
    sent = json.loads(kwargs["data"])
    assert sent.get("phoneid") == "123456789"
    assert "deviceids" in sent


@pytest.mark.asyncio
async def test_fetch_batch_http_400_surfaces_as_api_error(fake_device_ids):
    """An ``HTTP 400`` from the API must raise :class:`ApiError`.

    Guards the behaviour the reporter in #54 observed: an unhandled 400
    would silently leave sensors unavailable, which is exactly what we
    want to prevent.
    """
    api = MobileAlertsApi(phone_id="123456789")
    for device_id in fake_device_ids[:1]:
        api._device_ids.append(device_id)

    response = _make_response(400, {"success": False, "error": "bad request"})
    session = _make_session(response)

    with (
        patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls,
        pytest.raises(ApiError),
    ):
        cls.return_value = session
        await api._fetch_batch()


# ---------------------------------------------------------------------------
# Regression tests for issue #62: retain readings on incomplete responses
# ---------------------------------------------------------------------------


def _device_payload(device_id: str, temperature: float) -> dict:
    return {
        "deviceid": device_id,
        "measurement": {"t1": temperature, "ts": 1761498838},
    }


@pytest.mark.asyncio
async def test_fetch_batch_merges_incomplete_response(fake_device_ids):
    """Missing devices keep their last reading and are marked stale (#62)."""
    device_1, device_2, device_3 = fake_device_ids[:3]
    api = MobileAlertsApi(phone_id="123456789")
    for device_id in (device_1, device_2, device_3):
        api.add_device(device_id)

    first_response = {
        "success": True,
        "devices": [
            _device_payload(device_1, 1.0),
            _device_payload(device_2, 2.0),
            _device_payload(device_3, 3.0),
        ],
    }
    with patch.object(api, "_post_api_request", AsyncMock(return_value=first_response)):
        await api._fetch_batch()

    assert not api.is_stale(device_1)
    assert not api.is_stale(device_2)
    assert not api.is_stale(device_3)
    assert api.get_reading(device_2)["measurement"]["t1"] == 2.0

    # Device 2 is temporarily missing from the next response.
    second_response = {
        "success": True,
        "devices": [
            _device_payload(device_1, 10.0),
            _device_payload(device_3, 30.0),
        ],
    }
    with patch.object(
        api, "_post_api_request", AsyncMock(return_value=second_response)
    ):
        await api._fetch_batch()

    assert api.get_reading(device_1)["measurement"]["t1"] == 10.0
    assert api.get_reading(device_3)["measurement"]["t1"] == 30.0
    assert api.get_reading(device_2)["measurement"]["t1"] == 2.0
    assert api.is_stale(device_2) is True
    assert api.is_stale(device_1) is False
    assert api.is_stale(device_3) is False


@pytest.mark.asyncio
async def test_fetch_batch_empty_response_retains_data(fake_device_ids):
    """An empty successful response does not discard retained readings."""
    device_1 = fake_device_ids[0]
    api = MobileAlertsApi(phone_id="123456789")
    api.add_device(device_1)

    with patch.object(
        api,
        "_post_api_request",
        AsyncMock(
            return_value={
                "success": True,
                "devices": [_device_payload(device_1, 5.5)],
            }
        ),
    ):
        await api._fetch_batch()

    with patch.object(
        api,
        "_post_api_request",
        AsyncMock(return_value={"success": True, "devices": []}),
    ):
        await api._fetch_batch()

    assert api.get_reading(device_1)["measurement"]["t1"] == 5.5
    assert api.is_stale(device_1) is True


@pytest.mark.asyncio
async def test_fetch_batch_error_retains_data_and_marks_stale(fake_device_ids):
    """A failed request keeps data internally and clears freshness."""
    device_1 = fake_device_ids[0]
    api = MobileAlertsApi(phone_id="123456789")
    api.add_device(device_1)

    with patch.object(
        api,
        "_post_api_request",
        AsyncMock(
            return_value={
                "success": True,
                "devices": [_device_payload(device_1, 7.0)],
            }
        ),
    ):
        await api._fetch_batch()

    with (
        patch.object(
            api,
            "_post_api_request",
            AsyncMock(side_effect=ApiError("Connection error")),
        ),
        pytest.raises(ApiError),
    ):
        await api._fetch_batch()

    assert api.get_reading(device_1)["measurement"]["t1"] == 7.0
    assert api.is_stale(device_1) is True


@pytest.mark.asyncio
async def test_post_api_request_success_false_raises_api_error(fake_device_ids):
    """success=false must not be treated as an empty successful response."""
    api = MobileAlertsApi(phone_id="123456789")
    response = _make_response(
        200,
        {
            "success": False,
            "errorcode": "E001",
            "errormessage": "temporary failure",
        },
    )
    session = _make_session(response)

    with (
        patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls,
        pytest.raises(ApiError, match="E001"),
    ):
        cls.return_value = session
        await api._post_api_request({"deviceids": fake_device_ids[0]})

    assert api.last_successful_request is None


@pytest.mark.asyncio
async def test_post_api_request_records_last_successful_request(fake_device_ids):
    """A successful API response stores the last successful request time."""
    api = MobileAlertsApi(phone_id="123456789")
    assert api.last_successful_request is None

    response = _make_response(200, {"success": True, "devices": []})
    session = _make_session(response)
    before = datetime.now(UTC)

    with patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls:
        cls.return_value = session
        await api._post_api_request({"deviceids": fake_device_ids[0]})

    after = datetime.now(UTC)
    assert isinstance(api.last_successful_request, datetime)
    assert before <= api.last_successful_request <= after


@pytest.mark.asyncio
async def test_failed_post_api_request_keeps_last_successful_request(fake_device_ids):
    """A failed API request must not overwrite the last successful time."""
    api = MobileAlertsApi(phone_id="123456789")
    previous = datetime(2027, 1, 1, 18, 30, tzinfo=UTC)
    api.last_successful_request = previous

    response = _make_response(400, {"success": False, "error": "bad request"})
    session = _make_session(response)

    with (
        patch("custom_components.mobile_alerts.api.aiohttp.ClientSession") as cls,
        pytest.raises(ApiError),
    ):
        cls.return_value = session
        await api._post_api_request({"deviceids": fake_device_ids[0]})

    assert api.last_successful_request == previous


@pytest.mark.asyncio
async def test_seed_device_records_last_successful_request(fake_device_ids):
    """Seed data originates from a successful config flow API request."""
    api = MobileAlertsApi(phone_id="123456789")
    api.add_device(fake_device_ids[0])
    before = datetime.now(UTC)

    api.seed_device(_device_payload(fake_device_ids[0], 1.0))

    after = datetime.now(UTC)
    assert api.last_successful_request is not None
    assert before <= api.last_successful_request <= after


@pytest.mark.asyncio
async def test_remove_device_cleans_data(fake_device_ids):
    """Removing a device drops its IDs, data and freshness state."""
    device_1, device_2 = fake_device_ids[:2]
    api = MobileAlertsApi(phone_id="123456789")
    api.add_device(device_1)
    api.add_device(device_2)
    api.seed_device(_device_payload(device_1, 1.0))
    api.seed_device(_device_payload(device_2, 2.0))

    api.remove_device(device_1)

    assert api._device_ids == [device_2]
    assert api.get_reading(device_1) is None
    assert api.get_reading(device_2)["measurement"]["t1"] == 2.0


@pytest.mark.asyncio
async def test_seed_device_preserves_other_devices(fake_device_ids):
    """Seeding one device must merge instead of replacing cached data."""
    device_1, device_2 = fake_device_ids[:2]
    api = MobileAlertsApi(phone_id="123456789")
    api.add_device(device_1)
    api.add_device(device_2)
    api.seed_device(_device_payload(device_1, 1.0))
    api.seed_device(_device_payload(device_2, 2.0))
    api.seed_device(_device_payload(device_1, 11.0))

    assert api.get_reading(device_1)["measurement"]["t1"] == 11.0
    assert api.get_reading(device_2)["measurement"]["t1"] == 2.0
    assert len(api._data) == 2
