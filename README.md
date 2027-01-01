# mobilealerts for Home Assistant

integrates home assistant to the mobilealerts sensor reading service

## Documentation

- **[Supported Devices](docs/supported_devices.md)** - Complete list of all supported Mobile Alerts devices and their measurement keys

## Version history

see [Version History](CHANGELOG.md)

<!-- ha-marketplace:exclude-start -->
## Installation

### Via quick link button
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=CestLaGalere&repository=mobilealerts&category=integration)

### Manually via Marketplace
1. Open **Settings → Marketplace** in Home Assistant 2026.11 or newer.
2. Search for **Mobile Alerts** and install the integration.
3. Until this repository is listed in the Marketplace catalog, add it as a custom repository:
   - URL: <https://github.com/cestlagalere/mobilealerts>
   - Category: **Integration**

### Via HACS (Home Assistant 2026.10 and older)
For older Home Assistant versions, add this repository as a custom repository in HACS with category **Integration** and install it from there.

Restart your Home Assistant to complete the installation.
<!-- ha-marketplace:exclude-end -->

## Configuration

### 🆕 UI-based Configuration (Recommended)

The new version (from v1.4.0) uses Home Assistant's UI for configuration instead of YAML.

#### Step 1: Add the Integration

1. Go to **Settings → Devices & Services**
2. Click **Create Integration** (bottom right)
3. Search for **"mobile_alerts"**
4. Click on **"Mobile Alerts"**
5. Click **Submit** - Done! ✅

#### Step 2: Add Your Devices

After the integration is created:

1. Click the **"Add Entry"** button (top right of the integration card)
2. Enter your device ID (found in Mobile Alerts in your overview, each sensor has an ID: eg. 090005AC99E2)
3. Optionally give a name for your sensor
4. Click **Submit**
5. Your device will now appear in your entities

**Repeat for each device you want to monitor.**

### YAML Configuration (Deprecated but still supported)

You can still use the old YAML configuration, but the devices aren't shwon in the integration device list. You can see the loose entities on tab "Entities".

```yaml
sensor:
  - platform: mobile_alerts
    phone_id: 123456789012
    devices:
      - device_id: 012345678901
        name: Outside Temp
        type: t1
      - device_id: 012345678901
        name: Outside Humidity
        type: h
```

type list:

