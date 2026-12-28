"""Focused offline branch coverage for the SMHI coordinator."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from test_pthbv import complete_pthbv

from custom_components.smhi_weather_context import coordinator as coordinator_module
from custom_components.smhi_weather_context.api import SmhiApiError
from custom_components.smhi_weather_context.const import (
    ATTRIBUTION,
    PARAM_TEMPERATURE,
    PARAM_WIND_SPEED,
)
from custom_components.smhi_weather_context.coordinator import (
    SmhiWeatherContextCoordinator,
)
from custom_components.smhi_weather_context.models import (
    EntryOptions,
    Location,
    Observation,
    WeatherContextData,
)
from custom_components.smhi_weather_context.storage import CacheRecord

pytestmark = pytest.mark.asyncio

LOCAL_TZ = ZoneInfo("Europe/Stockholm")


class _Hass:
    """Minimal executor facade with explicit keyword support for unit isolation."""

    async def async_add_executor_job(self, target, *args, **kwargs):
        return target(*args, **kwargs)


class _Entry:
    """Minimal config entry accepted by DataUpdateCoordinator."""

    entry_id = "entry-coordinator-coverage"

    def __init__(self) -> None:
        self.unload_callbacks: list[object] = []

    def async_on_unload(self, callback) -> None:
        self.unload_callbacks.append(callback)


def _options(
    *,
    temperature: bool = True,
    wind: bool = False,
    climate: bool = False,
    precipitation: bool = False,
    comparison_years: tuple[int, ...] = (1, 2, 3, 10),
) -> EntryOptions:
    return EntryOptions(
        location=Location("Coverage location", 57.70, 11.97),
        temperature_station_id=71420,
        wind_station_id=72420,
        comparison_years=comparison_years,
        enable_temperature=temperature,
        enable_wind=wind,
        enable_climate=climate,
        enable_precipitation=precipitation,
    )


def _coordinator(
    *, options: EntryOptions
) -> tuple[
    SmhiWeatherContextCoordinator,
    SimpleNamespace,
    SimpleNamespace,
    SimpleNamespace,
]:
    metobs = SimpleNamespace(
        async_latest_day=AsyncMock(),
        async_validate_station=AsyncMock(return_value=True),
        async_corrected_archive=AsyncMock(),
    )
    pthbv = SimpleNamespace(async_daily=AsyncMock())
    cache = SimpleNamespace(
        async_get=AsyncMock(return_value=None),
        async_set=AsyncMock(
            side_effect=lambda *_args: coordinator_module.datetime.now(UTC)
        ),
    )
    coordinator = SmhiWeatherContextCoordinator(
        _Hass(),
        config_entry=_Entry(),
        options=options,
        metobs=metobs,
        pthbv=pthbv,
        cache=cache,
    )
    return coordinator, metobs, pthbv, cache


def _target(year: int = 2025, month: int = 1, day: int = 15, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=LOCAL_TZ)


def _observation(target: datetime, value: float, *, quality: str = "G") -> Observation:
    return Observation(target.astimezone(UTC) + timedelta(minutes=30), value, quality)


def _history_for_years(target: datetime, values: range) -> list[Observation]:
    observations: list[Observation] = []
    for offset, value in enumerate(values, start=1):
        historical_target = SmhiWeatherContextCoordinator._target_for_year(
            target, target.year - offset
        )
        assert historical_target is not None
        observations.append(_observation(historical_target, float(value)))
    return observations


def _archive(value: float) -> str:
    """One historical sample in the Swedish midnight hour of January 15."""
    return f"Datum;Tid (UTC);Varde;Kvalitet\n2024-01-14;23:30:00;{value};G"


def _record(payload: str) -> CacheRecord:
    return CacheRecord(
        payload=payload,
        stored_at=datetime.now(UTC) - timedelta(days=1),
        metadata={},
    )


async def test_update_wraps_smhi_error_without_network_details() -> None:
    """Coordinator updates convert source failures to Home Assistant failures."""
    coordinator, _, _, _ = _coordinator(options=_options())
    coordinator._async_validate_stations = AsyncMock(
        side_effect=SmhiApiError("source unavailable")
    )

    with pytest.raises(UpdateFailed, match="source unavailable"):
        await coordinator._async_update_data()


async def test_update_returns_successful_coordinator_data() -> None:
    """A successful update validates stations before returning built data."""
    coordinator, _, _, _ = _coordinator(options=_options())
    expected = WeatherContextData(values={"temperature_now": 4.0})
    coordinator._async_validate_stations = AsyncMock()
    coordinator._async_build_data = AsyncMock(return_value=expected)

    result = await coordinator._async_update_data()

    assert result is expected
    coordinator._async_validate_stations.assert_awaited_once_with()
    coordinator._async_build_data.assert_awaited_once_with()


async def test_station_validation_is_throttled_and_tracks_each_kind() -> None:
    """Daily validation reports one bad wind parameter without changing temperature."""
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=True, wind=True)
    )
    metobs.async_validate_station.side_effect = [True, True, False, True]

    with (
        patch(
            "custom_components.smhi_weather_context.coordinator."
            "async_create_station_issue"
        ) as create_issue,
        patch(
            "custom_components.smhi_weather_context.coordinator."
            "async_clear_station_issue"
        ) as clear_issue,
    ):
        await coordinator._async_validate_stations()
        await coordinator._async_validate_stations()

    assert metobs.async_validate_station.await_count == 4
    assert coordinator._invalid_sources == {"wind_direction"}
    clear_issue.assert_called_once_with(
        coordinator.hass, "entry-coordinator-coverage", "temperature"
    )
    create_issue.assert_called_once_with(
        coordinator.hass, "entry-coordinator-coverage", "wind", 72420
    )


async def test_station_validation_accepts_entry_without_metobs_sources() -> None:
    """A climate-only entry has no station validation requests."""
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=False, climate=True)
    )

    await coordinator._async_validate_stations()

    metobs.async_validate_station.assert_not_awaited()
    assert coordinator._stations_validated_at is not None


async def test_invalid_wind_is_isolated_from_valid_temperature() -> None:
    """An invalid wind station marks all wind sources but keeps temperature live."""
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=True, wind=True)
    )
    coordinator._invalid_sources.update({"wind_speed", "wind_direction", "wind_gust"})
    target = _target()
    metobs.async_latest_day.return_value = ([_observation(target, 5.0)], {})
    metobs.async_corrected_archive.return_value = _archive(1.0)

    with patch(
        "custom_components.smhi_weather_context.coordinator.datetime", wraps=datetime
    ) as clock:
        clock.now.return_value = target.astimezone(UTC) + timedelta(hours=1)
        data = await coordinator._async_build_data()

    assert data.values["temperature_now"] == 5.0
    assert data.values["temperature_same_hour_1_year"] == 1.0
    assert all(
        data.source_status[key].error == "StationUnavailable"
        for key in ("wind_speed", "wind_direction", "wind_gust")
    )
    metobs.async_latest_day.assert_awaited_once_with(PARAM_TEMPERATURE, 71420)
    metobs.async_corrected_archive.assert_awaited_once_with(PARAM_TEMPERATURE, 71420)


async def test_all_requested_current_sources_can_fail_together() -> None:
    """A cycle fails when every requested current source fails."""
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=True, wind=True)
    )
    metobs.async_latest_day.side_effect = SmhiApiError("offline")

    with pytest.raises(UpdateFailed, match="No current SMHI source"):
        await coordinator._async_build_data()

    assert metobs.async_latest_day.await_count == 4


async def test_build_reloads_history_and_keeps_partial_wind_metrics() -> None:
    """Successful wind speed remains useful when direction and gust fail."""
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=False, wind=True)
    )
    target = _target()
    speed = _observation(target, 4.5)

    async def _latest(parameter: int, _station: int):
        if parameter == PARAM_WIND_SPEED:
            return [speed], {}
        raise SmhiApiError("partial wind outage")

    metobs.async_latest_day.side_effect = _latest
    metobs.async_corrected_archive.return_value = _archive(2.0)

    with patch(
        "custom_components.smhi_weather_context.coordinator.datetime", wraps=datetime
    ) as clock:
        clock.now.return_value = target.astimezone(UTC) + timedelta(hours=1)
        data = await coordinator._async_build_data()

    metobs.async_corrected_archive.assert_awaited_once_with(PARAM_WIND_SPEED, 72420)
    assert data.values["wind_same_hour_1_year"] == 2.0
    assert data.values["wind_speed_now"] == 4.5
    assert data.values["smhi_last_observation"] == speed.time
    assert data.values["wind_direction"] is None
    assert data.values["wind_gust"] is None
    assert data.source_status["wind_direction"].error == "SmhiApiError"
    assert data.source_status["wind_gust"].error == "SmhiApiError"


async def test_history_loads_temperature_wind_and_climate_sources() -> None:
    """A successful daily refresh maps the four independent history products."""
    coordinator, metobs, pthbv, cache = _coordinator(
        options=_options(temperature=True, wind=True, climate=True, precipitation=True)
    )
    target = _target()

    async def archive(parameter: int, station: int) -> str:
        return {
            (PARAM_TEMPERATURE, 71420): _archive(1.0),
            (PARAM_WIND_SPEED, 72420): _archive(2.0),
        }[parameter, station]

    async def daily(_location, start, end, **kwargs):
        series = complete_pthbv(start, end)
        point = series["point_values"][0]
        if start == 1991:
            assert end == 2020
            assert kwargs == {"precipitation": True}
            point["p"] = [5.0] * len(series["dates"])
        else:
            assert (start, end) == (1961, 2024)
            assert kwargs == {"precipitation_only": True}
            del point["t"]
            point["p"] = [6.0] * len(series["dates"])
        return series

    metobs.async_corrected_archive.side_effect = archive
    pthbv.async_daily.side_effect = daily
    await coordinator._async_load_history(target, target.date())

    assert coordinator._temperature_history == [_observation(_target(2024), 1.0)]
    assert coordinator._wind_history == [_observation(_target(2024), 2.0)]
    assert coordinator._climate_values == dict.fromkeys(range(1991, 2021), 12.1)
    assert coordinator._precipitation_normals == dict.fromkeys(range(1991, 2021), 5.0)
    assert coordinator._precipitation_values == dict.fromkeys(range(1961, 2025), 6.0)
    assert coordinator._history_dates == dict.fromkeys(
        ("temperature", "wind", "climate", "precipitation_history"), target.date()
    )
    assert all(status.available for status in coordinator._history_status.values())
    assert cache.async_set.await_count == 4


async def test_failed_history_is_retried_on_next_refresh(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retry only the failed source with increasing delays, logging each transition."""
    caplog.set_level(logging.INFO)
    coordinator, metobs, _, _ = _coordinator(options=_options(wind=True))
    target = _target()
    delays = (30, 60, 120, 240, 360, 360)
    attempts = 0

    async def archive(parameter: int, station: int) -> str:
        nonlocal attempts
        if parameter == PARAM_WIND_SPEED:
            return _archive(2.0)
        attempts += 1
        if attempts <= len(delays):
            raise SmhiApiError("offline")
        return _archive(1.0)

    metobs.async_corrected_archive.side_effect = archive
    with patch(
        "custom_components.smhi_weather_context.coordinator.datetime", wraps=datetime
    ) as clock:
        now = target.astimezone(UTC) + timedelta(hours=1)
        for index, delay in enumerate(delays, start=1):
            clock.now.return_value = now
            await coordinator._async_load_history(target, target.date())
            assert coordinator._history_dates == {"wind": target.date()}
            assert coordinator._history_status["temperature"].error == "SmhiApiError"
            assert attempts == index
            now += timedelta(minutes=delay)
            clock.now.return_value = now - timedelta(seconds=1)
            await coordinator._async_load_history(target, target.date())
            assert attempts == index
        clock.now.return_value = now
        await coordinator._async_load_history(target, target.date())

    assert not coordinator._history_retries
    assert coordinator._history_dates["temperature"] == target.date()
    assert coordinator._history_status["temperature"].available
    assert coordinator._temperature_history == [_observation(_target(2024), 1.0)]
    assert metobs.async_corrected_archive.await_count == len(delays) + 2
    assert (
        caplog.messages.count("SMHI temperature history is unavailable (SmhiApiError)")
        == 1
    )
    assert caplog.messages.count("SMHI temperature history is available again") == 1


