# Statistics from the Mobile Alerts cloud

`scripts/backfill_statistics.py` is a separate script, not part of the integration. It compares Home Assistant's hourly statistics of your Mobile Alerts sensors with the history the Mobile Alerts cloud keeps, and fills in the hours Home Assistant is missing.

It shows a report first: which hours Home Assistant is missing and which differ. Then it asks whether to import the missing hours. **Hours that differ stay as they are**, unless you add `--overwrite` (see [Overwriting hours that differ](#overwriting-hours-that-differ)).

**Make a backup of Home Assistant before you import.** An import can't be undone, except by restoring the backup.

## What it can and can't fill

- **Hourly statistics:** mean, min and max per hour. Home Assistant keeps these for years and shows them in the history and statistics graphs. They exist for these values:
  - temperature;
  - humidity;
  - air pressure;
  - CO2;
  - wind speed and gusts;
  - wind direction in degrees, averaged as angles (see below).
- **Rain:** *Rain Quantity Total* (mm) and *Rain Counter Total* (flips). Their hourly statistics are the total at the hour's end and a running sum, from which Home Assistant shows the rain per hour, day or month (see [Rain](#rain)).
- **Not filled:**
  - **The detailed history** (every single value). Home Assistant has no way to add it afterwards, and deletes it after 10 days anyway.
  - **Battery, last seen, contacts, water and power:** these have no statistics.
- **How far back:** month by month, back to where each sensor's data on the website ends: the first month without data. Also before the earliest date the sensor's page offers in its date pickers, in case there's more (in December 2026 there wasn't). The pages offered:
  - 90 days for most sensors (types 03, 07 and 12 were checked);
  - since 2014 for the air pressure sensors (type 18) and the rain gauges (type 08); a rain gauge's data went back years.

  The website's start page states 90 days, 18 months for the Pro sensors. The report shows per sensor how far back its data went, and the earliest date its page offers.

## What you need

- **Python 3.12 or newer, with aiohttp** (`pip install aiohttp`), on a computer that reaches Home Assistant and the internet. Home Assistant's own Python environment has both.
- **The script:** [`scripts/backfill_statistics.py`](../scripts/backfill_statistics.py).
- **A long-lived access token of an administrator:** in Home Assistant, your profile → **Security** → **Long-lived access tokens** → **Create token**.
- **Your phone ID:** in the Mobile Alerts app under **Settings**.

## Running it

```bash
export HA_TOKEN='the token'
python3 backfill_statistics.py --url http://homeassistant.local:8123
```

The script asks for the phone ID; what you type doesn't show. Alternatively, set it in `MOBILE_ALERTS_PHONE_ID`.

After the report it asks:

```text
Import 1440 missing hours of 4 entities into Home Assistant? It can't be undone: make a backup first. [y/N]
```

With `--overwrite` the question names the hours that differ too: *Import 1440 missing hours and 23 hours that differ (overwritten), of 4 entities into Home Assistant? …*

`y` imports them, anything else doesn't. With `--yes` it imports without asking; without a terminal to ask (e.g. in a cron job) and without `--yes` it imports nothing. The last line of the output says what happened: *Imported 1440 hours into Home Assistant.* or *Not imported.*

While it runs, it shows what it's doing, with the time: one line per step and per website request, e.g. `19:02:20 Website 4/38: Küche, 2026-11`. The report follows at the end. These lines go to the error output, so `> report.txt` saves only the report.

| Option | Meaning |
| --- | --- |
| `--url` | Home Assistant's address (default `http://homeassistant.local:8123`) |
| `--from 2026-09`, `--to 2026-11` | Only these months (default: back to the first month without data). With `--from`, every month back to it is read, also after one without data |
| `--device 0300…` | Only this sensor; repeat it for several |
| `--pause 5` | Seconds from one request to the website to the next (default 3, at least 1) |
| `--tolerance C=0.3` | When an hour counts as the same: units `C`, `%`, `hPa`, `ppm`, `m/s`, `deg`, `mm`, `flips` (defaults 0.2, 1, 0.3, 10, 0.3, 10, 0.3, 1) |
| `--overwrite` | Also replace the hours that differ with the cloud's |
| `--yes` | Import without asking |

## What it does

1. **Reads Home Assistant:**
   - the Mobile Alerts entities;
   - their statistics settings;
   - their hourly statistics.

   Disabled entities and entities without statistics are left out.
2. **Asks the cloud's API** for each sensor's last reading, in one request.
3. **Reads the Mobile Alerts website** (measurements.mobile-alerts.eu), as your browser would:
   - the sensor overview of your phone ID;
   - then each sensor's page;
   - then one page per month and sensor, newest first, in turns: every sensor's newest month, then every sensor's next one, and so on, so the requests for one sensor are spread over the run. Each sensor until its first month without data (its newest may be empty, e.g. on the 1st), also before the earliest date its page offers.

   At most one request every 3 seconds, counted from one request's start to the next, so quick answers don't make it faster: about 5 minutes for 17 sensors with 90 days each, about 2 minutes for one month. A sensor with years of data takes one request per month of it, e.g. 60 for 5 years.
4. **Checks each sensor's page:** it looks for the API's last reading among the rows. That shows which column holds which value, and the time offset the website uses for its times. A sensor whose last reading isn't found is left out.
5. **Computes the hourly mean, min and max** the way Home Assistant does, and compares them with Home Assistant's hours. For rain: the total at each hour's end.
6. **Imports the missing hours** (with `--overwrite` also those that differ), if you say so: in the unit of Home Assistant's statistics for that entity (e.g. km/h), with Home Assistant's own settings for it, which stay unchanged. Home Assistant writes them within seconds.

## After the import

- **Where they show:** in statistics graph cards (hourly, daily or monthly), and in the History panel for the time before Home Assistant's detailed history (kept 10 days by default).
- **Run it again:** imported hours now count as *same*, so a second run imports only what is still missing (e.g. hours the cloud got since). If an import stops halfway, run it again for the rest.
- **Nothing else changes:** Home Assistant's own hours (unless overwritten), its detailed history (the last 10 days), entity settings and units.

## Overwriting hours that differ

With `--overwrite`, the hours that differ get the cloud's values; hours within the tolerance stay Home Assistant's. Use it where the cloud has the better data, e.g.:

- hours Home Assistant wasn't running: when it starts again, it fills them with its last value. The report lists the hours that differ where Home Assistant held one value (see [The report](#the-report)); if those are all of them, `--overwrite` replaces only such hours;
- hours Home Assistant ran only partly (the hour it started or stopped);
- hours where Home Assistant noted values up to 10 minutes late or missed some, because it reads the cloud every 10 minutes (e.g. a wind sensor that sends every 7 minutes);
- wind direction, to replace Home Assistant's arithmetic means with angle means.

Overwritten rain hours continue Home Assistant's sum from the hour before them, as missing ones do. Home Assistant's own hour after them keeps its sum, so it needs the new total too, or its rain would go below 0. Right after Home Assistant wasn't running, it doesn't have it yet: its hours from then on still have the old total, and the script compares them only 2 hours later. Then `--overwrite` leaves that entity's hours that differ as they are, and the report says from when that hour is compared; its missing hours are imported. Rain below 0 by more than rounding counts, one flip too.

Look at the report's largest differences first; `--device`, `--from` and `--to` limit what's overwritten. Home Assistant's 5-minute statistics of the last 10 days and its detailed history keep its own values.

## Rain

Home Assistant keeps two numbers per hour for a rain entity: the **total** at the hour's end and a **sum** that grows by the rain of each hour. Graphs of the rain per hour, day or month show how much the sum changed.

- **From the website:** it shows the rain total in mm, rounded to 0.1. The script takes the exact total from the number of flips (0.258 mm each), and from them the *Rain Counter Total* too: the website doesn't show the flips. This needs the API's last reading to have flips × 0.258 = total; otherwise the counter is left out (*no column on the page has its values*).
- **Compared:** the total at the hour's end, within 0.3 mm (about one flip) or 1 flip.
- **Imported:** each hour's total, and a sum that continues Home Assistant's own: the sum of Home Assistant's hour before it plus the cloud's rain in between. Home Assistant's own hours stay as they are, so the rain per hour is right on both sides, also in the hour where Home Assistant's own hours begin.
- **Before Home Assistant's first hour**, the sums are lower than its first one, and can be below 0. That's fine: only the changes count. Don't show the sum itself in a graph; use the change.
- **Needs:** at least one hour of the entity in Home Assistant, within what the cloud keeps or later, to continue from. Without one, the entity is left out (*no hours in HA to continue its sum from*); run the script again once Home Assistant has an hour.
- **A counter restart:** a total below 90 % of the one before counts as a new start of the counter, as Home Assistant counts it.
- **Where Home Assistant's rain differs from the cloud's** between two of its own hours (e.g. a restarted counter while it wasn't running), the difference stays in Home Assistant's own hour.
- **To see it:** a **Statistics graph** card with the entity, stat type *Change*, chart type *Bar*, period *Day*. A Utility Meter helper doesn't show imported hours: it counts only while it runs.

## The report

- **Website:** the requests and how long they took. *It refused the last one: …*: the website refused a request (HTTP 403 or 429), so the script sent no more. The report compares what it read until then, and you can import that: as it reads the sensors' months in turns, each sensor read so far has its newest months. Sensors it hadn't read are *Left out*. If the website says how long to wait, the text says so, e.g. *it asks to wait 60 s*.
  - *To read on later, for what wasn't read:* the command for the rest, also the last line on the terminal before the import question (*To read on later: …*). It has a `--device` for each sensor not read to its end, `--to` for the newest month one of them still needs, and your `--url`, `--from`, `--pause`, `--tolerance`, `--overwrite` and `--yes`. As the script reads the sensors in turns, they mostly need the same month or one month older, so little is read twice. A sensor whose last message is older than the others' reads its months again from its newest one. Hours you imported before then show as *same*. Run it after a break. It starts with `python`: run it with the venv active, or put `.venv/bin/` in front.
- **Devices:** per sensor, its name from the app, the number of messages, the oldest message, the months read, and which column went to which entity. *none in 2026-08*: the oldest month read had no data, so the script stopped there. *the website from 2026-09-07*: the earliest date the sensor's page offers in its date pickers. Hours are compared from the first whole hour after the oldest message, as the hour before lacks what came before it; rain from the oldest message's own hour, as its total at the hour's end is exact. *Cells that can't be read* are values the website shows as text, e.g. a sensor error. They are left out; the report shows the 5 most frequent texts with their count.
- **Hours** per entity, compared from … to … (in Home Assistant's time zone, as the header says):
  - **missing**: the cloud has the hour, Home Assistant doesn't;
  - **same**: mean, min and max within the tolerance (rain: the total at the hour's end);
  - **differs**: both have the hour, with different values;
  - **HA only**: Home Assistant has the hour, the cloud doesn't (e.g. a gap in the cloud's data).

  The last 2 hours aren't compared: Home Assistant may still be computing them.
- **Largest differences:** the 10 hours that differ most, with both values. Hours can differ for these reasons:
  - Home Assistant notes a value when it reads it from the cloud, every 10 minutes: up to 10 minutes after it was measured. The cloud has the time it was measured.
  - Home Assistant sees only the newest message every 10 minutes. A sensor that sends more often, e.g. the wind sensor every 7 minutes, has messages Home Assistant never gets.
  - Home Assistant wasn't running for part of the hour, or for all of it: then it fills the hour with its last value when it starts again.
- **Hours that differ where Home Assistant held one value:** periods in which Home Assistant's hours had one value all through (min = max; rain: the same total as the hour before), each with its hours and entities, the newest 10. The last line says how many of all hours that differ they are. Usually Home Assistant wasn't running then; `--overwrite` replaces them with the cloud's (see [Overwriting hours that differ](#overwriting-hours-that-differ)).
- *--overwrite leaves the hours that differ of these entities as they are*: rain entities whose overwritten hours would make one of Home Assistant's later hours negative, with that hour, its rain then, Home Assistant's total there and the cloud's before. *That hour is compared from …: run again then.*: it's one of the last 2 hours, not compared yet. *That hour is after the months read (--to)*: read on to its month.
- **Units:** the hours are compared in the cloud's units (°C, %, hPa, ppm, m/s, mm). If Home Assistant keeps an entity's statistics in another unit, e.g. wind speed in km/h (its default in the metric system) or temperatures in °F, Home Assistant converts them for the comparison; the report names those entities. Beaufort has no fixed conversion: such entities are left out.
- **Wind direction:** the website shows it as a word ("Nordost", "Norden"); the script turns it into degrees (45°) and averages the angles as Home Assistant does for angles: 350° and 10° make 0° (north), not 180°. The integration's *Wind Direction (Degrees)* entity has ordinary statistics, so Home Assistant's own hours for it are arithmetic means: hours with wind around north differ, and the cloud's are the right ones there. Imported hours are the angle means.
- **Left out:** entities and why (see [Troubleshooting](#troubleshooting)).
- **Pages without the API's last reading:** for each sensor whose page the script couldn't match, what the API sent and the page's columns and newest rows. It contains no IDs: paste it in a bug report.
- **To import:** the number of missing hours (with `--overwrite` also those that differ), or *Nothing to import.*

## The website

- The website is a website, not an interface for programs: it can change or go away, and the script then stops. It answers only browsers, so the script identifies as one fixed browser.
- The script sends one request at a time, at most one every 3 seconds (`--pause`). After the first refusal (HTTP 403 or 429) it sends no more and doesn't try again in other ways; it compares what it read before, and gives the command to read on later (see [The report](#the-report)). At a changed page it stops.
- **How much the website allows** it doesn't say. In December 2026 it refused once after 65 requests in about 80 seconds (then still one every second), 58 of them for one sensor: a rain gauge's years. A few minutes later it answered again. Runs from two Home Assistant instances with the same phone ID count together: run one at a time. For years of one sensor, read them in parts, e.g. a year per run (`--device …`, `--from 2025-01 --to 2025-12`), with a break in between.
- **Its times** are UTC+01:00 all year, also in summer: in October 2026 they ran on through the end of summer time without a repeated hour. The script takes the offset from the API's last reading, so it would notice a change.
- The website's **Aktionslog** (action log) doesn't list the script's runs: tested in December 2026 with 7 runs, none appeared. It seems to list only the app's own queries.
- What the cloud never received (e.g. while your gateway had no connection) can't be filled from it.
- **A sensor that sent nothing for a whole month** (e.g. a flat battery): the script stops at that month (*none in …* in the report). To read the months before it, give `--from`.

## Troubleshooting

**Left out** (the report's last list), per entity:

- *disabled*: the entity is disabled in Home Assistant.
- *no statistics in HA yet*: Home Assistant computes statistics once an hour, for entities with a state class. Run the script again later.
- *a sum in HA*, *not an arithmetic mean in HA*, *not a sum in HA*: Home Assistant keeps another kind of statistics for this entity than the script makes. They aren't filled.
- *unit … in HA, not convertible from the cloud's …*: e.g. wind speed in Beaufort, which has no fixed conversion.
- *not on this phone ID*: the sensor isn't in your phone ID's sensor list, e.g. one you added in Home Assistant by its device ID that belongs to another phone.
- *the API has no reading*: the cloud has no data of the sensor, e.g. one not used for a long time.
- *no data in the range*: its last reading is older than the months asked for (`--from`, `--to`), or they are before 2014, where the website starts.
- *its last reading from the API isn't on the page (columns unchecked)*: the script couldn't tell which column is which. The report's *Pages without the API's last reading* shows what it saw, without IDs: paste it in a bug report.
- *not read: the website refused before*: the website refused a request (see [The report](#the-report)) before the script read this sensor's months. Run the report's command to read on later.
- *its last reading's month not read: the website refused before*: the script needed that month to tell the columns apart, and the website refused it. Run the report's command to read on later.
- *its pages have different columns*: today's page and a month page don't have the same columns, so the script can't tell which column is which on all of them. The website changed; worth a bug report.
- *its page times differ from the others*: its page uses another time offset than most; the script uses the one most agree on. Worth a bug report.
- *no column on the page has its values*: the page has no column for it. For the *Rain Counter Total*: the API's flips aren't its total / 0.258 (see [Rain](#rain)).
- *no hours in HA to continue its sum from*: see [Rain](#rain).

**Stopped** (`Stopped: … Nothing was written.`, exit code 1):

- *the website refused the request (HTTP 403)*, *the website wants fewer requests (HTTP 429)*: at the start page or the overview, before any sensor's page; later refusals don't stop the run (see [The report](#the-report)). Wait a few hours before the next run. If it stays like that, the website no longer answers the script; it doesn't try other ways.
- *the overview page has changed …*, *the measurement page has changed …*: the website changed, and the script needs an update: open an issue.
- *the website doesn't know this phone ID, or it has no sensors*: check the phone ID in the app's **Settings** (12 digits).
- *can't connect to Home Assistant at …*, *Home Assistant refused the token*: check `--url` and the token; it must be an administrator's.
- *the API …*: the cloud's API failed; try again later.

**Stopped while importing** (exit code 1): some hours may already be imported. Run it again for the rest: imported hours count as *same*.

## Privacy

- **Token and phone ID** are used for this run only. They are never stored or printed. Anyone with your phone ID can read your sensors, so don't share it.
- **The report** contains your entity IDs and your sensors' names from the app. Remove them before you post it anywhere.
