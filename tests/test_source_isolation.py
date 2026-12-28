"""Source-specific history validation, independent progress and recovery."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from test_coordinator import _coordinator, _options
from test_history_recovery import DAY_A, DAY_B, _archive_payload, _build_at
from test_pthbv import complete_pthbv

from custom_components.smhi_weather_context import coordinator as coordinator_module
from custom_components.smhi_weather_context.api import (
    SmhiApiResponseError,
    SmhiApiUnavailableError,
)
from custom_components.smhi_weather_context.const import CONF_LOCATION_ID, DOMAIN
from custom_components.smhi_weather_context.metobs import MetObsClient
from custom_components.smhi_weather_context.models import Observation
from custom_components.smhi_weather_context.pthbv import PthbvClient
from custom_components.smhi_weather_context.storage import CacheRecord, SourceCache

pytestmark = pytest.mark.asyncio


async def test_fixed_temperature_normals_request_only_1991_to_2020(clock):
    coordinator, _, client, cache = _coordinator(
        options=_options(temperature=False, climate=True)
    )
    cache.async_get.return_value = None
    client.async_daily.return_value = complete_pthbv()
    data = await _build_at(coordinator, clock, DAY_A)
    client.async_daily.assert_awaited_once_with(
        coordinator.options.location, 1991, 2020, precipitation=False
    )
    assert data.values["temperature_climate_normal"] == 12.1
    assert "precipitation_history" not in data.source_status
    assert data.source_status["climate"].period_start == 1991
    assert data.source_status["climate"].period_end == 2020
    assert not data.source_status["climate"].from_cache


async def test_delayed_year_never_reloads_normals_or_other_archives(clock):
    coordinator, metobs, client, cache = _coordinator(
        options=_options(wind=True, climate=True, precipitation=True)
    )
    cache.async_get.return_value = None
    metobs.async_latest_day.return_value = ([Observation(DAY_A, 4)], {})
    metobs.async_corrected_archive.return_value = _archive_payload()
    attempts = []

    async def daily(_location, start, end, **kwargs):
        attempts.append((start, end, kwargs))
        if start == 1961 and len(attempts) <= 2:
            raise SmhiApiResponseError("Incomplete year")
        return complete_pthbv(start, end)

    client.async_daily.side_effect = daily
    partial = await _build_at(coordinator, clock, DAY_A)
    assert partial.values["temperature_climate_normal"] == 12.1
    assert partial.values["precipitation_climate_normal"] == 0
    assert partial.values["precipitation_historical_max"] is None
    assert partial.values["precipitation_10_year_mean"] is None
    assert not partial.source_status["precipitation_history"].available
    assert not partial.values["smhi_data_fresh"]
    recovered = await _build_at(coordinator, clock, DAY_A + timedelta(minutes=30))
    assert recovered.values["precipitation_10_year_mean"] == 0
    assert recovered.values["precipitation_historical_max"] == 0
    assert recovered.values["smhi_data_fresh"]
    assert recovered.source_status["climate"].last_attempt == DAY_A
    assert recovered.source_status["wind_history"].last_attempt == DAY_A
    assert metobs.async_corrected_archive.await_count == 2
    assert attempts.count((1991, 2020, {"precipitation": True})) == 1
    assert attempts.count((1961, 2025, {"precipitation_only": True})) == 2
    assert cache.async_set.await_count == 4


@pytest.mark.parametrize("old", [None, "bad legacy cache"])
async def test_damaged_download_does_not_poison_next_refresh(clock, old):
    coordinator, metobs, _, cache = _coordinator(options=_options())
    cache.async_get.return_value = CacheRecord(old, DAY_A, {}) if old else None
    metobs.async_latest_day.return_value = ([Observation(DAY_A, 4)], {})
    metobs.async_corrected_archive.side_effect = ["broken", _archive_payload()]
    failed = await _build_at(coordinator, clock, DAY_A)
    cache.async_set.assert_not_awaited()
    assert not failed.source_status["temperature_history"].available
    recovered = await _build_at(coordinator, clock, DAY_A + timedelta(minutes=30))
    assert recovered.values["temperature_same_hour_1_year"] == 6
    metobs.async_corrected_archive.assert_awaited()
    assert metobs.async_corrected_archive.await_count == 2
    cache.async_set.assert_awaited_once()


@pytest.mark.parametrize(
    "failure",
    [
        "invalid csv",
        "Datum;Tid (UTC);Varde;Kvalitet\n2025-09-04;09:00:00;99;G",
        SmhiApiUnavailableError("outage", http_status=503),
    ],
)
async def test_bad_replacement_preserves_old_archive_and_actual_time(clock, failure):
    coordinator, metobs, _, cache = _coordinator(options=_options())
    stored = DAY_A - timedelta(days=60)
    cache.async_get.return_value = CacheRecord(_archive_payload(), stored, {})
    metobs.async_latest_day.return_value = ([Observation(DAY_B, 4)], {})
    metobs.async_corrected_archive.side_effect = [failure, _archive_payload()]
    data = await _build_at(coordinator, clock, DAY_B)
    assert data.values["temperature_same_hour_1_year"] == 8
    status = data.source_status["temperature_history"]
    assert status.stale
    assert status.from_cache
    assert status.available
    assert status.last_success == status.last_update == stored
    assert status.last_attempt == DAY_B
    assert status.http_status == (None if isinstance(failure, str) else 503)
    assert data.attributes["temperature_10_year_mean"]["last_source_update"] == stored
    assert data.attributes["temperature_10_year_mean"]["data_quality"] == "stale"
    assert not data.values["smhi_data_fresh"]
    cache.async_set.assert_not_awaited()
    recovered = await _build_at(coordinator, clock, DAY_B + timedelta(minutes=30))
    assert recovered.values["smhi_data_fresh"]
    assert not recovered.source_status["temperature_history"].from_cache
    cache.async_set.assert_awaited_once()


@pytest.mark.usefixtures("no_smhi_network")
async def test_station_entities_do_not_wait_for_slow_climate(
    hass: HomeAssistant,
    smhi_config_entry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Prove independent publication through the real entity platform."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    entry = smhi_config_entry
    entry.add_to_hass(hass)
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        await gate.wait()
        return complete_pthbv()

    def state(key):
        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{entry.data[CONF_LOCATION_ID]}_{key}"
        )
        assert entity_id
        return hass.states.get(entity_id).state

    with (
        patch.object(coordinator_module, "datetime", wraps=datetime) as now,
        patch.object(
            MetObsClient, "async_corrected_archive", return_value=_archive_payload()
        ),
        patch.object(
            MetObsClient,
            "async_latest_day",
            return_value=([Observation(DAY_A, 10)], {}),
        ),
        patch.object(PthbvClient, "async_daily", side_effect=slow),
    ):
        now.now.return_value = DAY_A
        assert await hass.config_entries.async_setup(entry.entry_id)
        updated = asyncio.Event()
        unsubscribe = entry.runtime_data.coordinator.async_add_listener(updated.set)
        try:
            async with asyncio.timeout(5):
                await started.wait()
                await updated.wait()
            assert float(state("temperature_same_hour_1_year")) == 6
            assert float(state("wind_same_hour_1_year")) > 0
            assert state("temperature_climate_normal") == "unavailable"
            assert not entry.runtime_data.coordinator.data.values["smhi_data_fresh"]
            gate.set()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert float(state("temperature_climate_normal")) == 12.1
        finally:
            unsubscribe()
            gate.set()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert await hass.config_entries.async_unload(entry.entry_id)


async def test_metobs_outage_does_not_hide_calendar_or_cached_station_history(clock):
    coordinator, metobs, pthbv, cache = _coordinator(options=_options(climate=True))
    cache.async_get.side_effect = lambda key: (
        CacheRecord(_archive_payload(), DAY_A, {})
        if key.startswith("temperature")
        else None
    )
    metobs.async_validate_station.side_effect = SmhiApiUnavailableError(
        "HTTP 503", http_status=503
    )
    metobs.async_latest_day.side_effect = SmhiApiUnavailableError(
        "HTTP 503", http_status=503
    )
    pthbv.async_daily.return_value = complete_pthbv()
    with patch.object(coordinator_module, "async_create_station_issue") as issue:
        data = await coordinator._async_update_data()
    assert data.values["temperature_climate_normal"] == 12.1
    assert data.values["temperature_same_hour_1_year"] == 6
    assert data.values["temperature_climate_anomaly"] is None
    assert data.values["temperature_now"] is None
    assert data.source_status["temperature"].http_status == 503
    assert not data.values["smhi_data_fresh"]
    issue.assert_not_called()
    metobs.async_corrected_archive.assert_not_awaited()


async def test_http_status_is_preserved_for_unavailable_archive(clock):
    coordinator, metobs, _, _ = _coordinator(options=_options())
    metobs.async_latest_day.return_value = ([Observation(DAY_A, 4)], {})
    metobs.async_corrected_archive.side_effect = SmhiApiResponseError(
        "not found", http_status=404
    )
    data = await _build_at(coordinator, clock, DAY_A)
    assert data.source_status["temperature_history"].http_status == 404


async def test_cancelling_refresh_cleans_up_pending_history_tasks(clock):
    coordinator, metobs, pthbv, cache = _coordinator(options=_options(climate=True))
    metobs.async_latest_day.return_value = ([Observation(DAY_A, 4)], {})
    metobs.async_corrected_archive.return_value = _archive_payload()
    started = asyncio.Event()
    finished = asyncio.Event()

    async def delayed(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    pthbv.async_daily.side_effect = delayed
    refresh = asyncio.create_task(coordinator._async_build_data())
    async with asyncio.timeout(3):
        await started.wait()
        refresh.cancel()
        with pytest.raises(asyncio.CancelledError):
            await refresh
    assert finished.is_set()
    assert "climate" not in coordinator._history_dates
    assert all(
        not call.args[0].startswith("pthbv") for call in cache.async_set.await_args_list
    )


async def test_failed_wind_metadata_does_not_clear_existing_issue():
    coordinator, metobs, _, _ = _coordinator(
        options=_options(temperature=False, wind=True)
    )
    coordinator._invalid_sources.add("wind_direction")
    metobs.async_validate_station.side_effect = [
        True,
        SmhiApiUnavailableError("HTTP 503", http_status=503),
        True,
    ]
    with patch.object(coordinator_module, "async_clear_station_issue") as clear:
        await coordinator._async_validate_stations()
    clear.assert_not_called()
    assert "wind_direction" in coordinator._invalid_sources


async def test_station_validation_propagates_unexpected_errors():
    coordinator, metobs, _, _ = _coordinator(options=_options())
    metobs.async_validate_station.side_effect = RuntimeError("internal error")
    with pytest.raises(RuntimeError, match="internal error"):
        await coordinator._async_validate_stations()


async def test_real_cache_preserves_good_data_and_repairs_bad_legacy_csv(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Read back persisted responses across attempts, including an archive gap."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    coordinator, metobs, _, _ = _coordinator(options=_options())
    reader = coordinator._reader
    reader.cache = SourceCache(hass, "history-roundtrip")
    key = "temperature_archive_71420"
    await reader.cache.async_set(key, "legacy error page")
    metobs.async_corrected_archive.side_effect = [
        _archive_payload(),
        "<html>service unavailable</html>",
        _archive_payload(),
    ]
    first = await reader.async_archive("temperature", DAY_A.date(), datetime.now(UTC))
    assert first.observations
    original = await reader.cache.async_get(key)
    assert original.payload == _archive_payload()
    future = original.stored_at + timedelta(days=30)
    stale = await reader.async_archive("temperature", DAY_B.date(), future)
    assert isinstance(stale.fallback_error, SmhiApiResponseError)
    assert stale.observations != first.observations
    assert await reader.cache.async_get(key) == original
    repaired = await reader.async_archive(
        "temperature", DAY_B.date(), future + timedelta(minutes=30)
    )
    assert repaired.fallback_error is None
    assert repaired.observations == stale.observations
    assert (await reader.cache.async_get(key)).payload == _archive_payload()
    gap = await reader.async_archive(
        "temperature", DAY_A.replace(day=17).date(), datetime.now(UTC)
    )
    assert not gap.observations
    assert gap.retrieved_at is not None
    assert gap.fallback_error is None
    assert metobs.async_corrected_archive.await_count == 3


async def test_history_timestamps_survive_real_cache_reload(
    hass: HomeAssistant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """The first published retrieval time must equal the persisted one exactly."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    options = _options(climate=True, precipitation=True)
    first, metobs, pthbv, _ = _coordinator(options=options)
    first._reader.cache = SourceCache(hass, "history-timestamps")
    metobs.async_latest_day.return_value = ([Observation(datetime.now(UTC), 4)], {})
    metobs.async_corrected_archive.return_value = _archive_payload()
    pthbv.async_daily.side_effect = lambda _point, start, end, **_kwargs: (
        complete_pthbv(start, end)
    )
    initial = await first._async_build_data()

    second, metobs, pthbv, _ = _coordinator(options=options)
    second._reader.cache = SourceCache(hass, "history-timestamps")
    metobs.async_latest_day.return_value = ([Observation(datetime.now(UTC), 4)], {})
    reloaded = await second._async_build_data()
    for source in ("temperature_history", "climate", "precipitation_history"):
        before, after = initial.source_status[source], reloaded.source_status[source]
        assert not before.from_cache
        assert after.from_cache
        assert (
            before.last_success
            == after.last_success
            == before.last_update
            == after.last_update
        )
    assert (
        initial.values["smhi_last_historical_update"]
        == reloaded.values["smhi_last_historical_update"]
    )
    metobs.async_corrected_archive.assert_not_awaited()
    pthbv.async_daily.assert_not_awaited()