@pytest.mark.parametrize("error", [ValueError("bad csv"), TypeError("bad schema")])
async def test_history_parse_failure_is_retryable(error: Exception) -> None:
    """Malformed history is never cached or marked complete."""
    coordinator, metobs, _, cache = _coordinator(options=_options())
    metobs.async_corrected_archive.return_value = _archive(1.0)
    target = _target()
    with patch.object(coordinator.hass, "async_add_executor_job", side_effect=error):
        await coordinator._async_load_history(target, target.date())

    assert "temperature" not in coordinator._history_dates
    assert coordinator._history_status["temperature"].error == "HistoryValidationError"
    assert "temperature" in coordinator._history_retries
    cache.async_set.assert_not_awaited()


async def test_history_cache_write_error_leaves_independent_wind_available() -> None:
    """A failed cache write is classified separately from malformed source data."""
    coordinator, metobs, _, cache = _coordinator(options=_options(wind=True))
    metobs.async_corrected_archive.return_value = _archive(2.0)

    async def save(_key, _payload, metadata):
        if metadata["parameter"] == PARAM_TEMPERATURE:
            raise OSError("private cache path")
        return datetime.now(UTC)

    cache.async_set.side_effect = save
    target = _target()
    await coordinator._async_load_history(target, target.date())

    assert coordinator._history_dates == {"wind": target.date()}
    assert coordinator._history_status["temperature"].error == "HistoryCacheError"
    assert coordinator._wind_history == [_observation(_target(2024), 2.0)]
    assert "private cache path" not in repr(coordinator.source_status)


