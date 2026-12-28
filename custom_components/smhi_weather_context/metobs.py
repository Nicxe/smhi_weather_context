"""MetObs station discovery and observation parsing."""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from io import StringIO
import math
import re
from typing import Any

from .api import SmhiApiClient, SmhiApiResponseError, build_url
from .calculations import LOCAL_TZ
from .const import METOBS_BASE_URL, PARAM_WIND_DIRECTION
from .models import Location, Observation, Station

# fromisoformat also accepts week dates, offsets and 24:00 on the next day.
_ARCHIVE_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}")


def _from_millis(value: float) -> datetime:
    return datetime.fromtimestamp(float(value) / 1000, tz=UTC)


def _distance_km(a: Location, latitude: float, longitude: float) -> float:
    radius = 6371.0088
    lat1, lat2 = math.radians(a.latitude), math.radians(latitude)
    delta_lat = lat2 - lat1
    delta_lon = math.radians(longitude - a.longitude)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


class MetObsClient:
    """Documented MetObs download API."""

    def __init__(self, client: SmhiApiClient) -> None:
        self._client = client

    async def async_stations(
        self, parameter: int, location: Location, oldest_year: int
    ) -> list[Station]:
        """Return active stations with enough metadata history, ranked deterministically."""
        data = await self._client.async_get_json(
            build_url(
                f"{METOBS_BASE_URL}/parameter/{parameter}.json",
                {"measuringStations": "core"},
            )
        )
        raw_stations = data.get("station")
        if not isinstance(raw_stations, list):
            raise SmhiApiResponseError("MetObs station list is missing")
        cutoff = datetime(oldest_year, 1, 1, tzinfo=UTC)
        stations: list[Station] = []
        for raw in raw_stations:
            if not isinstance(raw, dict) or not raw.get("active"):
                continue
            try:
                start = _from_millis(raw["from"])
                end = _from_millis(raw["to"])
                station = Station(
                    station_id=int(raw["id"]),
                    name=str(raw["name"]),
                    latitude=float(raw["latitude"]),
                    longitude=float(raw["longitude"]),
                    height=float(raw["height"])
                    if raw.get("height") is not None
                    else None,
                    active=True,
                    from_time=start,
                    to_time=end,
                    distance_km=round(
                        _distance_km(
                            location, float(raw["latitude"]), float(raw["longitude"])
                        ),
                        1,
                    ),
                    has_current=True,
                    has_archive=start <= cutoff,
                )
            except KeyError, TypeError, ValueError, OverflowError:
                continue
            if station.has_archive:
                stations.append(station)
        return sorted(
            stations,
            key=lambda item: (
                not item.has_archive,
                not item.active,
                item.distance_km,
                item.station_id,
            ),
        )

    async def async_validate_station(self, parameter: int, station_id: int) -> bool:
        """Confirm current and corrected periods for a selected station."""
        try:
            data = await self._client.async_get_json(
                f"{METOBS_BASE_URL}/parameter/{parameter}/station/{station_id}.json"
            )
        except SmhiApiResponseError as err:
            if err.http_status in {404, 410}:
                return False
            raise
        raw_periods = data.get("period")
        if not isinstance(raw_periods, list) or not raw_periods:
            raise SmhiApiResponseError("MetObs station periods are missing")
        periods: set[str] = set()
        for item in raw_periods:
            key = item.get("key") if isinstance(item, dict) else None
            if not isinstance(key, str) or not key.strip():
                raise SmhiApiResponseError("Invalid MetObs station period")
            periods.add(key)
        return {"latest-day", "corrected-archive"}.issubset(periods)

    async def async_latest_day(
        self, parameter: int, station_id: int
    ) -> tuple[list[Observation], dict[str, Any]]:
        """Fetch the latest day for one parameter and station."""
        data = await self._client.async_get_json(
            f"{METOBS_BASE_URL}/parameter/{parameter}/station/{station_id}/"
            "period/latest-day/data.json"
        )
        values = data.get("value")
        if not isinstance(values, list):
            raise SmhiApiResponseError("MetObs values are missing")
        observations: list[Observation] = []
        for raw in values:
            if not isinstance(raw, dict):
                continue
            try:
                quality = str(raw.get("quality", "")).upper()
                value = float(raw["value"])
                if parameter == PARAM_WIND_DIRECTION and not 0 <= value <= 360:
                    continue
                if quality in {"G", "Y"} and math.isfinite(value):
                    observations.append(
                        Observation(
                            time=_from_millis(raw["date"]),
                            value=value,
                            quality=quality,
                        )
                    )
            except KeyError, TypeError, ValueError, OverflowError:
                continue
        return observations, data

    async def async_corrected_archive(self, parameter: int, station_id: int) -> str:
        """Fetch corrected historical CSV for one station and parameter."""
        return await self._client.async_get_text(
            f"{METOBS_BASE_URL}/parameter/{parameter}/station/{station_id}/"
            "period/corrected-archive/data.csv"
        )


def parse_archive_for_dates(
    text: str,
    *,
    month: int,
    day: int,
    years: set[int],
) -> list[Observation]:
    """Validate the archive and extract observations for the requested Swedish days."""
    lines = StringIO(text, newline="")
    for line in lines:
        if line.startswith("Datum;"):
            fields = line.rstrip().split(";", 4)
            if (
                len(fields) < 4
                or fields[1] not in {"Tid (UTC)", "Tid"}
                or not fields[2].strip()
                or fields[3] != "Kvalitet"
            ):
                raise SmhiApiResponseError("MetObs archive data header is invalid")
            break
    else:
        raise SmhiApiResponseError("MetObs archive data header is missing")

    # Each Swedish day spans two UTC dates. Only materialize observations for
    # these windows, while still validating the rest of the archive for caching.
    windows: dict[str, tuple[datetime, datetime]] = {}
    for year in years:
        try:
            midnight = datetime(year, month, day, tzinfo=LOCAL_TZ)
        except ValueError:
            # February 29 has no counterpart in a non-leap year.
            continue
        start = midnight.astimezone(UTC)
        end = (midnight + timedelta(days=1)).astimezone(UTC)
        for utc_date in (start.date(), end.date()):
            windows[utc_date.isoformat()] = (start, end)

    observations: list[Observation] = []
    total = valid = 0
    try:
        for row in csv.reader(lines, delimiter=";", strict=True):
            if not row:
                continue
            total += 1
            if len(row) < 4:
                continue
            raw_time = f"{row[0]}T{row[1]}"
            if not _ARCHIVE_TIMESTAMP.fullmatch(raw_time):
                continue
            try:
                instant = datetime.fromisoformat(raw_time)
                value = float(row[2])
            except ValueError:
                continue
            quality = row[3].strip().upper()
            if not math.isfinite(value) or len(quality) != 1:
                continue
            valid += 1
            if row[0] not in windows or quality not in {"G", "Y"}:
                continue
            start, end = windows[row[0]]
            timestamp = instant.replace(tzinfo=UTC)
            if start <= timestamp < end:
                observations.append(
                    Observation(time=timestamp, value=value, quality=quality)
                )
    except csv.Error as err:
        raise SmhiApiResponseError("MetObs archive CSV is malformed") from err
    # Tolerate isolated bad rows, but never cache an empty or mostly corrupt
    # response. Quality flags and gaps on a particular date do not imply damage.
    if not valid or valid * 2 < total:
        raise SmhiApiResponseError("MetObs archive has insufficient valid rows")
    return observations
