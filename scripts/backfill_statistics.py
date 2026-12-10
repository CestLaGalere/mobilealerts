#!/usr/bin/env python3
"""Fill Home Assistant's long-term statistics from the Mobile Alerts web viewer.

It compares the cloud's history with Home Assistant's hourly statistics, and
imports the hours Home Assistant is missing after asking (or with --yes).
Hours that differ stay as they are, unless --overwrite. See docs/backfill.md.

What it does:
1. Reads Home Assistant over its WebSocket API (a long-lived token): the
   Mobile Alerts entities (unique ID = device ID + value key), their statistics
   metadata and their hourly statistics.
2. Reads the web viewer (https://measurements.mobile-alerts.eu) with the phone
   ID: the overview, then per device its page and one page per month, back
   to the first month without data (or to --from): also before the earliest
   date its page offers (90 days for most sensors, since 2014 for some).
3. Finds the columns and the page's time offset by looking for the device's
   last reading from the documented API among the rows.
4. Computes hourly mean, min and max the way Home Assistant does (for rain:
   the total at the hour's end and a running sum), and compares them with
   Home Assistant's hours: missing, same, differs, HA only.
5. Imports the missing hours (recorder/import_statistics), in the unit and
   with the metadata of Home Assistant's own statistics; with --overwrite
   also the hours that differ, replacing Home Assistant's.

The web viewer is a website, not an API. It answers only browsers, so the
requests carry one fixed browser identity, one at a time and at most one a
second (--pause), however fast the website answers. At the first refusal
(HTTP 403 or 429) no more requests are sent, and what was read before is
compared; at a changed page or another error the run stops. No workarounds.
The cloud logs the overview query in the app's action log (one entry per run).

The phone ID is asked for (hidden input) or read from MOBILE_ALERTS_PHONE_ID,
used for the overview and never stored, logged or printed. Neither is the
token (HA_TOKEN) nor the website's vendor ID.

Needs Python 3.12+ and aiohttp (Home Assistant's own environment has both).
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import calendar
import cmath
import contextlib
import email.utils
import getpass
import itertools
import math
import os
import re
import shlex
import statistics
import sys
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from html.parser import HTMLParser
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp

WEB_URL = "https://measurements.mobile-alerts.eu"
API_URL = "https://www.data199.com/api/pv1/device/lastmeasurement"
# Testing aids: other addresses for the website and the API (e.g. a mock)
WEB_URL_ENV = "MOBILE_ALERTS_WEB_URL"
API_URL_ENV = "MOBILE_ALERTS_API_URL"
TOKEN_ENV = "HA_TOKEN"
PHONE_ID_ENV = "MOBILE_ALERTS_PHONE_ID"
DEFAULT_HA_URL = "http://homeassistant.local:8123"

# One browser identity, in German: the only format seen from the website.
# Fixed: nothing rotates.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:161.0) "
        "Gecko/20100101 Firefox/161.0"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.8,en;q=0.5",
}

PAUSE = 3.0  # seconds from one website request's start to the next's
REQUEST_TIMEOUT = 60  # a month page takes about 1 s and is about 1.3 MB

# How long the cloud keeps data, as the web viewer's start page states. Only
# where a device's page doesn't name its earliest date, and for estimates:
# the pages say otherwise for some types (e.g. 08 and 18: since 2014)
STANDARD_DAYS = 90
PRO_MONTHS = 18
PRO_TYPES = frozenset({0x01, 0x08, 0x09, 0x0B, 0x0E})
EARLIEST = date(2014, 1, 1)  # the earliest date the website offers at all
_EARLIEST_DATE = re.compile(r"minDate\s*=\s*moment\.unix\((\d+)\)")

RECENT_HOURS = 2  # Home Assistant may still be compiling these hours
HOLD_PERIODS = 6  # a reading counts for at most 6 send intervals of its sensor
MAX_OFFSET = 14 * 3600  # seconds between page time and UTC, at most
UNCHECKED = "its last reading from the API isn't on the page (columns unchecked)"
NOT_READ = "not read: the website refused before"
NOT_CHECKED = "its last reading's month not read: the website refused before"
WINDOW = timedelta(minutes=5)  # Home Assistant's short-term statistics
HOUR = timedelta(hours=1)

# Values of the integration's entities with a mean, by entity key (the unique
# ID is device ID + key), with their unit on the page and in the API.
MEAN_KEYS: dict[str, str] = {
    **{f"t{n}": "°C" for n in range(1, 5)},
    **{key: "%" for key in ("h", "h1", "h2", "h3", "h4")},
    "ap": "hPa",
    "ppm": "ppm",
    "ws": "m/s",
    "wg": "m/s",
    "wd_degrees": "°",
}
# Values that are angles: their hourly mean is circular (350° and 10° make
# 0°, not 180°), as Home Assistant computes it for angles
ANGLE_KEYS = frozenset({"wd_degrees"})
# Entity values the API sends in another form: key -> (API key, factor). The
# integration's wind direction in degrees is the API's direction (0-15) x 22.5.
DERIVED: dict[str, tuple[str, float]] = {"wd_degrees": ("wd", 22.5)}
# Wind directions as the (German) page shows them, from north clockwise in
# steps of 22.5°: the words and their abbreviations, lower case, without
# spaces and hyphens
DIRECTIONS: dict[str, float] = {
    name: index * 22.5
    for names in (
        (
            "nord",
            "nordnordost",
            "nordost",
            "ostnordost",
            "ost",
            "ostsüdost",
            "südost",
            "südsüdost",
            "süd",
            "südsüdwest",
            "südwest",
            "westsüdwest",
            "west",
            "westnordwest",
            "nordwest",
            "nordnordwest",
        ),
        (
            "n",
            "nno",
            "no",
            "ono",
            "o",
            "oso",
            "so",
            "sso",
            "s",
            "ssw",
            "sw",
            "wsw",
            "w",
            "wnw",
            "nw",
            "nnw",
        ),
    )
    for index, name in enumerate(names)
}
# The page writes north as "Norden" (seen in December 2026); east, south and
# west likely the same way
DIRECTIONS |= {f"{name}en": DIRECTIONS[name] for name in ("nord", "ost", "süd", "west")}
# Values of the integration's entities with a sum (state class
# total_increasing), with their unit on the page: the rain total, and its
# flip counter, which the page doesn't show (the cloud's total is flips x
# 0.258 mm, checked on the API's last reading)
SUM_KEYS: dict[str, str] = {"r": "mm", "rf": "flips"}
RAIN_PER_FLIP = 0.258  # mm
RESET_RATIO = 0.9  # a total below 90 % of the one before: Home Assistant's reset
DEFAULT_TOLERANCES: dict[str, float] = {
    "°C": 0.2,
    "%": 1.0,
    "hPa": 0.3,
    "ppm": 10.0,
    "m/s": 0.3,
    "°": 10.0,
    "mm": 0.3,
    "flips": 1.0,
}
# Units Home Assistant's statistics can have for a cloud unit: its unit class
# (Home Assistant converts its statistics to the cloud's unit for the
# comparison) and the units of that class with a fixed conversion, as factor
# and offset from the cloud's unit (Home Assistant's own factors, for the
# import). Others (e.g. Beaufort) are left out.
_MERCURY = 9.80665 * 13.5951  # Home Assistant's standard gravity x mercury density
CONVERTIBLE: dict[str, tuple[str, dict[str, tuple[float, float]]]] = {
    "°C": ("temperature", {"°C": (1.0, 0.0), "°F": (1.8, 32.0), "K": (1.0, 273.15)}),
    "hPa": (
        "pressure",
        {
            "hPa": (1.0, 0.0),
            "Pa": (100.0, 0.0),
            "kPa": (0.1, 0.0),
            "mbar": (1.0, 0.0),
            "bar": (0.001, 0.0),
            "cbar": (0.1, 0.0),
            "mmHg": (100 / _MERCURY, 0.0),
            "inHg": (100 / (25.4 * _MERCURY), 0.0),
            "psi": (100 / 6894.757, 0.0),
        },
    ),
    "m/s": (
        "speed",
        {
            "m/s": (1.0, 0.0),
            "km/h": (3.6, 0.0),
            "mph": (3600 / 1609.344, 0.0),
            "kn": (3600 / 1852, 0.0),
            "ft/s": (1 / 0.3048, 0.0),
        },
    ),
    "mm": ("distance", {"mm": (1.0, 0.0), "cm": (0.1, 0.0), "in": (1 / 25.4, 0.0)}),
    "flips": (None, {None: (1.0, 0.0)}),  # a count: no unit in Home Assistant
}
# Units as the page shows them: the API's unit and the factor to it (the
# website shows wind speeds in km/h, the API sends m/s)
PAGE_UNITS: dict[str, tuple[str, float]] = {
    "C": ("°C", 1.0),
    "°C": ("°C", 1.0),
    "%": ("%", 1.0),
    "hPa": ("hPa", 1.0),
    "ppm": ("ppm", 1.0),
    "m/s": ("m/s", 1.0),
    "km/h": ("m/s", 1 / 3.6),
    "mm": ("mm", 1.0),
}
# API keys in the order columns of the same unit are matched when values tie
KEY_ORDER = (
    *(f"t{n}" for n in range(1, 5)),
    "h",
    "h1",
    "h2",
    "h3",
    "h4",
    "h3havg",
    "h24havg",
    "h7davg",
    "h30davg",
    "ap",
    "ppm",
    "ws",
    "wg",
    "wd_degrees",
    "r",
    "rr",
)
VALUE_TOLERANCE = 0.051  # page and API both round to 0.1

_DEVICE_ID = re.compile(r"[0-9A-F]{12}")
# A value's unique ID: device ID and key. Lower case from YAML: the
# integration keeps the device ID as written there.
_UNIQUE_ID = re.compile(r"([0-9A-Fa-f]{12})(.+)")
_VALUE = re.compile(r"([+-]?\d+(?:[.,]\d+)?)\s*(\S*)")
_PAGE_TIME = "%d.%m.%Y %H:%M:%S"
_FORM_TIME = "%d.%m.%Y %H:%M"


class StopError(Exception):
    """The run stops; the message says why."""


class WebsiteError(StopError):
    """The website refused, failed or changed."""


class RefusedError(WebsiteError):
    """The website refused a request (HTTP 403 or 429)."""

    def __init__(self, status: int, retry_after: str | None = None) -> None:
        """The reason, and how long the website asks to wait if it says."""
        if status == 429:
            text = "the website wants fewer requests (HTTP 429)"
        else:
            text = "the website refused the request (HTTP 403)"
        if wait := _wait_text(retry_after):
            text += f", it asks to wait {wait}"
        super().__init__(text)


def _wait_text(value: str | None) -> str | None:
    """A Retry-After header as text: seconds, or an HTTP date; None if neither."""
    value = (value or "").strip()
    if value.isdigit():
        return _duration(int(value))
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return f"until {when.replace(tzinfo=when.tzinfo or UTC).astimezone(UTC):%H:%M} UTC"


class UnknownPhoneIdError(StopError):
    """The website doesn't know the phone ID."""