async def test_history_with_only_invalid_stations_completes_without_tasks() -> None:
    """Invalid station kinds are skipped instead of causing source I/O."""
    coordinator, metobs, _, cache = _coordinator(options=_options(wind=True))
    coordinator._invalid_sources.update(
        {"temperature", "wind_speed", "wind_direction", "wind_gust"}
    )
    target = _target()

    await coordinator._async_load_history(target, target.date())

    assert coordinator._history_dates == {}
    assert coordinator._history_status == {}
    assert coordinator._history_retries == {}
    cache.async_get.assert_not_awaited()
    metobs.async_corrected_archive.assert_not_awaited()


async def test_archive_cache_fresh_fetch_write_and_total_failure() -> None:
    """Archive caching covers fresh hits, validated writes, and no-fallback errors."""
    coordinator, metobs, _, cache = _coordinator(options=_options())
    reader = coordinator._reader
    day = _target().date()
    record = _record(_archive(1.0))
    now = datetime.now(UTC)
    cache.async_get.return_value = record

    cached = await reader.async_archive("temperature", day, now)
    assert cached.observations == [_observation(_target(2024), 1.0)]
    assert cached.retrieved_at == record.stored_at
    metobs.async_corrected_archive.assert_not_awaited()
    cache.async_set.assert_not_awaited()

    cache.async_get.return_value = None
    metobs.async_corrected_archive.return_value = _archive(2.0)
    downloaded = await reader.async_archive("temperature", day, now)
    assert downloaded.observations == [_observation(_target(2024), 2.0)]
    assert not downloaded.from_cache
    assert downloaded.retrieved_at is not None
    cache.async_set.assert_awaited_once_with(
        "temperature_archive_71420",
        _archive(2.0),
        {"parameter": PARAM_TEMPERATURE, "station_id": 71420},
    )

    metobs.async_corrected_archive.side_effect = SmhiApiError("offline")
    with pytest.raises(SmhiApiError, match="offline"):
        await reader.async_archive("temperature", day, now)
    cache.async_set.assert_awaited_once()


