"""Data coordinator for SMHI Weather Context."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SmhiApiError, SmhiApiResponseError
from .calculations import (
    LOCAL_TZ,
    compass_direction,
    completed_local_hour,
    corresponding_hour,
    day_mean_through_hour,
    hourly_mean,
    latest,
    mean_with_minimum,
    percentile_rank,
    subtract,
)
from .const import (
    ATTRIBUTION,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MIN_CLIMATE_NORMAL_SAMPLES,
    MIN_TEN_YEAR_SAMPLES,
    PARAM_TEMPERATURE,
    PARAM_WIND_DIRECTION,
    PARAM_WIND_GUST,
    PARAM_WIND_SPEED,
    STALE_AFTER,
)
from .history import NORMAL_PERIOD, DailyHistory, HistoryReader
from .metobs import MetObsClient
from .models import EntryOptions, Observation, SourceStatus, WeatherContextData
from .pthbv import PthbvClient
from .repairs import async_clear_station_issue, async_create_station_issue
from .storage import SourceCache

_LOGGER = logging.getLogger(__name__)


class SmhiWeatherContextCoordinator(DataUpdateCoordinator[WeatherContextData]):
    """Coordinate current observations and daily historical context."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        config_entry: ConfigEntry,
        options: EntryOptions,
        metobs: MetObsClient,
        pthbv: PthbvClient,
        cache: SourceCache,
        history_enabled: bool = True,
    ) -> None:
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            update_interval=DEFAULT_UPDATE_INTERVAL,
            config_entry=config_entry,
        )
        self.options = options
        self._entry = config_entry
        self.metobs = metobs
        self._reader = HistoryReader(hass, options, metobs, pthbv, cache)
        self._history_dates: dict[str, date] = {}
        self._history_retries: dict[str, tuple[date, int, datetime]] = {}
        self._precipitation_normals: dict[int, float] = {}
        self._temperature_history: list[Observation] = []
        self._wind_history: list[Observation] = []
        self._climate_values: dict[int, float] = {}
        self._precipitation_values: dict[int, float] = {}
        self._history_cached_at: datetime | None = None
        self._history_status: dict[str, SourceStatus] = {}
        self._current_status: dict[str, SourceStatus] = {}
        self._stations_validated_at: datetime | None = None
        self._invalid_sources: set[str] = set()
        self._history_enabled = history_enabled

    def enable_history(self) -> None:
        """Allow heavy history initialization after first setup completes."""
        self._history_enabled = True

    @property
    def source_status(self) -> dict[str, SourceStatus]:
        """Expose current and history sources without overwriting either status."""
        return {
            **self._current_status,
            **{
                f"{name}_history" if name in {"temperature", "wind"} else name: status
                for name, status in self._history_status.items()
            },
        }

    @staticmethod
    def _failed_status(
        previous: SourceStatus | None,
        attempted_at: datetime,
        error: BaseException | str,
    ) -> SourceStatus:
        """Preserve the last success without leaking provider messages or URLs."""
        return SourceStatus(
            available=False,
            last_update=previous.last_update if previous else None,
            last_attempt=attempted_at,
            last_success=previous.last_success if previous else None,
            error=error if isinstance(error, str) else type(error).__name__,
            http_status=error.http_status if isinstance(error, SmhiApiError) else None,
        )

    async def _async_update_data(self) -> WeatherContextData:
        try:
            await self._async_validate_stations()
            return await self._async_build_data()
        except SmhiApiError as err:
            raise UpdateFailed(str(err)) from err

    def _observation_sources(self) -> dict[str, tuple[str, int, int]]:
        """Map each observation to its Repairs group, parameter and station."""
        sources = {}
        if self.options.enable_temperature:
            sources["temperature"] = (
                "temperature",
                PARAM_TEMPERATURE,
                self.options.temperature_station_id,
            )
        if self.options.enable_wind:
            station = self.options.wind_station_id
            sources["wind_speed"] = ("wind", PARAM_WIND_SPEED, station)
            sources["wind_direction"] = ("wind", PARAM_WIND_DIRECTION, station)
            sources["wind_gust"] = ("wind", PARAM_WIND_GUST, station)
        return sources

    async def _async_validate_stations(self) -> None:
        now = datetime.now(UTC)
        if (
            self._stations_validated_at is not None
            and now - self._stations_validated_at < timedelta(days=1)
        ):
            return
        checks = self._observation_sources()
        results = await asyncio.gather(
            *(
                self.metobs.async_validate_station(parameter, station_id)
                for _, parameter, station_id in checks.values()
            ),
            return_exceptions=True,
        )
        stations: dict[str, int] = {}
        incompatible: set[str] = set()
        inconclusive: set[str] = set()
        for name, valid in zip(checks, results, strict=True):
            kind, _, station_id = checks[name]
            stations[kind] = station_id
            if isinstance(valid, SmhiApiError):
                # Metadata being offline says nothing about station compatibility.
                inconclusive.add(kind)
                continue
            if isinstance(valid, BaseException):
                raise valid
            if valid:
                self._invalid_sources.discard(name)
                continue
            self._invalid_sources.add(name)
            incompatible.add(kind)
            if name in {"temperature", "wind_speed"}:
                # Do not publish yesterday's archive through a live sibling.
                self._apply_history(kind, DailyHistory())
                self._history_dates.pop(kind, None)
                self._history_status.pop(kind, None)
                self._history_retries.pop(kind, None)
        for kind, station_id in stations.items():
            if kind in incompatible:
                async_create_station_issue(
                    self.hass,
                    self._entry.entry_id,
                    kind,
                    station_id,
                )
            elif kind not in inconclusive:
                async_clear_station_issue(self.hass, self._entry.entry_id, kind)
        self._stations_validated_at = now

    async def _async_build_data(self) -> WeatherContextData:
        now = datetime.now(UTC)
        target = completed_local_hour(now)
        today = now.astimezone(LOCAL_TZ).date()
        current_tasks: dict[str, Any] = {}
        statuses: dict[str, SourceStatus] = {}
        for name, (_, parameter, station_id) in self._observation_sources().items():
            if name in self._invalid_sources:
                statuses[name] = self._failed_status(
                    self._current_status.get(name), now, "StationUnavailable"
                )
                continue
            current_tasks[name] = self.metobs.async_latest_day(parameter, station_id)
        names = list(current_tasks)
        results = await asyncio.gather(*current_tasks.values(), return_exceptions=True)
        current: dict[str, tuple[list[Observation], dict[str, Any]]] = {}
        for name, result in zip(names, results, strict=True):
            previous_status = self._current_status.get(name)
            if isinstance(result, BaseException):
                statuses[name] = self._failed_status(previous_status, now, result)
                continue
            current[name] = result
            latest_item = latest(result[0])
            stale = latest_item is None or now - latest_item.time > STALE_AFTER
            statuses[name] = SourceStatus(
                available=latest_item is not None,
                stale=stale,
                last_update=latest_item.time if latest_item else None,
                last_attempt=now,
                last_success=(
                    datetime.now(UTC)
                    if latest_item is not None
                    else previous_status.last_success
                    if previous_status
                    else None
                ),
            )

        self._current_status = statuses
        if not current and names and not self.options.enable_climate:
            raise UpdateFailed("No current SMHI source is available")

        if self._history_enabled:

            def publish_partial(pending: set[str], switching: set[str]) -> None:
                snapshot = self._snapshot(current, target, now)
                if pending - switching:
                    snapshot.values["smhi_data_fresh"] = False
                # Keep only the pending station's last hourly comparisons,
                # including their original dates. Never reuse yesterday's
                # samples to calculate today's means or hide a completed error.
                for kind in pending & switching:
                    for offset in self.options.comparison_years:
                        key = f"{kind}_same_hour_{offset}_year"
                        if self.data.values.get(key) is not None:
                            snapshot.values[key] = self.data.values[key]
                            snapshot.attributes[key] = self.data.attributes[key]
                self.async_set_updated_data(snapshot)

            await self._async_load_history(
                target,
                today,
                publish=publish_partial if self.data is not None else None,
            )
        return self._snapshot(current, target, now)

    def _snapshot(
        self,
        current: dict[str, tuple[list[Observation], dict[str, Any]]],
        target: datetime,
        now: datetime,
    ) -> WeatherContextData:
        """Combine current observations with the history already available."""
        local_now = now.astimezone(LOCAL_TZ)
        today = local_now.date()
        data = WeatherContextData(source_status=self.source_status, updated_at=now)
        if "temperature" in current or self._temperature_history:
            self._populate_temperature(
                data, current.get("temperature", ([], {}))[0], target, now
            )
        if self.options.enable_wind:
            self._populate_wind(
                data,
                current.get("wind_speed", ([], {}))[0],
                current.get("wind_direction", ([], {}))[0],
                current.get("wind_gust", ([], {}))[0],
                target,
                now,
            )
        latest_current = [
            item
            for observations, _raw in current.values()
            if (item := latest(observations)) is not None
        ]
        data.values["smhi_last_observation"] = (
            max(item.time for item in latest_current) if latest_current else None
        )
        if self.options.enable_climate:
            # At 00:xx the last complete hour is yesterday's 23:00, but the
            # gridded normal already belongs to the new Swedish calendar day.
            climate_target = (
                target
                if target.date() == today
                else local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            )
            self._populate_climate(data, climate_target)
        data.values["smhi_last_historical_update"] = self._history_cached_at
        data.values["smhi_data_fresh"] = self._history_enabled and all(
            status.available and not status.stale
            for status in data.source_status.values()
        )
        return data

    async def _async_load_history(
        self,
        target: datetime,
        today: date,
        *,
        publish: Callable[[set[str], set[str]], None] | None = None,
    ) -> None:
        """Refresh only missing products. Never leave fetches running on unload."""
        days: dict[str, date] = {}
        if (
            self.options.enable_temperature
            and "temperature" not in self._invalid_sources
        ):
            days["temperature"] = target.date()
        if self.options.enable_wind and "wind_speed" not in self._invalid_sources:
            days["wind"] = target.date()
        if self.options.enable_climate:
            days["climate"] = today
            if self.options.enable_precipitation:
                days["precipitation_history"] = today

        now = datetime.now(UTC)
        due = {}
        switching_stations: set[str] = set()
        for name, day in days.items():
            retry = self._history_retries.get(name)
            if self._history_dates.get(name) == day:
                continue
            if retry is not None and retry[0] == day:
                if now < retry[2]:
                    continue
            else:
                # A stale fallback from today is still usable during its retry.
                # Samples for yesterday must never appear under today's date.
                previous = self._history_status.get(name)
                if name in {"temperature", "wind"} and previous and previous.available:
                    switching_stations.add(name)
                self._apply_history(name, DailyHistory())
            due[name] = day
        if not due:
            return

        async with asyncio.TaskGroup() as group:
            tasks = {
                group.create_task(self._async_refresh_source(name, day, now)): name
                for name, day in due.items()
            }
            if publish is not None:
                # Coalesce fast cache hits. While a service is slow, publish
                # current observations and completed sources without waiting.
                _, pending = await asyncio.wait(tasks, timeout=1)
                while pending:
                    publish({tasks[task] for task in pending}, switching_stations)
                    _, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED
                    )

        if self._invalid_sources.isdisjoint({"temperature", "wind_speed"}) and all(
            self._history_dates.get(name) == day for name, day in days.items()
        ):
            self._history_cached_at = max(
                timestamp
                for name in days
                if (timestamp := self._history_status[name].last_success) is not None
            )

    def _apply_history(self, name: str, samples: DailyHistory) -> None:
        if name == "temperature":
            self._temperature_history = samples.observations
        elif name == "wind":
            self._wind_history = samples.observations
        elif name == "climate":
            self._climate_values = samples.temperatures
            self._precipitation_normals = samples.precipitation
        else:
            self._precipitation_values = samples.precipitation

    async def _async_refresh_source(self, name: str, day: date, now: datetime) -> None:
        """Keep errors, retries and original retrieval times local to one product."""
        previous = self._history_status.get(name)
        period: tuple[int | None, int | None] = (None, None)
        samples = DailyHistory()
        failure: SmhiApiError | str | None = None
        try:
            if name in {"temperature", "wind"}:
                samples = await self._reader.async_archive(name, day, now)
            else:
                normals = name == "climate"
                period = NORMAL_PERIOD if normals else (1961, day.year - 1)

                def pending_normal(cached: DailyHistory) -> None:
                    # Make the validated temperature visible even while the
                    # combined temperature/rain request is still in flight.
                    self._apply_history(name, cached)
                    self._history_status[name] = SourceStatus(
                        available=True,
                        from_cache=True,
                        stale=True,
                        last_attempt=now,
                        last_success=cached.retrieved_at,
                        last_update=cached.retrieved_at,
                        period_start=period[0],
                        period_end=period[1],
                    )

                samples = await self._reader.async_climate(
                    day,
                    now,
                    normals=normals,
                    on_pending=pending_normal if normals else None,
                )
        except SmhiApiResponseError as err:
            failure = (
                "HistoryValidationError"
                if name in {"temperature", "wind"} and err.http_status is None
                else err
            )
        except SmhiApiError as err:
            failure = err
        except TypeError, ValueError:
            failure = "HistoryValidationError"
        except OSError:
            failure = "HistoryCacheError"
        else:
            failure = samples.fallback_error

        self._apply_history(name, samples)
        if failure is not None:
            status = self._failed_status(previous, now, failure)
            if samples.from_cache:
                status = replace(
                    status,
                    available=True,
                    stale=True,
                    from_cache=True,
                    last_update=samples.retrieved_at,
                    last_success=samples.retrieved_at,
                )
            self._history_dates.pop(name, None)
            retry = self._history_retries.get(name)
            count = min(retry[1] + 1, 5) if retry and retry[0] == day else 1
            # First retry on the next regular refresh, then back off to six hours.
            delay = min(
                DEFAULT_UPDATE_INTERVAL * (2 ** (count - 1)), timedelta(hours=6)
            )
            self._history_retries[name] = (day, count, now + delay)
            if previous is None or previous.error is None:
                detail = (
                    f"{status.error}; HTTP {status.http_status}"
                    if status.http_status
                    else status.error
                )
                _LOGGER.warning(
                    "SMHI %s history is unavailable (%s)",
                    name.removesuffix("_history"),
                    detail,
                )
        else:
            retrieved = samples.retrieved_at
            status = SourceStatus(
                available=True,
                last_attempt=now,
                last_update=retrieved,
                last_success=retrieved,
                from_cache=samples.from_cache,
            )
            self._history_dates[name] = day
            self._history_retries.pop(name, None)
            if previous is not None and previous.error is not None:
                _LOGGER.info(
                    "SMHI %s history is available again", name.removesuffix("_history")
                )
        self._history_status[name] = replace(
            status, period_start=period[0], period_end=period[1]
        )

    @staticmethod
    def _target_for_year(target: datetime, year: int) -> datetime | None:
        return corresponding_hour(target, year)

    def _populate_comparisons(
        self,
        data: WeatherContextData,
        kind: str,
        current: list[Observation],
        observations: list[Observation],
        target: datetime,
        now: datetime,
    ) -> None:
        """Calculate both station products over the same completed local hours."""
        has_hours_today = target.date() == now.astimezone(LOCAL_TZ).date()
        today_mean, count, expected = (
            day_mean_through_hour(current, target) if has_hours_today else (None, 0, 0)
        )
        end = target.astimezone(UTC) + timedelta(hours=1)
        last_used = (
            latest(
                item
                for item in current
                if item.time.astimezone(UTC) < end
                and item.time.astimezone(LOCAL_TZ).date() == target.date()
            )
            if count
            else None
        )
        temperature = kind == "temperature"
        station_id = (
            self.options.temperature_station_id
            if temperature
            else self.options.wind_station_id
        )
        station_name = (
            self.options.temperature_station_name
            if temperature
            else self.options.wind_station_name
        )
        distance = (
            self.options.temperature_station_distance_km
            if temperature
            else self.options.wind_station_distance_km
        )
        history = self._history_status.get(kind)
        history_quality = "stale" if history and history.stale else "good"
        current_status = data.source_status[
            "temperature" if temperature else "wind_speed"
        ]
        today_key = f"{kind}_today_mean"
        data.values[today_key] = today_mean
        data.attributes[today_key] = self._common_attributes(
            station_id,
            target,
            count,
            station_name=station_name,
            station_distance_km=distance,
            data_quality="partial"
            if today_mean is None
            else "stale"
            if current_status.stale
            else "good",
            last_source_update=last_used.time if last_used else None,
        )
        data.attributes[today_key]["expected_hours"] = expected

        def historical_attributes(
            value: float | None, period: str, samples: int, when: datetime | None
        ) -> dict[str, Any]:
            return self._common_attributes(
                station_id,
                when,
                samples,
                station_name=station_name,
                station_distance_km=distance,
                comparison_period=period,
                data_quality=history_quality if value is not None else "unavailable",
                last_source_update=history.last_update if history else None,
            )

        daily: dict[int, float] = {}
        offsets = sorted(set(self.options.comparison_years) | set(range(1, 11)))
        for offset in offsets:
            year = target.year - offset
            when = self._target_for_year(target, year)
            day, hours, _ = (
                day_mean_through_hour(observations, when)
                if when is not None and has_hours_today
                else (None, 0, 0)
            )
            if day is not None:
                daily[year] = day
            if offset not in self.options.comparison_years:
                continue
            hour = hourly_mean(observations, when) if when is not None else None
            for metric, value, samples in (
                ("same_hour", hour, int(hour is not None)),
                ("today_mean", day, hours),
            ):
                key = f"{kind}_{metric}_{offset}_year"
                data.values[key] = value
                data.attributes[key] = historical_attributes(
                    value, f"{offset} year", samples, when
                )
                data.attributes[key]["comparison_time"] = target

        ten_years = sorted(year for year in daily if year >= target.year - 10)
        ten_mean, _ = mean_with_minimum(
            (daily[year] for year in ten_years), MIN_TEN_YEAR_SAMPLES
        )
        years = sorted(daily)
        samples_all = list(daily.values())
        period = f"{target.year - 10}-{target.year - 1}"
        period += "".join(
            f", {target.year - offset}" for offset in offsets if offset > 10
        )

        def publish(
            metric: str,
            value: float | None,
            sample_years: list[int],
            comparison_period: str,
            *,
            uses_today: bool = False,
        ) -> None:
            key = f"{kind}_{metric}"
            data.values[key] = value
            attrs = historical_attributes(
                value, comparison_period, len(sample_years), target
            )
            attrs["sample_years"] = sample_years
            if uses_today:
                self._add_current_context(attrs, data.attributes[today_key])
            data.attributes[key] = attrs

        publish("10_year_mean", ten_mean, ten_years, "10 years")
        publish(
            "deviation_10_year",
            subtract(today_mean, ten_mean),
            ten_years,
            "10 years",
            uses_today=True,
        )
        publish(
            "historical_percentile",
            percentile_rank(
                today_mean, samples_all, minimum_samples=MIN_TEN_YEAR_SAMPLES
            ),
            years,
            period,
            uses_today=True,
        )
        if temperature:
            publish("historical_max", max(samples_all, default=None), years, period)
            publish("historical_min", min(samples_all, default=None), years, period)

    @staticmethod
    def _add_current_context(attrs: dict[str, Any], today: dict[str, Any]) -> None:
        """Keep both original retrieval time and the last contributing observation."""
        attrs["current_sample_count"] = today.get("sample_count", 0)
        attrs["current_observation_time"] = today.get("last_source_update")
        if today.get("data_quality") == "stale" and attrs["data_quality"] == "good":
            attrs["data_quality"] = "stale"

    def _common_attributes(
        self,
        station_id: int | None,
        observation_time: datetime | None,
        sample_count: int | None = None,
        source: str = "MetObs",
        *,
        station_name: str = "",
        station_distance_km: float | None = None,
        comparison_period: str | None = None,
        data_quality: str = "good",
        quality_flag: str | None = None,
        last_source_update: datetime | None = None,
    ) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            "source_product": source,
            "station_id": station_id,
            "station_name": station_name or None,
            "station_distance_km": station_distance_km,
            "observation_time": observation_time,
            "comparison_period": comparison_period,
            "sample_count": sample_count,
            "data_quality": data_quality,
            "quality_flag": quality_flag,
            "last_source_update": last_source_update,
            "attribution": ATTRIBUTION,
        }
        return {key: value for key, value in attributes.items() if value is not None}

    def _populate_temperature(
        self,
        data: WeatherContextData,
        current: list[Observation],
        target: datetime,
        now: datetime,
    ) -> None:
        current_latest = latest(current)
        data.values["temperature_now"] = (
            current_latest.value if current_latest else None
        )
        station_id = self.options.temperature_station_id
        data.attributes["temperature_now"] = self._common_attributes(
            station_id,
            current_latest.time if current_latest else None,
            station_name=self.options.temperature_station_name,
            station_distance_km=self.options.temperature_station_distance_km,
            data_quality=(
                "unavailable"
                if current_latest is None
                else "stale"
                if now - current_latest.time > STALE_AFTER
                else "good"
            ),
            quality_flag=current_latest.quality if current_latest else None,
            last_source_update=current_latest.time if current_latest else None,
        )
        data.source_status.setdefault(
            "temperature",
            SourceStatus(
                available=current_latest is not None,
                stale=current_latest is None or now - current_latest.time > STALE_AFTER,
                last_update=current_latest.time if current_latest else None,
            ),
        )

        self._populate_comparisons(
            data, "temperature", current, self._temperature_history, target, now
        )

    def _populate_climate(self, data: WeatherContextData, target: datetime) -> None:
        """Populate PTHBV climate and optional precipitation context."""
        climate_samples = [
            value
            for year, value in self._climate_values.items()
            if 1991 <= year <= 2020
        ]
        climate_normal, climate_count = mean_with_minimum(
            climate_samples, MIN_CLIMATE_NORMAL_SAMPLES
        )
        today_mean = data.values.get("temperature_today_mean")
        comparable_temperature = (
            float(today_mean) if isinstance(today_mean, (int, float)) else None
        )
        data.values["temperature_climate_normal"] = climate_normal
        data.values["temperature_climate_anomaly"] = subtract(
            comparable_temperature, climate_normal
        )
        status = self._history_status.get("climate")
        cached_at = status.last_update if status else None
        quality = "stale" if status and status.stale else "good"
        for key, source in (
            ("temperature_climate_normal", "PTHBV"),
            ("temperature_climate_anomaly", "MetObs and PTHBV"),
        ):
            data.attributes[key] = self._common_attributes(
                None,
                target,
                climate_count,
                source,
                data_quality=quality if data.values[key] is not None else "unavailable",
                comparison_period="1991-2020",
                last_source_update=cached_at,
            )
        anomaly = data.attributes["temperature_climate_anomaly"]
        today = data.attributes.get("temperature_today_mean", {})
        for attribute in ("station_id", "station_name", "station_distance_km"):
            if attribute in today:
                anomaly[attribute] = today[attribute]
        self._add_current_context(anomaly, today)
        if not self.options.enable_precipitation:
            return
        history = self._history_status.get("precipitation_history")
        reference = self._precipitation_normals
        # The annual precipitation series also contains the full normal period.
        if self._precipitation_values and (
            not reference or (status and status.stale and history and not history.stale)
        ):
            reference = self._precipitation_values
            quality = "stale" if history and history.stale else "good"
            cached_at = history.last_update if history else None
        normal, normal_count = mean_with_minimum(
            (value for year, value in reference.items() if 1991 <= year <= 2020),
            MIN_CLIMATE_NORMAL_SAMPLES,
        )
        recent, recent_count = mean_with_minimum(
            (
                self._precipitation_values.get(target.year - offset)
                for offset in range(1, 11)
            ),
            MIN_TEN_YEAR_SAMPLES,
        )
        all_values = list(self._precipitation_values.values())
        data.values.update(
            {
                "precipitation_climate_normal": normal,
                "precipitation_10_year_mean": recent,
                "precipitation_historical_max": max(all_values, default=None),
            }
        )
        data.attributes["precipitation_climate_normal"] = self._common_attributes(
            None,
            target,
            normal_count,
            "PTHBV",
            data_quality=quality if normal is not None else "unavailable",
            comparison_period="1991-2020",
            last_source_update=cached_at,
        )
        history_quality = "stale" if history and history.stale else "good"
        for key, count, period in (
            (
                "precipitation_10_year_mean",
                recent_count,
                f"{target.year - 10}-{target.year - 1}",
            ),
            (
                "precipitation_historical_max",
                len(all_values),
                f"1961-{target.year - 1}",
            ),
        ):
            data.attributes[key] = self._common_attributes(
                None,
                target,
                count,
                "PTHBV",
                comparison_period=period,
                data_quality=history_quality
                if data.values[key] is not None
                else "unavailable",
                last_source_update=history.last_update if history else None,
            )

    def _populate_wind(
        self,
        data: WeatherContextData,
        speed: list[Observation],
        direction: list[Observation],
        gust: list[Observation],
        target: datetime,
        now: datetime,
    ) -> None:
        speed_latest = latest(speed)
        direction_latest = latest(direction)
        gust_latest = latest(gust)
        degrees = direction_latest.value if direction_latest else None
        data.values.update(
            {
                "wind_speed_now": speed_latest.value if speed_latest else None,
                # SMHI uses 0 for calm or variable wind. Exclude it from angles.
                "wind_direction_degrees": None if degrees == 0 else degrees,
                "wind_direction": compass_direction(degrees),
                "wind_gust": gust_latest.value if gust_latest else None,
            }
        )
        station_id = self.options.wind_station_id
        for key, source, item in (
            ("wind_speed_now", "wind_speed", speed_latest),
            ("wind_direction", "wind_direction", direction_latest),
            ("wind_gust", "wind_gust", gust_latest),
        ):
            status = data.source_status.setdefault(
                source,
                SourceStatus(
                    available=item is not None,
                    stale=item is None or now - item.time > STALE_AFTER,
                    last_update=item.time if item else None,
                ),
            )
            data.attributes[key] = self._common_attributes(
                station_id,
                item.time if item else None,
                station_name=self.options.wind_station_name,
                station_distance_km=self.options.wind_station_distance_km,
                data_quality=(
                    "unavailable" if not item else "stale" if status.stale else "good"
                ),
                quality_flag=item.quality if item else None,
                last_source_update=item.time if item else None,
            )
        data.attributes["wind_direction_degrees"] = dict(
            data.attributes["wind_direction"]
        )
        if degrees == 0:
            data.attributes["wind_direction_degrees"]["data_quality"] = "unavailable"
        self._populate_comparisons(data, "wind", speed, self._wind_history, target, now)
