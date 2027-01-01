# Release History

[Back](./README.md)

## Unreleased

- **feat**: Add a diagnostic **Last successful API update** timestamp sensor (`*_last_api_update`) per device. It records when the integration last received a successful response from the Mobile Alerts API (scheduled polls and setup requests, including config flow seed data) and keeps the last successful time when requests fail.

## v2.4.0-beta.1 (Jan 01 2027)

- **fix**: Air pressure (`ap`) and CO2 / air quality (`ppm`) sensors now report units (`hPa` and `ppm`), device classes (`ATMOSPHERIC_PRESSURE`, `CO2`) and state class `MEASUREMENT`. Previously they used the generic sensor class without a unit, so Home Assistant showed bare numbers and recorded no long-term statistics.
- **fix**: Use `UnitOfRatio.PARTS_PER_MILLION` instead of the deprecated `CONCENTRATION_PARTS_PER_MILLION` (removed in Home Assistant 2027.8). Older Home Assistant versions without `UnitOfRatio` fall back to the old constant.
- **fix**: Config entry setup now fetches initial data during setup and raises `ConfigEntryNotReady` on API errors (including `success: false` responses), so Home Assistant retries the setup instead of leaving the integration stuck (issue [#66](https://github.com/CestLaGalere/mobilealerts/issues/66)).
- **fix**: Concurrent setups for the same `phone_id` now share a single coordinator, and config flow seeding merges the fetched device data instead of dropping other cached devices (issue [#62](https://github.com/CestLaGalere/mobilealerts/issues/62)).
- **fix**: Reloading or unloading one config entry keeps the shared coordinator alive for the remaining entries; the coordinator is only shut down when its last entry is unloaded (issue [#61](https://github.com/CestLaGalere/mobilealerts/issues/61)).
- **fix**: Incomplete or empty API responses and failed refreshes no longer discard existing readings. Missing devices retain their last reading and sensors expose a `data_stale` attribute until the next successful update (issue [#62](https://github.com/CestLaGalere/mobilealerts/issues/62)).
- **fix**: Battery sensors now read `lowbattery` at root level and `measurement.lb`; missing or malformed battery values report `unknown` instead of `OK` (issue [#60](https://github.com/CestLaGalere/mobilealerts/issues/60)).
- **feat**: Ship the integration brand images (`icon.png`, `icon@2x.png`, `logo.png`) in `custom_components/mobile_alerts/brand/` so Home Assistant and the Marketplace display the Mobile Alerts icon and logo (issue [#48](https://github.com/CestLaGalere/mobilealerts/issues/48)).
- **chore**: Add manifest metadata for the Marketplace: categories `sensors` and `weather_alerts`, and connectivity `cloud`.
- **chore**: Prepare Marketplace publication: run HACS validation without ignored checks (plus nightly and manual runs), remove the obsolete `render_readme` key from `hacs.json`, and update the README installation instructions to the Marketplace (issue [#48](https://github.com/CestLaGalere/mobilealerts/issues/48)).

## v2.3.2 (Aug 02 2026)

- **chore**: Update dev container to Python 3.14 and pin dependencies to Home Assistant `2026.7.4` (`hassil==3.8.0`, `home-assistant-intents==2026.6.24`, `home-assistant-frontend==20260624.6`). Fixes `ModuleNotFoundError: No module named 'hassil.fuzzy'` crash after login. Also bumps `pip`, `ruff` and test dependencies.
- **fix**: Correct device class for wind gust sensor from `NONE` to `WIND_SPEED` (issue [#56](https://github.com/CestLaGalere/mobilealerts/issues/56)).

## v2.3.1 (June 30 2026)

- **fix**: `lastmeasurement` requests no longer include `phoneid`. Some accounts received `HTTP 400` from the Mobile Alerts API when both `phoneid` and `deviceids` were sent (issue [#54](https://github.com/CestLaGalere/mobilealerts/issues/54)). Discovery still uses `phoneid`.

## v2.3.0 (Mar 06 2026)

- **feat**: Add support for new device MA10870 AC power status sensor [[#51](https://github.com/CestLaGalere/mobilealerts/issues/51)]
- **fix**: Translation of labels did not work because of wrong key handling in sensor classes.

## v.2.2.0 (Dec 26 2025)

- **feat**: Add device TFA Dostmann KLIMA@HOME 30.3060 (based on Mobile Alerts), issue [44](https://github.com/CestLaGalere/mobilealerts/issues/44)
- **feat**: Add device TFA Dostmann Temperature/Humidity Transmitter for WEATHERHUB 30.3303 (based on Mobile Alerts), issue [47](https://github.com/CestLaGalere/mobilealerts/issues/47)
- **chore**: Add button installation description in readme
- **chore**: Show correct manufacturer on device info page, either "Mobile Alerts" or "TFA Dostmann"
- **fix**: Option Symbol (option flow) removed, threw an error 500 (internal server error), issue [47](https://github.com/CestLaGalere/mobilealerts/issues/47)

## v2.1.0 (Dec 15 2025)

- **fix**: Air pressure device MA10238 had wrong humidity key (error) [#40](https://github.com/CestLaGalere/mobilealerts/issues/40)
- **fix**: Fix unit in rain flip counter from mm to none. Count history. Needed a separate sensor. [#41](https://github.com/CestLaGalere/mobilealerts/issues/41)
- **feat**: Add sensor MA10250PRO in device list with existing sensors types [#40](https://github.com/CestLaGalere/mobilealerts/issues/40)
- **feat**: Add sensor MA10410 weather station [#45](https://github.com/CestLaGalere/mobilealerts/issues/45)
- **feat**: Add service `Dump Raw API Response` which can be called by user. The service dumps the raw json for all configured devices.
- **chore**: Adapt readme.md with better log info and describe how to count the rain sensor (with use of Utility Meters)


## v2.0.0 (Dec 3 2025)

- **feat**: Add a device via UI on page Settings -> Device & services -> Integrations -> mobile Alerts, Current YAML configuration still works in parallel, information for migration in readme
- **feat**: The entity types and device models are regognized during setup automatically or when similar sensor types user is asked which device he adds (list of potential devices).
- **feat**: Bundle all Entities of a physical device into a device on HA (issue [#35](https://github.com/CestLaGalere/mobilealerts/issues/35))
- **feat**: Added entities battery status and last seen timestamp for each device (issue [#19](https://github.com/CestLaGalere/mobilealerts/issues/19))
- **feat**: Added water sensor for MA 10350 (must be confirmed by issue owner) [#5](https://github.com/CestLaGalere/mobilealerts/issues/5)
- **feat**: Multi language support. All labes are translated in de, es, fr, pt, zh-Hans

For developers:

- **chore**: Large sensor.py file splittet in smaler files (sensor, coordinator, sensor_classes, ap)
- **chore**: Warning Log for unknown new device types with API result for better issue support
- **feat**: .devcontainer folder with short readme. HA developing is based on dev containers (VS Code remote exension WSL or SSH). More info on [HA Documentation](https://developers.home-assistant.io/docs/setup_devcontainer_environment/)
- **feat**: Unit tests (pytest) for sensors, api, config_flow
- **feat**: New Mock-API server with all Device Types MA10xxx as json string. This allows 1:1 testting in browser with HA installed in dev container. (see [Document Manual Testing Scripts.md](scripts/Manual Testing Scripts.md))

## v1.3.0 (Jul 7 2025)

- **feat**: use `async_refresh` instead of `async_config_entry_first_refresh` during setup_platform HA 2025.11 compliance #31
- **fix**: HA Core warnings
- **fix**: replace banned `async_timeout` by `asyncio.timeout`
- **fix**: logging typo, cleanup unused variable
- **fix**: clean up or deprecations, typings, warnings, formating from HA Core
- **chore**: better changelog

## v1.3.0-beta1 (Jun 14 2025)

- **feat**: use `async_refresh` instead of `async_config_entry_first_refresh` during setup_platform HA 2025.11 compliance #31
- **fix**: HA Core warnings
- **fix**: replace banned `async_timeout` by `asyncio.timeout`
- **fix**: logging typo, cleanup unused variable
- **fix**: clean up or deprecations, typings, warnings, formating from HA Core
- **chore**: better changelog

## v1.2.3 (Aug 22 2024)

- **fix**: HA 2025.5 compliance #28 #26

## v1.2.2 (Jan 11 2024)

- **fix**: casting type to float #16

## v1.2.1 (Jan 9 2024)

- **fix**: Sensor `_attr_native_value` type casting #15
- **fix**: upgrade deprecated `LENGTH_MILLIMETERS` to `UnitOfLength.MILLIMETERS` #14

## v1.2.0 (Dec 11 2023)

- **fix**: add allowed ranges for humidity and temperature #8
- **feat**: binary sensor MobileAlertsWaterSensor #5

## v1.2.0-beta1 (Jun 16 2023)

- **feat**: binary sensor MobileAlertsWaterSensor #5

## v1.1.1 (16 Jun 2023)

- MobileAlertsRainSensor SensorDeviceClass changed to PRECIPITATION

## v1.1.0 (9 Jun 2023)

- Domain change - BREAKING CHANGE, change mobilealerts in config yaml to mobile_alerts
- Temperature and Rain Sensor classes created
- can see icon of this integration in UI
- Refactoring - python types, formating, etc..
- GitHub actions - on each push code is validate if contains correct manifest.json and hacs.json
- native HA attributes and properties - no need to override lot - just write to correct properties
- docs improvement

## v1.x (18 Jan 23)

- now calls the mobile alerts api rather than scraping the web page
- Breaking The type is now the key defined in the mobile alerts api
- phoneid is optional