@pytest.mark.parametrize("normals", [True, False])
async def test_pthbv_cache_fresh_fetch_write_and_total_failure(normals: bool) -> None:
    """PTHBV products have separate validated caches, requests and date ranges."""
    coordinator, _, client, cache = _coordinator(
        options=_options(temperature=False, climate=True, precipitation=True)
    )
    day = _target().date()
    start, end = (1991, 2020) if normals else (1961, 2024)
    product = "normal" if normals else "precipitation"
    key = f"pthbv_{product}_57.7000_11.9700_p1_{start}_{end}"
    payload = complete_pthbv(start, end)
    if not normals:
        del payload["point_values"][0]["t"]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    record = _record(encoded)
    now = datetime.now(UTC)
    cache.async_get.return_value = record
    load = coordinator._reader.async_climate

    cached = await load(day, now, normals=normals)
    cache.async_get.assert_awaited_once_with(key)
    assert cached.temperatures == (
        dict.fromkeys(range(1991, 2021), 12.1) if normals else {}
    )
    assert cached.precipitation == dict.fromkeys(range(start, end + 1), 0.0)
    assert cached.retrieved_at == record.stored_at
    client.async_daily.assert_not_awaited()
    cache.async_set.assert_not_awaited()

    cache.async_get.return_value = _record("[]")
    client.async_daily.return_value = payload
    downloaded = await load(day, now, normals=normals)
    assert downloaded.temperatures == cached.temperatures
    assert downloaded.precipitation == cached.precipitation
    assert not downloaded.from_cache
    assert downloaded.retrieved_at is not None
    kwargs = {"precipitation": True} if normals else {"precipitation_only": True}
    client.async_daily.assert_awaited_once_with(
        coordinator.options.location, start, end, **kwargs
    )
    cache.async_set.assert_awaited_once_with(key, encoded, {"source": "PTHBV"})

    cache.async_get.return_value = None
    client.async_daily.side_effect = SmhiApiError("offline")
    with pytest.raises(SmhiApiError, match="offline"):
        await load(day, now, normals=normals)
    cache.async_set.assert_awaited_once()