class HomeAssistantError(StopError):
    """Home Assistant refused or failed a request."""


class ApiError(StopError):
    """The documented API failed."""


# --- Values -----------------------------------------------------------------


def api_unit(key: str) -> str | None:
    """The unit of an API value (None: not a number with a unit)."""
    if re.fullmatch(r"t\d", key):
        return "°C"
    if re.fullmatch(r"h\d?|h\d+[hd]avg", key):
        return "%"
    return {
        "ap": "hPa",
        "ppm": "ppm",
        "ws": "m/s",
        "wg": "m/s",
        "wd_degrees": "°",
        "r": "mm",
    }.get(key)


def parse_value(cell: str) -> tuple[float, str] | None:
    """A page cell as (value, unit) in the API's unit: "-9,9 C" -> (-9.9, "°C").

    None: unreadable.
    """
    text = cell.replace("−", "-").replace("\xa0", " ").strip()
    direction = re.sub(r"[\s-]", "", text.lower()).replace("ue", "ü")
    if direction in DIRECTIONS:
        return DIRECTIONS[direction], "°"
    match = _VALUE.fullmatch(text)
    if match is None or (page_unit := PAGE_UNITS.get(match.group(2))) is None:
        return None
    unit, factor = page_unit
    return float(match.group(1).replace(",", ".")) * factor, unit


def page_time(text: str) -> datetime:
    """A page time ("05.12.2026 23:56:12") on the page clock.

    The page clock is the page's time read as UTC, as the site's own form
    epochs are: real UTC = page clock - the page's offset.
    """
    return datetime.strptime(f"{text} +0000", f"{_PAGE_TIME} %z")


def page_clock(day: date) -> datetime:
    """The start of a day on the page clock."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def sensor_type(device_id: str) -> int:
    """The sensor type: the first byte of the device ID."""
    return int(device_id[:2], 16)


def oldest_month(device_id: str, now: datetime) -> date:
    """The first month the cloud has data of, as stated (90 days or 18 months)."""
    if sensor_type(device_id) in PRO_TYPES:
        return months_before(now.date().replace(day=1), PRO_MONTHS)
    return (now - timedelta(days=STANDARD_DAYS)).date().replace(day=1)


def stated_text(device_id: str) -> str:
    """How long the website states the cloud keeps a sensor's data."""
    if sensor_type(device_id) in PRO_TYPES:
        return f"{PRO_MONTHS} months"
    return f"{STANDARD_DAYS} days"


def oldest_data(device_id: str, now: datetime) -> datetime:
    """The oldest time the cloud has data of, as stated."""
    if sensor_type(device_id) in PRO_TYPES:
        month = oldest_month(device_id, now)
        day = min(now.day, calendar.monthrange(month.year, month.month)[1])
        return now.replace(year=month.year, month=month.month, day=day)
    return now - timedelta(days=STANDARD_DAYS)