see [https://mobile-alerts.eu/info/public_server_api_documentation.pdf](https://mobile-alerts.eu/info/public_server_api_documentation.pdf)

| type    | description                                                                                                                                                                  |
| ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| t1      | The measured temperature in celsius.                                                                                                                                         |
| t2      | The measured temperature in celsius of the external sensor / sensor 2.                                                                                                       |
| t3      | The measured temperature in celsius of temperature sensor 3.                                                                                                                 |
| t4      | The measured temperature in celsius of temperature sensor 4.                                                                                                                 |
| h       | The measured humidity.                                                                                                                                                       |
| h1      | The measured humidity of humidity sensor 1.                                                                                                                                  |
| h2      | The measured humidity of humidity sensor 2.                                                                                                                                  |
| h3      | The measured humidity of humidity sensor 3.                                                                                                                                  |
| h4      | The measured humidity of humidity sensor 4.                                                                                                                                  |
| r       | **The rain value in mm (total counter - never resets).** 0.258 mm of rain are equal to one flip. To track rainfall per hour/day/month/year, use Utility Meter (see below). |
| rf      | **The flip count of the rain sensor (total counter - never resets).** A flip equals 0.258 mm of rain. To track rainfall per hour/day/month/year, use Utility Meter (see below). |
| ws      | The measured windspeed in m/s.                                                                                                                                               |
| wg      | The measured gust in m/s.                                                                                                                                                    |
| wd      | The wind direction. 0: N, 1: NNE, 2: NE, 3: ENE, 4: E, 5: ESE, 6: SE, 7: SSE, 8: S, 9: SSW, 10: SW, 11: WSW, 12: W, 13: WNW, 14: NW, 15: NNW. Direction degrees = wd \* 22.5 |
| w       | If the window is opened or closed.                                                                                                                                           |
| h3havg  | Average humidity of the last 3 hours.                                                                                                                                        |
| h24havg | Average humidity of the last 24 hours.                                                                                                                                       |
| h7davg  | Average humidity of the last 7 days.                                                                                                                                         |
| h30davg | Average humidity of the last 30 days.                                                                                                                                        |
| kp1t    | The key press type.                                                                                                                                                          |
| kp1c    | The running counter of key presses.                                                                                                                                          |
| kp2t    | The key press type.                                                                                                                                                          |
| kp2c    | The running counter of key presses.                                                                                                                                          |
| kp3t    | The key press type.                                                                                                                                                          |
| kp3c    | The running counter of key presses.                                                                                                                                          |
| kp4t    | The key press type.                                                                                                                                                          |
| kp4c    | The running counter of key presses.                                                                                                                                          |
| sc      | If the measurement occured because of a status                                                                                                                               |
| ap      | The measured air pressure in hPa.                                                                                                                                            |
| water   | water presence sensor (t2 of MA10350)                                                                                                                                        |
| ac_power   | AC power sensor (t2 of MA10870)                                                                                                                                           |

## Timestamps and Data Freshness

Besides the measurement sensors, every configured device gets a battery sensor and a **Last seen** sensor (`*_last_seen`).

### `last_seen`: when the server last saw the device

The **Last seen** sensor shows when the Mobile Alerts server last received data from the device. It changes only when the device sends a new measurement; it does not change on every poll of the integration. If a device stops reporting (empty battery, out of range, or not in use), the timestamp stays at the last time it was seen.

The Mobile Alerts API provides these timestamps:

| API field | Meaning |
|---|---|
| `measurement.ts` | Time of the measurement |
| `measurement.c` | Time the measurement was received by the Mobile Alerts server |
| `lastseen` (device level) | Time the sensor was last seen by the server |

The API does not expose a separate timestamp for the radio link between the sensor and the gateway. In practice `lastseen` and `measurement.c` carry the same time. The integration uses `measurement.c` and falls back to `measurement.ts` for devices that do not provide `c` (e.g. MA10870).

### Polling and Home Assistant state timestamps

The integration polls the API every 10 minutes. A successful API request does not mean the device has reported new data — it only means the integration could reach the API. Home Assistant sets `last_reported` on every received update, but only raises `last_updated` when the state or its attributes actually change. A measurement sensor whose value and attributes stayed the same after a poll therefore keeps its old `last_updated` timestamp even though the integration did refresh it.

### `data_stale` attribute

In v2.4.0-beta.1 and later, sensors keep their last reading when a device is missing from an API response or a refresh fails. In that case they expose `data_stale: true` until the next successful update that includes the device. `data_stale` does not mean the measurement itself is old — check the **Last seen** sensor for the age of the device's last report.

## Measuring Rainfall Per Period (Hourly, Daily, Monthly, Yearly)

The rain sensors (`r` and `rf`) report **total cumulative values** that never reset. To track rainfall for specific periods (hourly, daily, monthly, yearly), use Home Assistant's built-in **Utility Meter** integration.

### Using Utility Meter

The Utility Meter integration converts total counters into period-based measurements automatically.

#### Via YAML Configuration

Add this to your `configuration.yaml`:

```yaml
utility_meter:
  rain_hourly:
    source: sensor.rain_rain_quantity_total        # Your rain sensor entity
    cycle: hourly
    unit_of_measurement: mm

  rain_daily:
    source: sensor.rain_rain_quantity_total
    cycle: daily
    unit_of_measurement: mm

  rain_monthly:
    source: sensor.rain_rain_quantity_total
    cycle: monthly
    unit_of_measurement: mm

  rain_yearly:
    source: sensor.rain_rain_quantity_total
    cycle: yearly
    unit_of_measurement: mm
```

Replace `sensor.rain_rain_quantity_total` with your actual rain sensor entity ID.

#### Via UI (Recommended)

1. Go to **Settings → Automations & Scenes → Helpers**
2. Click **Create Helper → Utility Meter**
3. Select the rain sensor as source
4. Set cycle to "Hourly" (or Daily/Monthly/Yearly)
5. Click **Create**

Repeat for each time period you need.

### Example

After creating the Utility Meter helpers, you'll have new entities:
- `utility_meter.rain_hourly` - Rainfall in the current hour (mm)
- `utility_meter.rain_daily` - Rainfall in the current day (mm)
- `utility_meter.rain_monthly` - Rainfall in the current month (mm)
- `utility_meter.rain_yearly` - Rainfall in the current year (mm)

These values **reset at the period boundary** (hour, day, month, year) and show only the rainfall for that specific period.

For more information, see the [Home Assistant Utility Meter Documentation](https://www.home-assistant.io/integrations/utility_meter/).

## Migration YAML verison to UI Version

Unfortunately we can't migration the ymal configuration entries automatically. But it's very ease to migrate manually. The entity names remain unchanged.

1. Open "Settings --> Devices & service --> Mobile Alerts"
2. Klick on **add entry** and enter your existing device ID and a device name. The device name is new and was not existing in yaml.
3. Klick on **Submit** and you can see an **empty device** (no worries it will work)
4. Repeat from step 2 for other devices
5. Restart Home Assistant and you can see the migrated devices
6. Remove the Mobile Alerts entries from configuration.yaml

## Development

Based on the DataUpdateCoordinator and CoordinatorEntity classes

see [https://developers.home-assistant.io/docs/integration_fetching_data/](https://developers.home-assistant.io/docs/integration_fetching_data/)

If you have a Mobile Alerts device or compatible device that isn't supported yet (see [List of Supported Devices](docs/supported_devices.md) ), do:

1. Check the [Mobile Alerts website](https://mobile-alerts.eu) for the device model number
2. Open an issue with:
   - Device model number (e.g., MA10XXX)
   - Device name
   - List of measurement keys it provides
   - Device description

You can find the list with the measurement keys for new devices as following:

1. "add entry" and enter the device id as usual
2. Open logs under "Settings --> System --> Logs and search for "(Error) Could not detect device model for device ...".
3. Enter this error message into the opened issue. Please mask the deviceid with "X".

### Debugging with the Dump Raw Response Service

For troubleshooting device detection issues or API response problems, use the built-in `mobile_alerts.dump_raw_response` service:

**How to use:**
1. Open **Developer Tools** in Home Assistant (click the menu icon in the top right)
2. Select **Actions** tab
3. Find and select `mobile_alerts: Dump Raw API Response`
4. Click **Call Service**

**What you get back:**
The service returns the raw API response from Mobile Alerts for all your devices:
```json
{
  "success": true,
  "timestamp": "2025-12-15T22:05:30.123456",
  "entries_count": 2,
  "data": {
    "01KCCRFDK1PK4KVVGB2TC404B5": {
      "devices": [
        {
          "deviceid": "XXXXXXXXXXXX",
          "lastseen": 1765662669,
          "lowbattery": false,
          "measurement": {
            "idx": 870953,
            "ts": 1765662668,
            "c": 1765662669,
            "lb": false,
            "t1": 23.3,
            "h": 43.0,
            "ap": 1026.7
          }
        }
      ]
    }
  }
}
```

**How to help us with new devices:**
If you discover a device that isn't recognized or has incorrect readings:
1. Call the `mobile_alerts.dump_raw_response` service
2. Copy the JSON response
3. Create an issue and include:
   - The device model (e.g., MA10238)
   - The raw API response (with `deviceid` masked as `XXXXXXXXXXXX`)
   - What you expected vs. what you got

This information helps us add support for new device models in future versions.