async def test_legacy_precipitation_cache_uses_only_fixed_normal_period() -> None:
    """The full legacy archive must not redefine the 1991-2020 normal."""
    coordinator, _, client, cache = _coordinator(
        options=_options(temperature=False, climate=True, precipitation=True)
    )
    target = _target()
    payload = complete_pthbv(1961, 2024)
    payload["point_values"][0]["p"] = [
        3.0 if "1991" <= day[:4] <= "2020" else 8.0 for day in payload["dates"]
    ]
    record = _record(json.dumps(payload))

    async def cached(key: str):
        return record if key.endswith("_through_2024") else None

    cache.async_get.side_effect = cached
    await coordinator._async_load_history(target, target.date())
    data = WeatherContextData()
    coordinator._populate_climate(data, target)

    assert data.values["precipitation_climate_normal"] == 3.0
    assert data.attributes["precipitation_climate_normal"]["sample_count"] == 30
    assert data.values["precipitation_10_year_mean"] == 5.0
    assert data.values["precipitation_historical_max"] == 8.0
    client.async_daily.assert_not_awaited()
    cache.async_set.assert_not_awaited()


async def test_temperature_metrics_cover_complete_and_leap_missing_history() -> None:
    """Temperature metrics expose complete history and honest leap-day gaps."""
    coordinator, _, _, _ = _coordinator(options=_options())
    target = _target()
    coordinator._temperature_history = _history_for_years(target, range(1, 11))
    data = WeatherContextData()

    coordinator._populate_temperature(
        data,
        [_observation(target, 11.0)],
        target,
        target + timedelta(hours=1),
    )

    assert data.values["temperature_now"] == 11.0
    assert data.values["temperature_today_mean"] == 11.0
    assert data.values["temperature_10_year_mean"] == 5.5
    assert data.values["temperature_deviation_10_year"] == 5.5
    assert data.values["temperature_historical_min"] == 1.0
    assert data.values["temperature_historical_max"] == 10.0
    assert data.values["temperature_historical_percentile"] == 100.0
    assert data.values["temperature_same_hour_1_year"] == 1.0

    leap_coordinator, _, _, _ = _coordinator(options=_options())
    leap_target = _target(2024, 2, 29)
    leap_data = WeatherContextData()

    leap_coordinator._populate_temperature(
        leap_data, [], leap_target, leap_target + timedelta(hours=1)
    )

    assert leap_data.values["temperature_now"] is None
    assert leap_data.values["temperature_10_year_mean"] is None
    assert leap_data.values["temperature_same_hour_1_year"] is None
    assert leap_data.values["temperature_historical_max"] is None
    assert leap_data.source_status["temperature"].available is False


