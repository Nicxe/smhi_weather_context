# SMHI Weather Context

![SMHI Weather Context icon](custom_components/smhi_weather_context/brand/icon.png)

[![Validation](https://github.com/Nicxe/smhi_weather_context/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/Nicxe/smhi_weather_context/actions/workflows/validate.yml)
[![Tests](https://github.com/Nicxe/smhi_weather_context/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Nicxe/smhi_weather_context/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Is today warmer than the same day last year? Is the wind unusually strong? **SMHI Weather Context** brings current observations, historical comparisons, and climate context from SMHI into Home Assistant.

Choose weather stations for your Swedish location and compare temperature and wind with previous years. Add a separate climate perspective based on the 1991–2020 climate normal, with optional precipitation data.

This is an unofficial, independent integration. It is not developed or supported by SMHI and does not replace Home Assistant's built-in SMHI forecast integration. The interface is available in English and Swedish, where it is called **SMHI Väderperspektiv**.

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Setup](#setup)
- [Entities and dashboards](#entities-and-dashboards)
- [Understanding the data](#understanding-the-data)
- [Troubleshooting](#troubleshooting)
- [Privacy](#privacy)
- [Updating and removing](#updating-and-removing)
- [Development and support](#development-and-support)

## Features

- Current temperature, wind speed, wind direction, and wind gust observations.
- Comparisons with the corresponding local hour and elapsed part of the day in previous years.
- Configurable comparison years, with 1, 2, 3, and 10 years selected by default.
- Ten-year averages, deviations, and historical percentiles when enough valid data is available.
- A separate climate perspective using SMHI's 1991–2020 normal.
- Optional gridded precipitation context.
- Separate temperature and wind stations, chosen by you rather than switched automatically.
- Multiple locations, configured entirely through the Home Assistant interface.
- Data-quality indicators, redacted diagnostics, and repair guidance when a station becomes incompatible.

This integration provides sensors, not forecasts, weather warnings, maps, or a custom dashboard card.

## Requirements

- Home Assistant **2026.9.0 or newer**.
- A location in Sweden with suitable SMHI station coverage. Climate features also require PTHBV coverage.
- Internet access to SMHI's open-data services. SMHI requires no account, API key, or subscription.

## Installation

Install the integration once, then add each location separately during [Setup](#setup).

<!-- ha-marketplace:exclude-start -->
[Open SMHI Weather Context in Marketplace or HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=Nicxe&repository=smhi_weather_context&category=integration) or follow the steps for your Home Assistant version. Choose **Integration** if asked for a type. No dashboard resource is needed.

### Marketplace on Home Assistant 2026.11 and newer

1. As an administrator, open **Settings → Marketplace → Add from link**.
2. Enter `https://github.com/Nicxe/smhi_weather_context` and select **Add**. Follow the prompts to connect GitHub for custom repositories.
3. Open **SMHI Weather Context** and select **Install**. Use the stable release. Restart Home Assistant if prompted.
4. Continue with [Setup](#setup). If the setup form opens automatically, start at step 3.

If you upgraded Home Assistant from a version that used HACS, [Marketplace migrates installed repositories automatically](https://www.home-assistant.io/integrations/marketplace/#coming-from-hacs). Keep your existing locations and follow [Updating and removing](#updating-and-removing).

### HACS on Home Assistant 2026.9 and 2026.10

1. With [HACS](https://www.hacs.xyz/docs/faq/custom_repositories/) installed and configured, open HACS and then the three-dot menu and select **Custom repositories**.
2. Enter `https://github.com/Nicxe/smhi_weather_context`, select **Integration** and choose **Add**.
3. Open **SMHI Weather Context**, select **Download** and confirm the stable version.
4. Restart Home Assistant and continue with [Setup](#setup).

### Manual installation

1. Open the [latest stable release](https://github.com/Nicxe/smhi_weather_context/releases/latest). Under **Assets**, download **SMHI Weather Context** (`smhi_weather_context.zip`). Skip GitHub's automatic **Source code** archives.
2. Compare the ZIP's SHA-256 checksum with **SHA-256 checksum** (`smhi_weather_context.zip.sha256`) from the same release. Stop if they differ.
3. In your Home Assistant configuration directory, create `custom_components/smhi_weather_context/`. For an existing installation, see [Updating and removing](#updating-and-removing) first.
4. Extract the ZIP directly into that directory. The archive is flat, so `manifest.json` must be at the level shown below.

   ```text
   config/
   └── custom_components/
       └── smhi_weather_context/
           ├── __init__.py
           ├── manifest.json
           ├── translations/
           └── ...
   ```

5. Restart Home Assistant and continue with [Setup](#setup).
<!-- ha-marketplace:exclude-end -->

## Setup

1. Go to **Settings → Devices & services → Add integration**.
2. Search for **SMHI Weather Context** (or **SMHI Väderperspektiv** when using Swedish).
3. Use your Home Assistant home position, or enter a name and coordinates for another Swedish location.
4. Choose temperature, wind, climate context, and optional precipitation features.
5. Select which previous years to compare with.
6. Choose compatible temperature and wind stations. Review the distance and available history for each station.
7. Review the summary and finish setup.

[![Add SMHI Weather Context to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start?domain=smhi_weather_context)

Repeat these steps to add another location. No YAML configuration is needed.

The first historical and climate downloads can take longer than current observations. Some comparison sensors may initially be unavailable while data loads.

Use **Configure** on the integration entry to change enabled features and comparison years. Use the entry's **Reconfigure** action to change its location or station selections. Enabling a feature without a compatible selected station may require reconfiguration first.

Choose at least one feature and one comparison year. If you extend the history to 20 or 30 years and a station lacks coverage, keep a shorter period or use **Reconfigure** to review and confirm another station. Changes take effect only after you confirm them. A station repair clears when the station works again, you replace it, disable the affected product, or remove that location.

## Entities and dashboards

Entities depend on enabled features. Common current readings and one-year comparisons are enabled by default. Additional comparison years, some percentiles, historical minima and maxima, and technical diagnostics are disabled by default.

To enable an optional entity, open **Settings → Devices & services → Entities**, filter by this integration, select the entity, and enable it in its settings. Add enabled sensors to standard Home Assistant dashboard cards; no extra frontend download is required.

Missing or insufficient data is shown as **Unavailable**, never as zero or a substituted nearby hour. The [entity reference](docs/entities.md) lists sensors and attributes (currently in Swedish).

On the first update after midnight in Sweden, the climate normal switches to the new date. Today's averages, their historical comparisons and the climate anomaly wait until the first hour has finished. During that first hour, the same-hour comparison still refers to 23:00 on the previous day.

### Statistics and upgrades

Temperature deviations use temperature differences. A rise of 2 °C corresponds to 3.6 °F. Earlier versions could show 35.6 °F. Existing readings are preserved, so check thresholds that compensated for this error.

For [SMHI wind observations](https://www.smhi.se/kunskapsbanken/meteorologi/vind/hur-mats-vind), 360° means north. A report of 0° means calm or variable wind. In that case the direction state is `calm_or_variable` and the degree sensor becomes unavailable. Ordinary compass states keep their Swedish abbreviations.

New wind direction statistics use circular means. If the degree sensor already has arithmetic statistics, Home Assistant keeps those records and pauses new long-term averages for that sensor. Current values and ordinary state history continue. Review **Developer tools → Statistics** before making any change. Back up your history first. The integration never deletes statistics.

Existing historical reference sensors retain their statistics. New references such as previous years, climate normals and extremes use regular state history. Measurements and comparisons that include today's readings still support long-term statistics.

## Understanding the data

| Perspective | Source | What it represents |
| --- | --- | --- |
| Current observations | SMHI MetObs | Measurements at your selected station |
| Historical comparisons | SMHI MetObs corrected archive | Previous observations from the same station and parameter |
| Climate and precipitation | SMHI PTHBV | Daily gridded data for an approximately 4 × 4 km area |

A PTHBV grid point is **not** a weather station. The climate anomaly compares the station's average so far today with a gridded full-day climate normal; it is contextual information, not a like-for-like station record.

Current observations are checked every 30 minutes and considered stale after two hours. Station history, climate normals and long-term precipitation records update independently. Climate normals use 1991–2020, so a delayed annual record does not hold up the new day's normal. Ten-year precipitation comparisons and record highs need the complete series through last year.

Station percentiles and temperature extremes use the previous ten years plus a single additional sample for each selected 20- or 30-year comparison. The ten-year mean always uses the previous ten years. Check `sample_years` for the years actually available. For deviations and percentiles, `current_sample_count` and `current_observation_time` describe today's input. The optional freshness indicator covers all requested sources, including history and climate.

Historical data is normally cached for 28 days. If a download fails, a validated older copy for the requested period can still supply values. Check `data_quality` for `stale` and `last_source_update` for the original retrieval time. When you enable precipitation, a validated temperature normal for the same location can remain visible with a stale flag while the combined data loads or if that download fails. The integration retries only the affected historical source, with progressively longer intervals during an outage.

Quality safeguards include:

- At least 75% of the relevant hourly observations for a historical daily average.
- At least seven valid yearly values for a ten-year average.
- At least 24 valid years for a 1991–2020 climate normal.
- Explicit handling of Sweden's 23-hour and 25-hour daylight-saving transition days.
- No invented February 29 values. The climate normal is unavailable that day because the reference period contains only eight leap days.

Method details are in [Data sources](docs/data-sources.md) and [Calculations](docs/calculations.md), currently in Swedish.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Missing from search | Add the repository by link in Marketplace (2026.11+) or as a custom repository in HACS (2026.9 and 2026.10). |
| No version available | Check the Core version, the GitHub connection and the [stable release assets](https://github.com/Nicxe/smhi_weather_context/releases/latest). |
| Missing from Add integration | Restart Home Assistant and verify the folder contains `manifest.json` at the correct level. Refresh the browser and search again. |
| Historical or climate sensors unavailable | Allow the initial download to finish. Check station coverage, sample-count attributes, and SMHI service availability. |
| Only some sensors appear | Check enabled features and disabled entities. |
| A station repair is shown | Reconfigure the entry and select a compatible station. |
| Optional precipitation unavailable | The climate service may be temporarily unavailable or lack sufficient data. Current temperature and wind can still work. |

See [Troubleshooting notes](docs/troubleshooting.md) for more detail (currently in Swedish). Include your Home Assistant version, integration version, and relevant redacted logs when reporting a problem.

## Privacy

The integration collects no telemetry and requires no login to SMHI. Weather requests use HTTPS to `opendata-download-metobs.smhi.se` and `opendata-download-metanalys.smhi.se`.

Your configured coordinates are stored locally in Home Assistant. Climate requests send the precise coordinates to SMHI to select a grid point. Downloaded diagnostics remove location names and coordinates. Never post exact coordinates, complete location-bearing request URLs, credentials, or raw cache files in public issues. See [Privacy and security](docs/privacy.md).

## Updating and removing

Back up Home Assistant before updating. Keep your existing integration entries to preserve locations, entity IDs and automation references. Use the method that currently manages your installation.

- In **Marketplace**, install the update offered by Home Assistant and restart when prompted.
- In **HACS**, download the update and restart Home Assistant.
- For a **manual installation**, verify the new release ZIP and extract it into an empty folder. Move the old component folder outside `custom_components`, put the new folder in its place as `custom_components/smhi_weather_context/` and restart Home Assistant.

Check that each location loads and your existing sensors update. If an upgrade fails, save the redacted error details and restore the backup.

To uninstall, first remove all SMHI Weather Context entries under **Settings → Devices & services**. This lets the integration clean up its own cached data. Then uninstall the integration through Marketplace or HACS. For a manual installation, remove only `custom_components/smhi_weather_context/`. Restart Home Assistant. Do not edit Home Assistant's `.storage` files manually.

## Development and support

Contributions target **`dev`**. Releases follow **`dev → beta → main`**, using real merge commits for branch promotions. `beta` produces prereleases, `main` produces stable releases, and `dev` never publishes. Semantic-release prepares draft releases for maintainer review; newly created branches do not automatically release.

The repository includes Ruff lint and formatting checks, strict typing, Home Assistant tests with coverage thresholds, hassfest, HACS validation, dependency checks, and reproducible release packages with checksums and an SPDX software bill of materials. See [Testing](docs/testing.md), [Architecture](docs/architecture.md), and [Repository instructions](AGENTS.md). Advanced technical documents are currently in Swedish.

Use [GitHub Issues](https://github.com/Nicxe/smhi_weather_context/issues) for bugs and feature requests. Follow [SECURITY.md](SECURITY.md) for security concerns.

If SMHI Weather Context is useful to you, [star the repository](https://github.com/Nicxe/smhi_weather_context) to help others find it. The best way to support ongoing development is a [one-time or monthly GitHub sponsorship](https://github.com/sponsors/Nicxe). [Buy Niklas a coffee](https://buymeacoffee.com/niklasv) if you prefer a quick thank-you.

## License and attribution

The integration code is distributed under the [MIT License](LICENSE). Weather observations and climate data are provided by **SMHI** and remain subject to [SMHI's data usage terms](https://www.smhi.se/data/om-smhis-data/villkor-for-anvandning). Calculated comparisons are derived values, not official SMHI forecasts or warnings.