@pytest.mark.parametrize("old_precipitation", [True, False])
async def test_temperature_normal_survives_change_of_rain_options(
    hass, tmp_path, monkeypatch, clock, old_precipitation
):
    """Reuse only the complete temperature normal across a change in products."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    cache = SourceCache(hass, "rain-options")
    old_options = _options(
        temperature=False, climate=True, precipitation=old_precipitation
    )
    old, _, client, _ = _coordinator(options=old_options)
    old._reader.cache = cache
    payload = complete_pthbv()
    if not old_precipitation:
        del payload["point_values"][0]["p"]
    client.async_daily.return_value = payload
    with patch(
        "custom_components.smhi_weather_context.storage.datetime", wraps=datetime
    ) as stored:
        stored.now.return_value = DAY_A
        initial = await old._reader.async_climate(DAY_A.date(), DAY_A, normals=True)
    now = initial.retrieved_at + timedelta(hours=1)
    clock.now.return_value = now
    new_options = replace(old_options, enable_precipitation=not old_precipitation)
    current, _, client, _ = _coordinator(options=new_options)
    current._reader.cache = cache
    started, gate = asyncio.Event(), asyncio.Event()

    async def offline(_point, start, end, **kwargs):
        if start == 1991:
            started.set()
            await gate.wait()
        raise SmhiApiUnavailableError("HTTP 503", http_status=503)

    client.async_daily.side_effect = offline
    if old_precipitation:
        gate.set()
        data = await current._async_build_data()
        client.async_daily.assert_not_awaited()
        assert "precipitation_climate_normal" not in data.values
        assert data.values["smhi_data_fresh"]
    else:
        snapshot = asyncio.Event()
        current.data = await old._async_build_data()
        partial = []

        def capture(data):
            partial.append(data)
            snapshot.set()

        with patch.object(current, "async_set_updated_data", side_effect=capture):
            pending = asyncio.create_task(current._async_build_data())
            try:
                async with asyncio.timeout(4):
                    await started.wait()
                    await snapshot.wait()
            finally:
                gate.set()
                data = await pending
        assert partial[0].values["temperature_climate_normal"] == 12.1
        assert (
            partial[0].attributes["temperature_climate_normal"]["last_source_update"]
            == initial.retrieved_at
        )
        assert not partial[0].values["smhi_data_fresh"]
        assert data.source_status["climate"].http_status == 503
        assert data.source_status["climate"].stale
        assert data.values["precipitation_climate_normal"] is None
        assert data.values["precipitation_historical_max"] is None
        assert not data.values["smhi_data_fresh"]
        assert client.async_daily.await_count == 2
        client.async_daily.side_effect = lambda _point, start, end, **_kwargs: (
            complete_pthbv(start, end)
        )
        clock.now.return_value = now + timedelta(minutes=30)
        recovered = await current._async_build_data()
        assert recovered.values["smhi_data_fresh"]
        assert recovered.values["precipitation_climate_normal"] == 0
        assert not recovered.source_status["climate"].stale

    assert data.values["temperature_climate_normal"] == 12.1
    assert data.source_status["climate"].last_success == initial.retrieved_at
    assert data.source_status["climate"].from_cache
    other_place = replace(
        new_options, location=replace(new_options.location, latitude=58.0)
    )
    other, _, other_client, _ = _coordinator(options=other_place)
    other._reader.cache = cache
    other_client.async_daily.side_effect = SmhiApiUnavailableError(
        "HTTP 503", http_status=503
    )
    assert (await other._async_build_data()).values[
        "temperature_climate_normal"
    ] is None