def next_month(month: date) -> date:
    """The first day of the following month."""
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def months_before(month: date, count: int) -> date:
    """The first day of the month `count` months earlier."""
    index = month.year * 12 + month.month - 1 - count
    return date(index // 12, index % 12 + 1, 1)


def months_between(first: date, last: date) -> list[date]:
    """First days of the months from first to last, newest first."""
    months = []
    while first <= last:
        months.append(first)
        first = next_month(first)
    return months[::-1]


# --- Web viewer pages -------------------------------------------------------


@dataclass(frozen=True)
class Overview:
    """A phone's sensors on the web viewer, and the fields its links carry."""

    sensors: dict[str, str]  # device id -> name from the app
    vendor_id: str
    app_bundle: str


@dataclass
class Table:
    """A device's measurement table: column labels and rows, newest first."""

    columns: list[str]
    rows: list[tuple[datetime, list[str]]]  # page clock, value cells
    earliest: datetime | None = None  # page clock: the oldest date it offers


class _OverviewParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sensors: dict[str, str] = {}
        self.fields: dict[str, str] = {}
        self.is_overview = False
        self.has_phone_form = False
        self._device: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name") == "phoneid":
            self.has_phone_form = True
        elif tag == "a":
            href = urlsplit(attributes.get("href") or "")
            page = href.path.rstrip("/").rsplit("/", 1)[-1].lower()
            if page == "sensorsoverview":
                self.is_overview = True
            elif page == "measurementdetails":
                query = {key: values[0] for key, values in parse_qs(href.query).items()}
                device_id = query.get("deviceid", "").upper()
                if _DEVICE_ID.fullmatch(device_id):
                    self._device = device_id
                    self._text = []
                    for key in ("vendorid", "appbundle"):
                        if query.get(key):
                            self.fields.setdefault(key, query[key])

    def handle_data(self, data: str) -> None:
        if self._device is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._device is not None:
            self.sensors.setdefault(self._device, " ".join("".join(self._text).split()))
            self._device = None


def parse_overview(page: str) -> Overview:
    """The sensors of the overview page.

    Raises:
        UnknownPhoneIdError: the start page with the phone ID form again.
        WebsiteError: neither an overview nor the start page.
    """
    parser = _OverviewParser()
    parser.feed(page)
    parser.close()
    if parser.sensors and {"vendorid", "appbundle"} <= parser.fields.keys():
        return Overview(
            parser.sensors, parser.fields["vendorid"], parser.fields["appbundle"]
        )
    if parser.is_overview and not parser.sensors:
        return Overview({}, "", "")
    if parser.has_phone_form and not parser.sensors:
        raise UnknownPhoneIdError(
            "the website doesn't know this phone ID, or it has no sensors"
        )
    raise WebsiteError("the overview page has changed: no sensor list")


class _TableParser(HTMLParser):
    """The table whose header has a cell of class "timestamp"."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[tuple[list[str], list[list[str]]]] = []
        self._depth = 0
        self._header: list[str] | None = None
        self._rows: list[list[str]] = []
        self._row: list[tuple[str, str, str]] | None = None  # tag, class, text
        self._cell: list[str] | None = None
        self._cell_tag = ""
        self._cell_class = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._header, self._rows = None, []
        elif self._depth == 1 and tag == "tr":
            self._row = []
        elif self._depth == 1 and tag in ("th", "td") and self._row is not None:
            self._cell, self._cell_tag = [], tag
            self._cell_class = dict(attrs).get("class") or ""

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("th", "td") and self._cell is not None and self._row is not None:
            text = " ".join("".join(self._cell).split())
            self._row.append((self._cell_tag, self._cell_class, text))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row and all(cell[0] == "th" for cell in self._row):
                if "timestamp" in self._row[0][1].split():
                    self._header = [cell[2] for cell in self._row]
            elif self._row:
                self._rows.append([cell[2] for cell in self._row])
            self._row = None
        elif tag == "table" and self._depth:
            if self._depth == 1 and self._header is not None:
                self.tables.append((self._header, self._rows))
            self._depth -= 1


def parse_measurements(page: str) -> Table:
    """The measurement table of a device page (empty: no data in the range).

    Raises:
        WebsiteError: no measurement table, or rows that can't be read.
    """
    parser = _TableParser()
    parser.feed(page)
    parser.close()
    if not parser.tables:
        raise WebsiteError("the measurement page has changed: no table")
    header, cells = parser.tables[0]
    rows = []
    for row in cells:
        if len(row) != len(header):
            raise WebsiteError("the measurement page has changed: rows don't fit")
        try:
            time = page_time(row[0])
        except ValueError:
            raise WebsiteError(
                f"the measurement page has changed: time {row[0][:30]!r}"
            ) from None
        rows.append((time, row[1:]))
    # The date pickers' minimum (the page's script): how far back it goes
    match = _EARLIEST_DATE.search(page)
    stamp = _stamp(match[1]) if match else None
    earliest = datetime.fromtimestamp(stamp, UTC) if stamp is not None else None
    return Table(header[1:], rows, earliest)


# --- Clients ----------------------------------------------------------------


def _quiet(_text: str) -> None:
    """No progress lines."""


def _count(number: int, word: str, plural: str | None = None) -> str:
    return f"{number} {word if number == 1 else plural or word + 's'}"


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{round(seconds)} s"
    return f"{round(seconds / 60)} min"


class WebViewer:
    """The web viewer, one request at a time, at most one every `pause` seconds."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        pause: float = PAUSE,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        progress: Callable[[str], None] = _quiet,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """Use a session of its own (cookies), for the website only."""
        self._session = session
        self._url = url.rstrip("/")
        self._pause = pause
        self._sleep = sleep
        self._progress = progress
        self._clock = clock
        self._first: float | None = None  # the first request's start
        self._started: float | None = None  # the last request's start
        self.requests = 0
        self.planned = 0  # requests of the whole run, as far as known

    async def _request(
        self,
        method: str,
        path: str,
        label: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        referer: str | None = None,
    ) -> str:
        # From start to start: quick answers (e.g. a month with few
        # messages) don't make the requests come faster
        if self._started is not None:
            wait = self._started + self._pause - self._clock()
            if wait > 0:
                await self._sleep(wait)
        self._started = self._clock()
        if self._first is None:
            self._first = self._started
        self.requests += 1
        self._progress(f"Website {self.requests}/{self.planned}: {label}")
        headers = dict(BROWSER_HEADERS)
        if method == "POST":
            headers["Origin"] = self._url
        if referer is not None:
            headers["Referer"] = referer
        try:
            async with (
                asyncio.timeout(REQUEST_TIMEOUT),
                self._session.request(
                    method, self._url + path, params=params, data=data, headers=headers
                ) as response,
            ):
                if response.status in (403, 429):
                    raise RefusedError(
                        response.status, response.headers.get("Retry-After")
                    )
                if response.status != 200:
                    raise WebsiteError(f"the website answered HTTP {response.status}")
                return await response.text()
        except UnicodeDecodeError:
            raise WebsiteError("the website sent a page that can't be read") from None
        except TimeoutError:
            raise WebsiteError(
                f"the website didn't answer within {REQUEST_TIMEOUT} s"
            ) from None
        except aiohttp.ClientError as err:
            # Not the error text: it may hold the URL with the vendor ID
            raise WebsiteError(
                f"connection to the website failed ({type(err).__name__})"
            ) from None

    @property
    def elapsed(self) -> float:
        """Seconds from the first request's start to the last one's."""
        if self._first is None or self._started is None:
            return 0.0
        return self._started - self._first

    async def async_overview(self, phone_id: str) -> Overview:
        """The start page (cookies), then the phone's overview."""
        await self._request("GET", "/", "start page")
        page = await self._request(
            "POST",
            "/",
            "sensor overview",
            data={"phoneid": phone_id},
            referer=f"{self._url}/",
        )
        return parse_overview(page)

    def _details(self, overview: Overview, device_id: str) -> dict[str, str]:
        return {
            "deviceid": device_id,
            "vendorid": overview.vendor_id,
            "appbundle": overview.app_bundle,
        }

    async def async_device_page(self, overview: Overview, device_id: str) -> Table:
        """A device's page as the overview links it (today's values)."""
        page = await self._request(
            "GET",
            "/Home/MeasurementDetails",
            f"{overview.sensors.get(device_id) or device_id}, today's page",
            params=self._details(overview, device_id),
            referer=f"{self._url}/",
        )
        return parse_measurements(page)

    async def async_month(
        self, overview: Overview, device_id: str, month: date
    ) -> Table:
        """A device's values of one month (page time), as the form asks for it."""
        start, end = page_clock(month), page_clock(next_month(month))
        page = await self._request(
            "POST",
            "/Home/MeasurementDetails",
            f"{overview.sensors.get(device_id) or device_id}, {month:%Y-%m}",
            data={
                **self._details(overview, device_id),
                # The form's epochs are its times read as UTC
                "fromepoch": str(int(start.timestamp())),
                "toepoch": str(int(end.timestamp())),
                "from": start.strftime(_FORM_TIME),
                "to": end.strftime(_FORM_TIME),
                "area": "month",
            },
            referer=f"{self._url}/Home/MeasurementDetails",
        )
        return parse_measurements(page)


async def async_last_measurements(
    session: aiohttp.ClientSession, url: str, device_ids: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The last measurement of each device from the documented API, one request."""
    try:
        async with (
            asyncio.timeout(REQUEST_TIMEOUT),
            session.post(url, json={"deviceids": ",".join(device_ids)}) as response,
        ):
            if response.status == 429:
                raise ApiError("the API wants fewer requests (HTTP 429): try later")
            if response.status != 200:
                raise ApiError(f"the API answered HTTP {response.status}")
            body = await response.json(content_type=None)
    except TimeoutError:
        raise ApiError(f"the API didn't answer within {REQUEST_TIMEOUT} s") from None
    except (aiohttp.ClientError, ValueError) as err:
        raise ApiError(f"the API request failed ({type(err).__name__})") from None
    if not isinstance(body, dict) or not body.get("success"):
        raise ApiError("the API reported an error")
    return {
        device["deviceid"].upper(): device["measurement"]
        for device in body.get("devices") or []
        if isinstance(device, dict)
        and isinstance(device.get("deviceid"), str)
        and isinstance(device.get("measurement"), dict)
    }


class HomeAssistant:
    """Home Assistant's WebSocket API."""

    def __init__(self, websocket: aiohttp.ClientWebSocketResponse) -> None:
        """Use a connection that is authenticated."""
        self._websocket = websocket
        self._id = 0

    @classmethod
    async def async_connect(
        cls, session: aiohttp.ClientSession, url: str, token: str
    ) -> HomeAssistant:
        """Connect and authenticate."""
        try:
            websocket = await session.ws_connect(
                url.rstrip("/") + "/api/websocket", max_msg_size=0
            )
        except (aiohttp.ClientError, OSError) as err:
            raise HomeAssistantError(
                f"can't connect to Home Assistant at {url} ({type(err).__name__})"
            ) from None
        client = cls(websocket)
        try:
            if (await client._receive()).get("type") != "auth_required":
                raise HomeAssistantError("unexpected answer from Home Assistant")
            await websocket.send_json({"type": "auth", "access_token": token})
            if (await client._receive()).get("type") != "auth_ok":
                raise HomeAssistantError("Home Assistant refused the token")
        except BaseException:
            await websocket.close()
            raise
        return client

    async def _receive(self) -> dict[str, Any]:
        message = await self._websocket.receive()
        if message.type is not aiohttp.WSMsgType.TEXT:
            raise HomeAssistantError("Home Assistant closed the connection")
        return message.json()

    async def async_command(self, command: str, **fields: Any) -> Any:
        """Send a command and return its result."""
        self._id += 1
        try:
            await self._websocket.send_json({"id": self._id, "type": command, **fields})
        except (aiohttp.ClientConnectionError, ConnectionResetError):
            raise HomeAssistantError("Home Assistant closed the connection") from None
        while True:
            message = await self._receive()
            if message.get("id") == self._id and message.get("type") == "result":
                break
        if not message.get("success"):
            error = (message.get("error") or {}).get("message", "failed")
            raise HomeAssistantError(f"Home Assistant: {command}: {error}")
        return message.get("result")

    async def async_close(self) -> None:
        """Close the connection."""
        await self._websocket.close()


@contextlib.asynccontextmanager
async def _home_assistant(
    session: aiohttp.ClientSession, options: Options
) -> AsyncIterator[HomeAssistant]:
    """A connection to Home Assistant for one part of the run.

    Not kept open while the website is read: Home Assistant closes a
    connection that doesn't answer its pings within 55 s + 27 s, and aiohttp
    answers them only while it reads from the connection.
    """
    hass = await HomeAssistant.async_connect(session, options.ha_url, options.token)
    try:
        yield hass
    finally:
        await hass.async_close()


# --- Columns, time offset, hourly values -------------------------------------


@dataclass(frozen=True)
class ColumnCheck:
    """Which column holds which API value, and the page's time offset."""

    columns: dict[int, str]  # column index -> API key
    offset: timedelta  # page time - UTC
    time_field: str  # the API field the page shows: "ts" (measured) or "c"


def _stamp(value: Any) -> int | None:
    """An API time in whole seconds since 1970: also as text or with decimals."""
    number = _number(value)
    return int(number) if number is not None and 0 <= number < 2**32 else None


def _number(value: Any) -> float | None:
    """An API value as a number: the cloud sends wind speeds as text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _match_columns(
    cells: list[str], measurement: dict[str, float], keys: list[str]
) -> dict[int, str] | None:
    """The columns of a row holding these API values (None: not this reading)."""
    units = {api_unit(key) for key in keys}
    columns: dict[int, str] = {}
    for index, cell in enumerate(cells):
        if (parsed := parse_value(cell)) is None or parsed[1] not in units:
            continue
        value, unit = parsed
        key = next(
            (
                key
                for key in keys
                if key not in columns.values()
                and api_unit(key) == unit
                and abs(measurement[key] - value) < VALUE_TOLERANCE
            ),
            None,
        )
        if key is None:
            return None
        columns[index] = key
    return columns or None


def check_columns(table: Table, measurement: dict[str, Any]) -> ColumnCheck | None:
    """Find the API's last reading among the rows: columns and time offset.

    The reading's row is a row at its time plus a whole number of quarter
    hours (at most 14 hours) whose values are the API's. Stable values can
    repeat, so rows at several offsets are possible: a single one at whole
    hours wins. None: no such row, or no single one.
    """
    derived = {
        key: number * factor
        for key, (source, factor) in DERIVED.items()
        if (number := _number(measurement.get(source))) is not None
    }
    numbers = {
        key: number
        for key, value in {**measurement, **derived}.items()
        if api_unit(key) is not None and (number := _number(value)) is not None
    }
    keys = sorted(
        numbers,
        key=lambda key: KEY_ORDER.index(key) if key in KEY_ORDER else len(KEY_ORDER),
    )
    for time_field in ("ts", "c"):
        stamp = _stamp(measurement.get(time_field))
        if not keys or stamp is None:
            continue
        utc = datetime.fromtimestamp(stamp, UTC)
        found = {}
        for time, cells in table.rows:
            delta = int((time - utc).total_seconds())
            if delta % 900 or abs(delta) > MAX_OFFSET:
                continue
            if (columns := _match_columns(cells, numbers, keys)) is not None:
                found.setdefault(delta, columns)
        if len(found) > 1:
            # None at whole hours: still found, so the arrival time isn't tried
            whole = {delta: found[delta] for delta in found if delta % 3600 == 0}
            found = whole or found
        if len(found) == 1:
            ((delta, columns),) = found.items()
            return ColumnCheck(columns, timedelta(seconds=delta), time_field)
        if found:
            return None
    return None


@dataclass(frozen=True)
class Stat:
    """An hour's mean, min and max."""

    mean: float
    min: float
    max: float


def hourly_statistics(
    samples: list[tuple[datetime, float]], hold: timedelta, *, circular: bool = False
) -> dict[datetime, Stat]:
    """Hourly statistics as Home Assistant compiles them from states.

    Home Assistant computes a time-weighted mean, min and max for every 5
    minutes (each value holds until the next; the value before the window
    counts from its start), then the hour's mean as the average of its 5-minute
    means, min and max over theirs. A value holds at most `hold` (the sensor
    stopped sending): a window after that has no statistics, as Home Assistant
    has none while the entity is unavailable.

    Angles (`circular`): the mean is the direction of the time-weighted sum of
    unit vectors, for 5 minutes as for the hour (Home Assistant weights its
    5-minute directions with their vector lengths, which adds up the same).
    """
    if not samples:
        return {}
    samples = sorted(samples)
    windows: dict[datetime, list[tuple[complex, float, float]]] = {}
    start = samples[0][0]
    window = start - timedelta(
        minutes=start.minute % 5, seconds=start.second, microseconds=start.microsecond
    )
    end = samples[-1][0] + hold
    index = 0
    carried: tuple[datetime, float] | None = None
    while window < end:
        window_end = window + WINDOW
        inside = []
        while index < len(samples) and samples[index][0] < window_end:
            inside.append(samples[index])
            index += 1
        if carried is not None and carried[0] + hold <= window:
            carried = None
        states = ([(window, carried[1])] if carried else []) + inside
        if states:
            weighted = [
                (value, (until - time).total_seconds())
                for (time, value), (until, _) in zip(
                    states, [*states[1:], (window_end, 0.0)], strict=True
                )
            ]
            values = [value for _, value in states]
            windows.setdefault(window.replace(minute=0), []).append(
                (_window_mean(weighted, circular), min(values), max(values))
            )
        if inside:
            carried = inside[-1]
        window = window_end
    return {
        hour: Stat(
            _hour_mean([mean for mean, _, _ in stats], circular),
            min(low for _, low, _ in stats),
            max(high for _, _, high in stats),
        )
        for hour, stats in windows.items()
    }


def _window_mean(weighted: list[tuple[float, float]], circular: bool) -> complex:
    """A time-weighted mean: a number, or for angles the sum of their vectors."""
    if circular:
        return sum(
            seconds * cmath.rect(1.0, math.radians(value))
            for value, seconds in weighted
        )
    return sum(value * seconds for value, seconds in weighted) / sum(
        seconds for _, seconds in weighted
    )


def _hour_mean(means: list[complex], circular: bool) -> float:
    if circular:
        return math.degrees(cmath.phase(sum(means))) % 360
    return statistics.fmean(mean.real for mean in means)


def total_chain(
    samples: list[tuple[datetime, float]],
) -> list[tuple[datetime, float, float]]:
    """The cloud's totals with a running sum, as Home Assistant sums them.

    Each total adds its rise to the sum; a total below 90 % of the one before
    starts a new cycle (the counter restarted) and adds itself, as Home
    Assistant compiles a total_increasing sensor. The sum starts at 0.
    Returns (time, total, sum), oldest first.
    """
    chain = []
    running = 0.0
    previous: float | None = None
    for time, total in sorted(samples):
        if previous is not None:
            running += _rise(previous, total)
        chain.append((time, total, running))
        previous = total
    return chain


def _rise(previous: float, total: float) -> float:
    """What a total adds to the sum after the one before."""
    return total if total < RESET_RATIO * previous else total - previous


def _chain_at(
    chain: list[tuple[datetime, float, float]], moment: datetime
) -> tuple[datetime, float, float] | None:
    """The chain's last point before a moment."""
    index = bisect.bisect_left(chain, moment, key=lambda point: point[0])
    return chain[index - 1] if index else None


def hourly_totals(
    chain: list[tuple[datetime, float, float]], end: datetime
) -> dict[datetime, tuple[float, float]]:
    """Each hour's total at its end and the sum then, from the first to `end`.

    A total holds until the next: a rain gauge sends now and then (days
    apart while dry), and Home Assistant keeps its last state meanwhile.
    """
    hours: dict[datetime, tuple[float, float]] = {}
    if not chain:
        return hours
    hour = chain[0][0].replace(minute=0, second=0, microsecond=0)
    while hour < end:
        point = _chain_at(chain, hour + HOUR)
        assert point is not None
        hours[hour] = point[1:]
        hour += HOUR
    return hours


def hold_time(times: list[datetime]) -> timedelta:
    """How long a reading counts: 6 times the sensor's usual send interval."""
    gaps = [
        (later - earlier).total_seconds()
        for earlier, later in itertools.pairwise(times)
        if later > earlier
    ]
    return timedelta(seconds=HOLD_PERIODS * statistics.median(gaps or [420.0]))


# --- The run ------------------------------------------------------------------


@dataclass
class Options:
    """What to compare."""

    ha_url: str
    token: str
    phone_id: str
    web_url: str = WEB_URL
    api_url: str = API_URL
    first_month: date | None = None
    last_month: date | None = None
    devices: frozenset[str] = frozenset()  # empty: all
    pause: float = PAUSE
    tolerances: dict[str, float] = field(
        default_factory=lambda: dict(DEFAULT_TOLERANCES)
    )


@dataclass(frozen=True)
class Hold:
    """Of a sum (rain): one of Home Assistant's hours an overwrite would make negative."""

    hour: datetime
    rain: float  # what the hour would get: below 0
    total: float  # Home Assistant's total at its end
    before: float  # the cloud's total at the end of the imported hour before


@dataclass
class Entity:
    """An entity of the integration with statistics, and its comparison."""

    entity_id: str
    device_id: str
    key: str
    unit: str
    unit_class: str | None = None
    ha_unit: str | None = None  # of its statistics, if convertible
    conversion: tuple[float, float] = (1.0, 0.0)  # factor, offset to ha_unit
    metadata: dict[str, Any] = field(default_factory=dict)  # Home Assistant's
    missing_hours: dict[datetime, Stat] = field(default_factory=dict)  # cloud's
    same: int = 0
    differs: int = 0
    ha_only: int = 0
    differences: list[tuple[datetime, Stat, Stat]] = field(default_factory=list)
    # Sums (rain): the cloud's totals with their running sum, up to `covered`,
    # and Home Assistant's hourly total and sum, in the cloud's unit
    chain: list[tuple[datetime, float, float]] = field(default_factory=list)
    covered: datetime | None = None
    ha_totals: dict[datetime, tuple[float, float]] = field(default_factory=dict)
    # Its hours after the compared ones (not compared yet), if some differ
    ha_recent: dict[datetime, tuple[float, float]] = field(default_factory=dict)
    hold: Hold | None = None  # why its hours that differ aren't overwritten

    @property
    def missing(self) -> int:
        """The hours the cloud has and Home Assistant doesn't."""
        return len(self.missing_hours)


@dataclass
class Device:
    """A device as read from the website."""

    device_id: str
    name: str
    entities: list[Entity]
    months: list[date] = field(default_factory=list)
    rows: dict[datetime, list[str]] = field(default_factory=dict)  # page time
    columns: list[str] = field(default_factory=list)
    check: ColumnCheck | None = None
    unreadable: Counter[str] = field(default_factory=Counter)  # by cell text
    flips_from_rain: bool = False  # the API's flip count is its total / 0.258
    earliest: datetime | None = None  # page clock: the oldest date its page offers
    oldest_month_empty: bool = False  # no data in the oldest month read


@dataclass
class Report:
    """The result of a run."""

    time_zone: tzinfo
    until: datetime
    tolerances: dict[str, float]
    entities: list[Entity] = field(default_factory=list)
    devices: list[Device] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    requests: int = 0
    web_seconds: float = 0.0  # from the first website request to the last
    refusal: str | None = None  # why the website stopped the reading
    # After a refusal: the devices not read to their end, each with the
    # newest month it still needs
    unread: dict[str, date] = field(default_factory=dict)
    offset: timedelta | None = None
    time_field: str = "ts"
    compared: tuple[datetime, datetime] | None = None  # first hour, end (UTC)
    ha_version: tuple[int, int] | None = None  # year, month; None: unknown
    # Pages without the API's last reading, with that reading: for a bug report
    unchecked: list[tuple[Device, dict[str, Any]]] = field(default_factory=list)


async def async_report(
    options: Options,
    *,
    now: datetime | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    progress: Callable[[str], None] = _quiet,
    clock: Callable[[], float] = monotonic,
) -> Report:
    """Compare the cloud's history with Home Assistant's statistics.

    Raises:
        StopError: Home Assistant, the API or the website failed.
    """
    now = now or datetime.now(UTC)
    until = now.replace(minute=0, second=0, microsecond=0) - timedelta(
        hours=RECENT_HOURS
    )
    async with aiohttp.ClientSession() as session:
        progress("Home Assistant: reading entities and statistics")
        async with _home_assistant(session, options) as hass:
            report = await _async_read_home_assistant(hass, options, until)
        devices = _devices(report)
        progress(
            f"Home Assistant: {_count(len(report.entities), 'entity', 'entities')}"
            f" of {_count(len(devices), 'sensor')} to compare,"
            f" {len(report.skipped)} left out"
        )
        if devices:
            await _async_read_website(
                session, options, report, devices, now, sleep, progress, clock
            )
            _apply_offset(report, devices)
        if devices:
            progress(
                f"Comparing {_count(len(report.entities), 'entity', 'entities')}"
                " with Home Assistant's hours"
            )
            async with _home_assistant(session, options) as hass:
                await _async_compare(hass, report, devices, now)
    return report


async def _async_read_home_assistant(
    hass: HomeAssistant, options: Options, until: datetime
) -> Report:
    """The integration's entities that have statistics with a mean."""
    config = await hass.async_command("get_config")
    try:
        time_zone: tzinfo = ZoneInfo(config.get("time_zone") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        time_zone = UTC
    report = Report(time_zone, until, options.tolerances)
    report.ha_version = ha_version(config.get("version"))
    entries = await hass.async_command("config/entity_registry/list")
    candidates: list[Entity] = []
    for entry in entries:
        if entry.get("platform") != "mobile_alerts":
            continue
        match = _UNIQUE_ID.fullmatch(entry.get("unique_id") or "")
        if match is None:
            continue
        device_id, key = match[1].upper(), match[2]
        if options.devices and device_id not in options.devices:
            continue
        entity_id = entry["entity_id"]
        if (unit := MEAN_KEYS.get(key) or SUM_KEYS.get(key)) is None:
            continue
        if entry.get("disabled_by"):
            report.skipped.append(f"{entity_id}: disabled")
        else:
            candidates.append(Entity(entity_id, device_id, key, unit))
    if not candidates:
        return report
    metadata = {
        item["statistic_id"]: item
        for item in await hass.async_command(
            "recorder/get_statistics_metadata",
            statistic_ids=[entity.entity_id for entity in candidates],
        )
    }
    for entity in candidates:
        item = metadata.get(entity.entity_id)
        unit = item and item.get("statistics_unit_of_measurement")
        mean_type = item and item.get("mean_type", 1 if item.get("has_mean") else 0)
        if item is None:
            report.skipped.append(f"{entity.entity_id}: no statistics in HA yet")
        elif entity.key in SUM_KEYS and not (item.get("has_sum") and mean_type == 0):
            report.skipped.append(f"{entity.entity_id}: not a sum in HA")
        elif entity.key in MEAN_KEYS and item.get("has_sum"):
            report.skipped.append(f"{entity.entity_id}: a sum in HA")
        elif entity.key in MEAN_KEYS and mean_type != 1:
            report.skipped.append(f"{entity.entity_id}: not an arithmetic mean in HA")
        else:
            unit_class, units = CONVERTIBLE.get(
                entity.unit, (None, {entity.unit: (1.0, 0.0)})
            )
            if unit not in units:
                report.skipped.append(
                    f"{entity.entity_id}: unit {unit} in HA, not convertible"
                    f" from the cloud's {entity.unit}"
                )
            else:
                entity.unit_class, entity.ha_unit = unit_class, unit
                entity.conversion = units[unit]
                entity.metadata = item
                report.entities.append(entity)
    return report


def _devices(report: Report) -> dict[str, Device]:
    devices: dict[str, Device] = {}
    for entity in report.entities:
        devices.setdefault(
            entity.device_id, Device(entity.device_id, "", [])
        ).entities.append(entity)
    return devices


async def _async_read_website(
    session: aiohttp.ClientSession,
    options: Options,
    report: Report,
    devices: dict[str, Device],
    now: datetime,
    sleep: Callable[[float], Awaitable[Any]],
    progress: Callable[[str], None],
    clock: Callable[[], float],
) -> None:
    """The overview, then per device its page and its months."""
    progress(f"API: last readings of {_count(len(devices), 'sensor')}")
    measurements = await async_last_measurements(
        session, options.api_url, list(devices)
    )
    async with aiohttp.ClientSession() as web_session:
        viewer = WebViewer(
            web_session, options.web_url, options.pause, sleep, progress, clock
        )
        viewer.planned = 2
        try:
            overview = await viewer.async_overview(options.phone_id)
            to_read: list[tuple[Device, dict[str, Any]]] = []
            for device_id, device in list(devices.items()):
                device.name = (
                    overview.sensors.get(device_id) or device.entities[0].entity_id
                )
                if device_id not in overview.sensors:
                    why: str | None = "not on this phone ID"
                elif (measurement := measurements.get(device_id)) is None:
                    why = "the API has no reading"
                elif not _months(device_id, measurement, options, now, EARLIEST):
                    why = "no data in the range"
                else:
                    to_read.append((device, measurement))
                    continue
                _skip(report, devices, device_id, why)
                progress(f"  {device.name}: left out, {why}")
            remaining = sum(
                1 + _estimate(device.device_id, measurement, options, now)
                for device, measurement in to_read
            )
            viewer.planned = viewer.requests + remaining
            if to_read:
                progress(
                    f"Website: {_count(len(to_read), 'sensor')},"
                    f" {_count(remaining, 'request')}, one every"
                    f" {options.pause:g} s (about"
                    # A month page takes about 1 s to come
                    f" {_duration(remaining * max(options.pause, 1))})"
                )
            results, refusal, report.unread = await _async_read_devices(
                viewer, overview, to_read, options, now
            )
            if refusal:
                report.refusal = str(refusal)
                progress(f"Website: stopped, {refusal}; comparing what was read")
            for device, measurement in to_read:
                if why := results[device.device_id]:
                    _skip(report, devices, device.device_id, why)
                    progress(f"  {device.name}: left out, {why}")
                    if why == UNCHECKED:
                        report.unchecked.append((device, measurement))
                else:
                    progress(f"  {device.name}: {_count(len(device.rows), 'message')}")
        finally:
            report.requests = viewer.requests
            report.web_seconds = viewer.elapsed


@dataclass
class _Reading:
    """A device being read: its months still to read and its pages so far."""

    device: Device
    measurement: dict[str, Any]
    months: list[date]  # newest first
    estimate: int
    tables: list[Table]
    done: bool = False  # read to its end


async def _async_read_devices(
    viewer: WebViewer,
    overview: Overview,
    to_read: list[tuple[Device, dict[str, Any]]],
    options: Options,
    now: datetime,
) -> tuple[dict[str, str | None], RefusedError | None, dict[str, date]]:
    """The devices' pages, their months and column checks.

    As a browser: a device's page first (today), then its months back. Not
    only as far as the page offers (its earliest date is only reported): to
    the first month without data, except the newest (a month that has just
    begun); with --from, every month back to it.

    The months in turns: each device's newest, then each one's next, and so
    on. So the requests for one sensor are spread over the run, and when the
    website refuses one, every device read so far has its newest months: no
    more requests then, the devices keep what was read.

    Returns why each device is left out (None: it isn't), the refusal, and
    after a refusal the devices not read to their end, each with the newest
    month it still needs (to read on in another run).
    """
    results: dict[str, str | None] = {}
    readings = []
    refusal = None
    try:
        for device, measurement in to_read:
            months = _months(device.device_id, measurement, options, now, EARLIEST)
            if not months:
                results[device.device_id] = "no data in the range"
                continue
            table = await viewer.async_device_page(overview, device.device_id)
            device.earliest = table.earliest
            device.months = []
            estimate = _estimate(device.device_id, measurement, options, now)
            readings.append(_Reading(device, measurement, months, estimate, [table]))
        turn = list(readings)
        while turn:
            for reading in list(turn):
                device, month = reading.device, reading.months[0]
                if len(device.months) >= reading.estimate:
                    viewer.planned += 1
                table = await viewer.async_month(overview, device.device_id, month)
                reading.months.pop(0)
                reading.tables.append(table)
                device.months.append(month)
                ended = (
                    options.first_month is None
                    and len(device.months) > 1
                    and not _has_data(table, month)
                )  # before the sensor sent (or a month it didn't)
                if ended or not reading.months:
                    viewer.planned -= max(0, reading.estimate - len(device.months))
                    reading.done = True
                    turn.remove(reading)
    except RefusedError as err:
        refusal = err
    for reading in readings:
        if not reading.device.months:
            continue
        try:
            why = await _async_check(viewer, overview, reading, now, refusal is None)
        except RefusedError as err:
            refusal = err
            why = await _async_check(viewer, overview, reading, now, False)
        results[reading.device.device_id] = why
    unread: dict[str, date] = {}
    for device, measurement in to_read:
        why = results.setdefault(device.device_id, NOT_READ)
        if why in (NOT_READ, NOT_CHECKED):  # from its newest month
            unread[device.device_id] = _months(
                device.device_id, measurement, options, now, EARLIEST
            )[0]
    for reading in readings:
        if not reading.done and results[reading.device.device_id] is None:
            unread[reading.device.device_id] = reading.months[0]
    return results, refusal, unread


async def _async_check(
    viewer: WebViewer,
    overview: Overview,
    reading: _Reading,
    now: datetime,
    more: bool = True,
) -> str | None:
    """A device's column check on its pages; why it's left out.

    `more`: whether it may read more months for the check.
    """
    device, measurement, tables = reading.device, reading.measurement, reading.tables
    device.oldest_month_empty = not _has_data(tables[-1], device.months[-1])
    same = _combine(device, tables, measurement)
    # The last reading's row not found: it's on a month not read (e.g. with
    # --to). Its UTC month first, then those up to MAX_OFFSET away (the page
    # clock's offset isn't known yet: at a month's end, the next month)
    seen = _last_seen(measurement)
    near = {
        (seen + timedelta(seconds=seconds)).date().replace(day=1)
        for seconds in (-MAX_OFFSET, MAX_OFFSET)
    }
    for month in dict.fromkeys([seen.date().replace(day=1), *sorted(near)]):
        if not same or device.check is not None or not more:
            break
        if month in device.months or month > now.date().replace(day=1):
            continue
        viewer.planned += 1
        tables.append(await viewer.async_month(overview, device.device_id, month))
        same = _combine(device, tables, measurement)
    if not same:
        return "its pages have different columns"
    if device.check is None:
        return UNCHECKED if more else NOT_CHECKED
    rain, flips = (_number(measurement.get(key)) for key in ("r", "rf"))
    device.flips_from_rain = (
        rain is not None and flips is not None and round(rain / RAIN_PER_FLIP) == flips
    )
    return None


def _has_data(table: Table, month: date) -> bool:
    """Whether a month's page has rows of that month."""
    start, end = page_clock(month), page_clock(next_month(month))
    return any(start <= time < end for time, _ in table.rows)


def _combine(device: Device, tables: list[Table], measurement: dict[str, Any]) -> bool:
    """A device's rows from its pages, and the column check.

    False: the pages with rows have different columns, so one column check
    can't hold for all of them.
    """
    with_rows = [table for table in tables if table.rows]
    device.columns = (with_rows or tables)[0].columns
    if any(table.columns != device.columns for table in with_rows):
        return False
    device.rows = {}
    for table in with_rows:
        for time, cells in table.rows:
            device.rows.setdefault(time, cells)
    device.check = check_columns(
        Table(device.columns, sorted(device.rows.items(), reverse=True)), measurement
    )
    return True


def _last_seen(measurement: dict[str, Any]) -> datetime:
    return datetime.fromtimestamp(_stamp(measurement.get("ts")) or 0, UTC)


def _months(
    device_id: str,
    measurement: dict[str, Any],
    options: Options,
    now: datetime,
    earliest: date,
) -> list[date]:
    """The months (page time) to read of a device, newest first, back to earliest's."""
    first = earliest.replace(day=1)
    if options.first_month:
        first = max(first, options.first_month)
    last = now.date().replace(day=1)
    if options.last_month:
        last = min(last, options.last_month)
    # Nothing after its last reading: the latest month (page time) it can be in
    latest = (
        (_last_seen(measurement) + timedelta(seconds=MAX_OFFSET)).date().replace(day=1)
    )
    return months_between(first, min(last, latest))


def _estimate(
    device_id: str, measurement: dict[str, Any], options: Options, now: datetime
) -> int:
    """The months to read of a device: with --from, all back to it.

    Without: as the website states, and the month before, without data, that
    ends the reading.
    """
    if options.first_month:
        return len(_months(device_id, measurement, options, now, EARLIEST))
    stated = _months(device_id, measurement, options, now, oldest_month(device_id, now))
    return len(stated) + 1


def _skip(report: Report, devices: dict[str, Device], device_id: str, why: str) -> None:
    device = devices.pop(device_id)
    for entity in device.entities:
        report.entities.remove(entity)
        report.skipped.append(f"{entity.entity_id}: {why}")


def _apply_offset(report: Report, devices: dict[str, Device]) -> None:
    """The page time offset most devices agree on; the others are skipped."""
    offsets = [device.check.offset for device in devices.values() if device.check]
    if not offsets:
        return
    report.offset = statistics.mode(offsets)
    for device_id, device in list(devices.items()):
        assert device.check is not None
        if device.check.offset != report.offset:
            _skip(report, devices, device_id, "its page times differ from the others")
    report.devices = list(devices.values())
    report.time_field = statistics.mode(
        device.check.time_field for device in report.devices if device.check
    )


async def _async_compare(
    hass: HomeAssistant, report: Report, devices: dict[str, Device], now: datetime
) -> None:
    """Hourly values from the pages, compared with Home Assistant's."""
    assert report.offset is not None
    for device in devices.values():
        assert device.check is not None
        times = sorted(device.rows)
        hold = hold_time(times)
        # The range's months on the page clock. Where the data starts later
        # (the cloud's oldest, a new sensor, a rain gauge while dry): means
        # from the first whole hour, as the hour before lacks what came
        # before the first message; totals (rain) from the first message's
        # hour, as a total at the hour's end is exact
        begin = page_clock(device.months[-1]) - report.offset
        first = times[0] - report.offset
        start = _whole_hour(first) if first - begin > hold else begin
        sum_start = first.replace(minute=0, second=0, microsecond=0)
        # The earliest hour any of its entities is compared from
        first_hour = min(
            sum_start if entity.key in SUM_KEYS else start for entity in device.entities
        )
        end = min(
            page_clock(next_month(device.months[0])) - report.offset, report.until
        )
        end = max(end, first_hour)  # in a month's first hours: none of it yet
        report.compared = (
            (min(first_hour, report.compared[0]), max(end, report.compared[1]))
            if report.compared
            else (first_hour, end)
        )
        samples: dict[str, list[tuple[datetime, float]]] = {}
        for time in times:
            utc = time - report.offset
            cells = device.rows[time]
            for index, key in device.check.columns.items():
                parsed = parse_value(cells[index])
                if parsed is None or parsed[1] != api_unit(key):
                    device.unreadable[cells[index]] += 1  # e.g. a sensor error
                else:
                    samples.setdefault(key, []).append((utc, parsed[0]))
        if device.flips_from_rain and "r" in samples:
            # The page rounds the total; the flips give it exactly, as the API
            flips = [
                (time, round(total / RAIN_PER_FLIP)) for time, total in samples["r"]
            ]
            samples["rf"] = flips
            samples["r"] = [
                (time, round(count * RAIN_PER_FLIP, 3)) for time, count in flips
            ]
        for entity in list(device.entities):
            if entity.key not in device.check.columns.values() and not (
                entity.key == "rf" and "rf" in samples
            ):
                _drop(report, entity, "no column on the page has its values")
                continue
            if entity.key in SUM_KEYS:
                # Home Assistant's hours to continue from: also those before
                # the range, back to the earliest the website offers
                oldest = (
                    device.earliest - report.offset
                    if device.earliest
                    else oldest_data(device.device_id, now)
                )
                span = min(sum_start, _whole_hour(oldest))
                entity.chain = total_chain(
                    [
                        (time, total)
                        for time, total in samples.get(entity.key, [])
                        if time < end
                    ]
                )
                entity.covered = end
                entity.ha_totals = await _async_ha_totals(
                    hass, entity, span, report.until
                )
                if not entity.ha_totals:
                    _drop(report, entity, "no hours in HA to continue its sum from")
                    continue
                cloud = {
                    hour: Stat(total, total, total)
                    for hour, (total, _) in hourly_totals(entity.chain, end).items()
                    if sum_start <= hour
                }
                ha = {
                    hour: Stat(total, total, total)
                    for hour, (total, _) in entity.ha_totals.items()
                    if sum_start <= hour < end
                }
            else:
                cloud = {
                    hour: stat
                    for hour, stat in hourly_statistics(
                        samples.get(entity.key, []),
                        hold,
                        circular=entity.key in ANGLE_KEYS,
                    ).items()
                    if start <= hour < end
                }
                ha = await _async_ha_hours(hass, entity, start, end)
            _compare(entity, cloud, ha, report.tolerances[entity.unit])
            if entity.key in SUM_KEYS and entity.differences:
                # Home Assistant's later hours, e.g. its first after a time it
                # wasn't running: an overwrite mustn't make their rain negative
                entity.ha_recent = await _async_ha_totals(
                    hass, entity, report.until, now
                )
                entity.hold = overwrite_hold(entity)


def _whole_hour(moment: datetime) -> datetime:
    """The first whole hour at or after a moment."""
    hour = moment.replace(minute=0, second=0, microsecond=0)
    return hour if hour == moment else hour + HOUR


def _drop(report: Report, entity: Entity, why: str) -> None:
    report.entities.remove(entity)
    report.skipped.append(f"{entity.entity_id}: {why}")


async def _async_ha_rows(
    hass: HomeAssistant,
    entity: Entity,
    start: datetime,
    until: datetime,
    types: list[str],
) -> list[dict[str, Any]]:
    """Home Assistant's hourly statistics of an entity, in the cloud's unit."""
    query: dict[str, Any] = {
        "start_time": start.isoformat(),
        "end_time": until.isoformat(),
        "statistic_ids": [entity.entity_id],
        "period": "hour",
        "types": types,
    }
    if entity.unit_class:
        query["units"] = {entity.unit_class: entity.unit}
    result = await hass.async_command("recorder/statistics_during_period", **query)
    return [
        row
        for row in result.get(entity.entity_id, [])
        if None not in (row.get(name) for name in types)
    ]


async def _async_ha_hours(
    hass: HomeAssistant, entity: Entity, start: datetime, until: datetime
) -> dict[datetime, Stat]:
    """Home Assistant's hourly mean, min and max of an entity."""
    rows = await _async_ha_rows(hass, entity, start, until, ["mean", "min", "max"])
    return {
        _time(row["start"]): Stat(row["mean"], row["min"], row["max"]) for row in rows
    }


async def _async_ha_totals(
    hass: HomeAssistant, entity: Entity, start: datetime, until: datetime
) -> dict[datetime, tuple[float, float]]:
    """Home Assistant's hourly total and sum of an entity (rain)."""
    rows = await _async_ha_rows(hass, entity, start, until, ["state", "sum"])
    return {_time(row["start"]): (row["state"], row["sum"]) for row in rows}


def _time(value: float | str) -> datetime:
    """A statistics time: milliseconds since 1970, or ISO text (older versions)."""
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC)
    return datetime.fromisoformat(value).astimezone(UTC)


def _compare(
    entity: Entity,
    cloud: dict[datetime, Stat],
    ha: dict[datetime, Stat],
    tolerance: float,
) -> None:
    for hour in sorted(cloud.keys() | ha.keys()):
        ours, theirs = cloud.get(hour), ha.get(hour)
        if theirs is None:
            entity.missing_hours[hour] = ours
        elif ours is None:
            entity.ha_only += 1
        elif all(
            _difference(ours, theirs, part, entity.key in ANGLE_KEYS) <= tolerance
            for part in ("mean", "min", "max")
        ):
            entity.same += 1
        else:
            entity.differs += 1
            entity.differences.append((hour, ours, theirs))


def _difference(ours: Stat, theirs: Stat, part: str, angle: bool) -> float:
    """The difference of a mean, min or max; of mean angles the smaller way round."""
    difference = abs(getattr(ours, part) - getattr(theirs, part))
    if angle and part == "mean":
        return min(difference, 360 - difference)
    return difference


def largest_difference(item: tuple[datetime, Stat, Stat], angle: bool = False) -> float:
    """The largest difference of mean, min and max."""
    _, ours, theirs = item
    return max(
        _difference(ours, theirs, part, angle) for part in ("mean", "min", "max")
    )


# --- Import -------------------------------------------------------------------


IMPORT_CHUNK = 500  # hours per import request (a month of one entity: 2)
# The import takes mean_type and unit_class from this version on; older ones
# refuse them, although they list them with the metadata (mean_type from
# 2025.4, next to has_mean, which those imports require)
NEW_IMPORT = (2025, 11)


def ha_version(text: Any) -> tuple[int, int] | None:
    """Home Assistant's version as (year, month), e.g. "2025.3.4": (2025, 3)."""
    match = re.match(r"(\d+)\.(\d+)", text) if isinstance(text, str) else None
    return (int(match[1]), int(match[2])) if match else None


def import_metadata(
    entity: Entity, version: tuple[int, int] | None = None
) -> dict[str, Any]:
    """Home Assistant's own metadata of an entity, as the import wants it.

    An import replaces the metadata, so it gets back what Home Assistant has:
    nothing changes. Only the fields this Home Assistant version takes:
    `mean_type` and `unit_class` from 2025.11 (or if the version is
    unknown), `has_mean` before.
    """
    item = entity.metadata
    metadata: dict[str, Any] = {
        "has_sum": bool(item.get("has_sum")),
        "name": item.get("name"),
        "source": item.get("source") or "recorder",
        "statistic_id": entity.entity_id,
        "unit_of_measurement": item.get("statistics_unit_of_measurement"),
    }
    new = version is None or version >= NEW_IMPORT
    if "mean_type" in item and new:
        metadata["mean_type"] = item["mean_type"]
    else:
        metadata["has_mean"] = bool(item.get("has_mean", item.get("mean_type") == 1))
    if "unit_class" in item and new:
        metadata["unit_class"] = item["unit_class"]
    return metadata


def hours_to_import(entity: Entity, overwrite: bool = False) -> dict[datetime, Stat]:
    """The cloud's hours to import: missing ones; those that differ if `overwrite`.

    Not those that differ of a sum on hold (see `overwrite_hold`).
    """
    hours = dict(entity.missing_hours)
    if overwrite and entity.hold is None:
        hours |= {hour: ours for hour, ours, _ in entity.differences}
    return hours


def held_hours(entity: Entity) -> list[datetime]:
    """Hours that differ in which Home Assistant held one value.

    As in hours it wasn't running: when it starts again, it fills them with
    its last value. Of a sum (rain): the same total as its hour before.
    """
    if entity.key in SUM_KEYS:
        return [
            hour
            for hour, _, theirs in entity.differences
            if (before := entity.ha_totals.get(hour - HOUR))
            and before[0] == theirs.mean
        ]
    return [hour for hour, _, theirs in entity.differences if theirs.min == theirs.max]


def import_counts(report: Report, overwrite: bool = False) -> tuple[int, int, int]:
    """Missing hours, hours that differ to overwrite, and entities with any."""
    entities = [
        entity for entity in report.entities if hours_to_import(entity, overwrite)
    ]
    return (
        sum(entity.missing for entity in entities),
        sum(
            len(hours_to_import(entity, overwrite)) - entity.missing
            for entity in entities
        ),
        len(entities),
    )


def sum_rows(
    entity: Entity, overwrite: bool = False
) -> dict[datetime, tuple[float, float]]:
    """The hours to import of a sum (rain): total and sum, continuing Home Assistant's.

    An hour's sum is the sum of one of Home Assistant's own hours (the last
    before it, or the first after it for hours before Home Assistant's
    first) plus the rain in between by the cloud's totals. Home Assistant's
    hours stay as they are, so the rain per hour is right on both sides;
    hours before Home Assistant's first get lower sums, also below 0. Hours
    that differ count only where no others are: all of them if they stay,
    else the last (Home Assistant's later hours continue from it).
    """
    return _sum_rows(entity, hours_to_import(entity, overwrite))


def overwrite_hold(entity: Entity) -> Hold | None:
    """Of a sum (rain): the first of Home Assistant's own hours that overwriting
    the hours that differ would give rain below 0, more than rounding (one
    flip counts, unlike for "same").

    E.g. its hours filled with its last total after a time it wasn't running,
    some not compared yet: the overwritten ones before them continue from the
    cloud's higher totals.
    """
    hours = entity.missing_hours | {hour: ours for hour, ours, _ in entity.differences}
    rows = _sum_rows(entity, hours)
    kept = entity.ha_totals | entity.ha_recent  # where not imported
    before = None  # the last imported hour (Home Assistant's sums never fall)
    for hour in sorted(rows.keys() | kept.keys()):
        if hour in rows:
            before = rows[hour]
        elif before is not None:
            total, running = kept[hour]
            if (rain := running - before[1]) < -VALUE_TOLERANCE:
                return Hold(hour, rain, total, before[0])
    return None


def _sum_rows(
    entity: Entity, hours: dict[datetime, Stat]
) -> dict[datetime, tuple[float, float]]:
    """`sum_rows` of given hours: missing ones, maybe those that differ."""
    differing = {hour for hour, _, _ in entity.differences}
    anchors = sorted(
        (hour, totals)
        for hour, totals in entity.ha_totals.items()
        if hour not in differing
    )
    if not anchors:
        anchors = sorted(entity.ha_totals.items())
        if not differing.isdisjoint(hours):  # overwritten
            anchors = anchors[-1:]
    anchor_hours = [hour for hour, _ in anchors]
    rows = {}
    for hour, stat in sorted(hours.items()):
        index = bisect.bisect_left(anchor_hours, hour)
        anchor, (total, running) = anchors[index - 1] if index else anchors[0]
        point = _chain_at(entity.chain, hour + HOUR)
        assert point is not None
        rows[hour] = (stat.mean, running - _cloud_sum(entity, anchor, total) + point[2])
    return rows


def _cloud_sum(entity: Entity, hour: datetime, total: float) -> float:
    """The cloud's running sum at the end of one of Home Assistant's hours."""
    assert entity.covered is not None
    end = hour + HOUR
    if (point := _chain_at(entity.chain, end)) is None:
        # Before the cloud's first total: back from it
        _, first, running = entity.chain[0]
        return running - _rise(total, first)
    if end > entity.covered:
        # After what was read: on from its last total with Home Assistant's
        _, last, running = entity.chain[-1]
        return running + _rise(last, total)
    return point[2]


def import_rows(entity: Entity, overwrite: bool = False) -> list[dict[str, Any]]:
    """The hours to import, in the unit of Home Assistant's statistics."""
    factor, offset = entity.conversion
    if entity.key in SUM_KEYS:
        return [
            {
                "start": hour.isoformat(),
                "state": total * factor + offset,
                "sum": running * factor,
            }
            for hour, (total, running) in sorted(sum_rows(entity, overwrite).items())
        ]
    return [
        {
            "start": hour.isoformat(),
            "mean": stat.mean * factor + offset,
            "min": stat.min * factor + offset,
            "max": stat.max * factor + offset,
        }
        for hour, stat in sorted(hours_to_import(entity, overwrite).items())
    ]


async def async_import(
    options: Options,
    report: Report,
    progress: Callable[[str], None] = _quiet,
    *,
    overwrite: bool = False,
) -> int:
    """Import the hours Home Assistant is missing; how many.

    With `overwrite`, also the hours that differ: the cloud's replace Home
    Assistant's. Home Assistant queues each request for its recorder, which
    writes it shortly after.

    Raises:
        StopError: Home Assistant refused or failed; says how many hours
            were imported before.
    """
    entities = [
        entity for entity in report.entities if hours_to_import(entity, overwrite)
    ]
    total = sum(len(hours_to_import(entity, overwrite)) for entity in entities)
    imported = 0
    if not entities:
        return 0
    try:
        async with (
            aiohttp.ClientSession() as session,
            _home_assistant(session, options) as hass,
        ):
            for entity in entities:
                rows = import_rows(entity, overwrite)
                for chunk in itertools.batched(rows, IMPORT_CHUNK):
                    await hass.async_command(
                        "recorder/import_statistics",
                        metadata=import_metadata(entity, report.ha_version),
                        stats=list(chunk),
                    )
                    imported += len(chunk)
                overwritten = entity.differs if overwrite else 0
                progress(
                    f"Home Assistant: {entity.entity_id}:"
                    f" {_count(len(rows), 'hour')} imported"
                    + (f" ({overwritten} overwritten)" if overwritten else "")
                )
    except StopError as err:
        raise StopError(
            f"{err}; {imported} of {_count(total, 'hour')} were imported before,"
            " run again for the rest (imported hours count as the same)"
        ) from err
    return imported


# --- Output -------------------------------------------------------------------


UNREADABLE_TEXTS = 5  # the most frequent texts of cells that can't be read
UNCHECKED_ROWS = 3  # the newest rows of a page without the API's last reading
HELD_PERIODS = 10  # the newest periods with hours Home Assistant held one value


def _offset_text(offset: timedelta) -> str:
    minutes = int(offset.total_seconds()) // 60
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _stat_text(stat: Stat) -> str:
    return f"{stat.mean:.2f} / {stat.min:.1f} / {stat.max:.1f}"


def _unchecked_text(device: Device, measurement: dict[str, Any]) -> list[str]:
    """What a page shows and what the API sent, as far as it's not an ID."""
    times = ", ".join(
        f"{name} {datetime.fromtimestamp(stamp, UTC):%Y-%m-%d %H:%M:%S} UTC"
        for name in ("ts", "c")
        if (stamp := _stamp(measurement.get(name))) is not None
    )
    values = ", ".join(
        f"{key} {value!r}"
        for key, value in measurement.items()
        if key not in ("ts", "c", "idx")
    )
    lines = [
        f"  {device.name}: the API's last reading: {times}; {values}",
        f"    columns: {' | '.join(device.columns)}",
    ]
    rows = sorted(device.rows.items(), reverse=True)[:UNCHECKED_ROWS]
    lines += [
        f"    {time:%d.%m.%Y %H:%M:%S}: {' | '.join(cells)}" for time, cells in rows
    ]
    return lines


def _import_text(missing: int, differing: int, entities: int) -> str:
    """E.g. "3 missing hours and 2 hours that differ (overwritten), of 1 entity"."""
    text = _count(missing, "missing hour")
    if differing:
        text += f" and {_count(differing, 'hour')} that differ (overwritten),"
    return f"{text} of {_count(entities, 'entity', 'entities')}"


def _held_periods(entities: list[Entity]) -> list[tuple[datetime, datetime, int, int]]:
    """Periods of held hours (see `held_hours`): first, end, entities, and
    their held hours together."""
    by_hour: dict[datetime, set[str]] = {}
    for entity in entities:
        for hour in held_hours(entity):
            by_hour.setdefault(hour, set()).add(entity.entity_id)
    periods: list[tuple[datetime, datetime, set[str], int]] = []
    for hour in sorted(by_hour):
        ids = by_hour[hour]
        if periods and periods[-1][1] == hour:
            first, _, before, count = periods[-1]
            periods[-1] = (first, hour + HOUR, before | ids, count + len(ids))
        else:
            periods.append((hour, hour + HOUR, ids, len(ids)))
    return [(first, end, len(ids), count) for first, end, ids, count in periods]


def _hold_text(report: Report, entity: Entity) -> str:
    """Why an entity's hours that differ aren't overwritten."""
    hold = entity.hold
    assert hold is not None
    assert entity.covered is not None
    text = (
        f"{entity.entity_id}: {hold.hour.astimezone(report.time_zone):%Y-%m-%d %H:%M}"
        f" would get {hold.rain:g} {entity.unit}: Home Assistant's total there is"
        f" {hold.total:g}, the cloud's before {hold.before:g}."
    )
    if hold.hour >= report.until:
        ready = hold.hour + HOUR * (RECENT_HOURS + 1)
        text += (
            " That hour is compared from"
            f" {ready.astimezone(report.time_zone):%Y-%m-%d %H:%M}: run again then."
        )
    elif hold.hour >= entity.covered:
        text += " That hour is after the months read (--to)."
    return text


def format_report(
    report: Report, overwrite: bool = False, command: str | None = None
) -> str:
    """The report as text; what's to import depends on `overwrite`.

    `command`: the one to read on with, after a refusal.
    """
    lines = ["Mobile Alerts statistics from the cloud: report", ""]
    time_text = "measured" if report.time_field == "ts" else "received by the cloud"
    lines.append(
        f"Website: {_count(report.requests, 'request')}"
        f" in {_duration(report.web_seconds)}."
    )
    if report.refusal:
        lines.append(
            f"It refused the last one: {report.refusal}. Compared is what was"
            " read before."
        )
        if command:
            lines += ["To read on later, for what wasn't read:", f"  {command}"]
    if report.offset is not None:
        lines.append(
            f"Page times are {_offset_text(report.offset)}, the time {time_text}."
        )
    entity_ids = {entity.entity_id for entity in report.entities}
    if report.devices:
        lines += ["", "Devices:"]
    for device in report.devices:
        assert device.check is not None
        assert report.offset is not None
        months = f"{device.months[-1]:%Y-%m} to {device.months[0]:%Y-%m}"
        oldest = min(device.rows) - report.offset
        line = (
            f"  {device.name}: {len(device.rows)} messages from"
            f" {oldest.astimezone(report.time_zone):%Y-%m-%d %H:%M}, {months}"
        )
        if device.oldest_month_empty:
            line += f", none in {device.months[-1]:%Y-%m}"
        if device.earliest:
            line += f"; the website from {device.earliest:%Y-%m-%d}"
        else:
            line += (
                "; the website's earliest date not on its page,"
                f" {stated_text(device.device_id)} as stated"
            )
        lines.append(line)
        for index, key in sorted(device.check.columns.items()):
            label = device.columns[index] if index < len(device.columns) else key
            names = [
                entity.entity_id
                for entity in device.entities
                if entity.entity_id in entity_ids
                and (entity.key == key or (key, entity.key) == ("r", "rf"))
            ]
            lines.append(f"    {label} -> {', '.join(names) or f'{key} (no entity)'}")
        if device.unreadable:
            texts = [
                f'"{text[:20]}" {count}'
                for text, count in device.unreadable.most_common(UNREADABLE_TEXTS)
            ]
            if len(device.unreadable) > UNREADABLE_TEXTS:
                texts.append("…")
            lines.append(
                f"    cells that can't be read: {device.unreadable.total()}"
                f" ({', '.join(texts)})"
            )
    if report.entities:
        assert report.compared is not None
        first, end = (moment.astimezone(report.time_zone) for moment in report.compared)
        width = max(len(entity.entity_id) for entity in report.entities)
        lines += [
            "",
            (
                f"Hours from {first:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M}"
                f" ({report.time_zone}):"
            ),
            f"  {'entity':<{width}}  unit   missing   same  differs  HA only",
        ]
        lines += [
            f"  {entity.entity_id:<{width}}  {entity.unit:<5}  {entity.missing:7d}"
            f"  {entity.same:5d}  {entity.differs:7d}  {entity.ha_only:7d}"
            for entity in report.entities
        ]
        differences = sorted(
            (
                (entity, item)
                for entity in report.entities
                for item in entity.differences
            ),
            key=lambda pair: largest_difference(pair[1], pair[0].key in ANGLE_KEYS),
            reverse=True,
        )[:10]
        if differences:
            lines += ["", "Largest differences (mean / min / max):"]
            for entity, (hour, ours, theirs) in differences:
                local = hour.astimezone(report.time_zone)
                if entity.key in SUM_KEYS:
                    values = f"cloud {ours.mean:g}, HA {theirs.mean:g} (total)"
                else:
                    values = f"cloud {_stat_text(ours)}, HA {_stat_text(theirs)}"
                lines.append(f"  {entity.entity_id} {local:%Y-%m-%d %H:%M}: {values}")
        tolerances = ", ".join(
            f"{unit} {value:g}" for unit, value in report.tolerances.items()
        )
        lines.append(f"  Same: mean, min and max within {tolerances}.")
        if any(entity.key in ANGLE_KEYS for entity in report.entities):
            lines.append(
                "  Wind direction: circular means (350° and 10° make 0°); Home"
                " Assistant's own hours are arithmetic means, so hours with wind"
                " around north differ."
            )
        if any(entity.key in SUM_KEYS for entity in report.entities):
            lines.append(
                "  Rain: the total at the hour's end. Imported hours continue"
                " Home Assistant's sum; before its first hour they get lower sums,"
                " also below 0, so the rain per hour and day is right."
            )
        if converted := [
            f"{entity.entity_id} ({entity.ha_unit})"
            for entity in report.entities
            if entity.ha_unit not in (None, entity.unit)
        ]:
            lines.append(
                "  Compared in the cloud's units; converted from Home Assistant's: "
                + ", ".join(converted)
                + "."
            )
        if periods := _held_periods(report.entities):
            lines += [
                "",
                (
                    "Hours that differ where Home Assistant held one value (e.g."
                    " hours it wasn't running: it fills them with its last value"
                    " when it starts again):"
                ),
            ]
            if len(periods) > HELD_PERIODS:
                earlier = _count(len(periods) - HELD_PERIODS, "earlier period")
                lines.append(f"  ({earlier} not listed)")
            for first, end, entities, hours in periods[-HELD_PERIODS:]:
                lines.append(
                    f"  {first.astimezone(report.time_zone):%Y-%m-%d %H:%M} to"
                    f" {end.astimezone(report.time_zone):%Y-%m-%d %H:%M}:"
                    f" {_count(hours, 'hour')} of"
                    f" {_count(entities, 'entity', 'entities')}"
                )
            held = sum(period[3] for period in periods)
            differing = sum(entity.differs for entity in report.entities)
            lines.append(f"  {held} of the {differing} hours that differ.")
    elif not report.skipped:
        lines += ["", "No Mobile Alerts entities with statistics found."]
    if report.skipped:
        lines += ["", "Left out:"]
        lines += [f"  {line}" for line in report.skipped]
    if report.unchecked:
        lines += [
            "",
            "Pages without the API's last reading (for a bug report, no IDs):",
        ]
    for device, measurement in report.unchecked:
        lines += _unchecked_text(device, measurement)
    if holds := [entity for entity in report.entities if entity.hold]:
        lines += [
            "",
            (
                "--overwrite leaves the hours that differ of these entities as"
                " they are, as a later hour's rain would go below 0:"
            ),
        ]
        lines += [f"  {_hold_text(report, entity)}" for entity in holds]
    missing, differing, entities = import_counts(report, overwrite)
    if missing or differing:
        text = f"To import: {_import_text(missing, differing, entities)}."
    else:
        text = "Nothing to import."
    if not overwrite and any(entity.differs for entity in report.entities):
        text += " Hours that differ stay as they are (--overwrite replaces them)."
    lines += ["", text]
    return "\n".join(lines)


# --- Command line ---------------------------------------------------------------


def _month(text: str) -> date:
    try:
        return date.fromisoformat(f"{text}-01")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a month like 2026-11: {text}") from None


_UNIT_NAMES = {"C": "°C", "deg": "°"}  # on the command line: no ° to type


def _tolerance(text: str) -> tuple[str, float]:
    unit, _, value = text.partition("=")
    unit = _UNIT_NAMES.get(unit.strip(), unit.strip())
    try:
        number = float(value)
    except ValueError:
        number = -1.0
    if unit not in DEFAULT_TOLERANCES or not 0 <= number < math.inf:
        raise argparse.ArgumentTypeError(
            f"not like C=0.3 (units: C, %, hPa, ppm, m/s, deg, mm, flips): {text}"
        )
    return unit, number


def _device_id(text: str) -> str:
    if not _DEVICE_ID.fullmatch(text.upper()):
        raise argparse.ArgumentTypeError(f"not a device ID: {text}")
    return text.upper()


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """The command line."""
    parser = argparse.ArgumentParser(
        description=(
            "Compare the Mobile Alerts cloud's history with Home Assistant's "
            "hourly statistics, and import the hours Home Assistant is missing "
            "(after asking). See docs/backfill.md."
        )
    )
    parser.add_argument(
        "--url",
        default=DEFAULT_HA_URL,
        help=f"Home Assistant's address (default {DEFAULT_HA_URL})",
    )
    parser.add_argument(
        "--from", dest="first_month", type=_month, help="first month, e.g. 2026-09"
    )
    parser.add_argument(
        "--to", dest="last_month", type=_month, help="last month, e.g. 2026-11"
    )
    parser.add_argument(
        "--device",
        dest="devices",
        action="append",
        type=_device_id,
        default=[],
        help="only this device (repeatable)",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=PAUSE,
        help=(
            f"seconds from one website request to the next (default {PAUSE:g},"
            " at least 1)"
        ),
    )
    parser.add_argument(
        "--tolerance",
        action="append",
        type=_tolerance,
        default=[],
        help="when hours count as the same, e.g. C=0.3 (repeatable)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="also replace the hours that differ with the cloud's",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="import without asking",
    )
    arguments = parser.parse_args(argv)
    if not 1 <= arguments.pause < math.inf:
        parser.error("--pause must be a number of seconds, at least 1")
    return arguments


def continuation(
    arguments: argparse.Namespace, report: Report, program: list[str]
) -> str | None:
    """The command to read on after a refusal, None if all was read.

    The run's own options, for the devices not read to their end, from the
    newest month one of them still needs (some may read a month again).
    """
    if not report.unread:
        return None
    words = [*program]
    if arguments.url != DEFAULT_HA_URL:
        words += ["--url", arguments.url]
    if arguments.first_month:
        words += ["--from", f"{arguments.first_month:%Y-%m}"]
    words += ["--to", f"{max(report.unread.values()):%Y-%m}"]
    for device_id in report.unread:
        words += ["--device", device_id]
    if arguments.pause != PAUSE:
        words += ["--pause", f"{arguments.pause:g}"]
    names = {unit: name for name, unit in _UNIT_NAMES.items()}
    for unit, value in arguments.tolerance:
        words += ["--tolerance", f"{names.get(unit, unit)}={value:g}"]
    words += [flag for flag in ("--overwrite", "--yes") if vars(arguments)[flag[2:]]]
    return shlex.join(words)


def read_phone_id() -> str:
    """The phone ID from the environment, or asked for (hidden input)."""
    text = os.environ.get(PHONE_ID_ENV) or getpass.getpass("Phone ID (hidden): ")
    phone_id = "".join(text.split())
    if not re.fullmatch(r"\d{12}", phone_id):
        raise StopError("the phone ID has 12 digits (the app shows it in Settings)")
    return phone_id


def confirm(missing: int, differing: int, entities: int) -> bool:
    """Ask on the terminal whether to import; without a terminal: no."""
    if not sys.stdin.isatty():
        print(
            "Not imported: no terminal to ask. Run again with --yes to import.",
            file=sys.stderr,
        )
        return False
    print(
        f"Import {_import_text(missing, differing, entities)} into Home Assistant?"
        " It can't be undone: make a backup first. [y/N] ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    return sys.stdin.readline().strip().lower() in ("y", "yes", "j", "ja")


def _show_progress(text: str) -> None:
    """A progress line on stderr, with the time; the report goes to stdout."""
    clock = datetime.now(UTC).astimezone()
    print(f"{clock:%H:%M:%S} {text}", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    """Report, then import if confirmed; exit code 0, or 1 when stopped."""
    arguments = parse_arguments(argv)
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        print(
            f"Set {TOKEN_ENV} to a long-lived access token of an administrator "
            "(your profile in Home Assistant, Security tab).",
            file=sys.stderr,
        )
        return 1
    try:
        options = Options(
            ha_url=arguments.url,
            token=token,
            phone_id=read_phone_id(),
            web_url=os.environ.get(WEB_URL_ENV, WEB_URL),
            api_url=os.environ.get(API_URL_ENV, API_URL),
            first_month=arguments.first_month,
            last_month=arguments.last_month,
            devices=frozenset(arguments.devices),
            pause=arguments.pause,
            tolerances={**DEFAULT_TOLERANCES, **dict(arguments.tolerance)},
        )
        report = asyncio.run(async_report(options, progress=_show_progress))
    except StopError as err:
        print(f"Stopped: {err}. Nothing was written.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped. Nothing was written.", file=sys.stderr)
        return 1
    command = continuation(
        arguments, report, [os.path.basename(sys.executable), sys.argv[0]]
    )
    print(format_report(report, arguments.overwrite, command), flush=True)
    if command:
        print(f"To read on later: {command}", file=sys.stderr)
    missing, differing, entities = import_counts(report, arguments.overwrite)
    if not missing + differing:
        return 0
    try:
        wanted = arguments.yes or confirm(missing, differing, entities)
    except KeyboardInterrupt:
        wanted = False
        print(file=sys.stderr)
    if not wanted:
        print("Not imported.")
        return 0
    try:
        imported = asyncio.run(
            async_import(options, report, _show_progress, overwrite=arguments.overwrite)
        )
    except StopError as err:
        print(f"Stopped: {err}.", file=sys.stderr)
        print("Stopped while importing (see the error output).")
        return 1
    except KeyboardInterrupt:
        print(
            "Stopped while importing: some hours may be imported. Run again for"
            " the rest (imported hours count as the same).",
            file=sys.stderr,
        )
        print("Stopped while importing.")
        return 1
    overwritten = f", {differing} of them overwritten" if differing else ""
    print(f"Imported {_count(imported, 'hour')} into Home Assistant{overwritten}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