async def test_climate_and_precipitation_metrics_cover_full_and_missing_data() -> None:
    """Climate metrics enforce normal-period and recent-sample minimums."""
    coordinator, _, _, _ = _coordinator(
        options=_options(temperature=False, climate=True, precipitation=True)
    )
    target = _target()
    coordinator._climate_values = dict.fromkeys(range(1991, 2021), 10.0)
    coordinator._precipitation_normals = {
        year: float(year - 1990) for year in range(1991, 2021)
    }
    coordinator._precipitation_values = {
        year: float(year - 1990) for year in range(1991, 2025)
    }
    data = WeatherContextData(values={"temperature_today_mean": 12.0})

    coordinator._populate_climate(data, target)

    assert data.values["temperature_climate_normal"] == 10.0
    assert data.values["temperature_climate_anomaly"] == 2.0
    assert data.values["precipitation_climate_normal"] == 15.5
    assert data.values["precipitation_10_year_mean"] == 29.5
    assert data.values["precipitation_historical_max"] == 34.0
    assert data.attributes["precipitation_climate_normal"]["sample_count"] == 30
    assert data.attributes["precipitation_10_year_mean"]["sample_count"] == 10

    missing_coordinator, _, _, _ = _coordinator(
        options=_options(temperature=False, climate=True, precipitation=True)
    )
    missing_coordinator._climate_values = dict.fromkeys(range(1992, 2021, 4), -1.0)
    missing_data = WeatherContextData(values={"temperature_today_mean": "unknown"})

    missing_coordinator._populate_climate(missing_data, _target(2024, 2, 29))

    assert missing_data.values["temperature_climate_normal"] is None
    assert missing_data.values["temperature_climate_anomaly"] is None
    assert missing_data.values["precipitation_climate_normal"] is None
    assert missing_data.values["precipitation_10_year_mean"] is None
    assert missing_data.values["precipitation_historical_max"] is None


async def test_wind_metrics_cover_complete_and_missing_observations() -> None:
    """Wind metrics keep direction and gust optional without inventing values."""
    coordinator, _, _, _ = _coordinator(options=_options(temperature=False, wind=True))
    target = _target()
    coordinator._wind_history = _history_for_years(target, range(1, 11))
    data = WeatherContextData()

    coordinator._populate_wind(
        data,
        [_observation(target, 11.0)],
        [_observation(target, 90.0)],
        [_observation(target, 18.0)],
        target,
        target + timedelta(hours=1),
    )

    assert data.values["wind_speed_now"] == 11.0
    assert data.values["wind_direction_degrees"] == 90.0
    assert data.values["wind_direction"] == "O"
    assert data.values["wind_gust"] == 18.0
    assert data.values["wind_today_mean"] == 11.0
    assert data.values["wind_10_year_mean"] == 5.5
    assert data.values["wind_historical_percentile"] == 100.0
    assert data.values["wind_same_hour_10_year"] == 10.0

    missing_data = WeatherContextData()
    coordinator._wind_history = []
    coordinator._populate_wind(
        missing_data,
        [],
        [],
        [],
        target,
        target + timedelta(hours=1),
    )

    assert missing_data.values["wind_speed_now"] is None
    assert missing_data.values["wind_direction"] is None
    assert missing_data.values["wind_gust"] is None
    assert missing_data.values["wind_10_year_mean"] is None
    assert missing_data.source_status["wind_speed"].available is False


async def test_common_attributes_drop_unknown_optional_values() -> None:
    """Coordinator attributes never publish meaningless null metadata."""
    coordinator, _, _, _ = _coordinator(options=_options())

    attributes = coordinator._common_attributes(None, None, source="PTHBV")

    assert attributes == {
        "source_product": "PTHBV",
        "data_quality": "good",
        "attribution": ATTRIBUTION,
    }
