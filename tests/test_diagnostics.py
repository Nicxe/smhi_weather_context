"""Negative privacy tests for config-entry diagnostics."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from types import SimpleNamespace

import pytest

from custom_components.smhi_weather_context.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.smhi_weather_context.models import SourceStatus

pytestmark = pytest.mark.asyncio

MAX_DIAGNOSTICS_BYTES = 256 * 1024
REDACTED = "**REDACTED**"


def _entry(
    *,
    source_status: dict[str, SimpleNamespace | SourceStatus] | None = None,
    values: dict[str, object] | None = None,
    source_exception: Exception | None = None,
    comparison_years: tuple[int, ...] = (1, 2, 3, 10),
) -> SimpleNamespace:
    location = SimpleNamespace(
        name="PRIVATE LOCATION SENTINEL",
        latitude=57.708870001,
        longitude=11.974560001,
    )
    options = SimpleNamespace(
        location=location,
        comparison_years=comparison_years,
        temperature_station_id=71420,
        wind_station_id=72420,
        enable_temperature=True,
        enable_wind=True,
        enable_climate=True,
        enable_precipitation=False,
        api_token="PRIVATE TOKEN SENTINEL",
        raw_url="https://example.invalid/?lat=57.708870001&lon=11.974560001",
    )
    coordinator = SimpleNamespace(
        last_update_success=False,
        last_exception=source_exception,
        internal_secret="PRIVATE RUNTIME SENTINEL",
        data=SimpleNamespace(
            source_status=source_status or {},
            values=values or {},
            raw_payload={"secret": "PRIVATE PAYLOAD SENTINEL"},
        ),
    )
    return SimpleNamespace(
        title="PRIVATE ENTRY TITLE SENTINEL",
        data={
            "name": "PRIVATE CONFIG NAME SENTINEL",
            "latitude": 57.708870001,
            "longitude": 11.974560001,
            "token": "PRIVATE ENTRY TOKEN SENTINEL",
        },
        options={"contact": "private@example.invalid"},
        runtime_data=SimpleNamespace(options=options, coordinator=coordinator),
    )


def _serialized(payload: object) -> str:
    return json.dumps(payload, default=str, sort_keys=True)


async def test_diagnostics_schema_is_a_positive_allowlist() -> None:
    """Only explicitly approved diagnostic fields may be returned."""
    status = SimpleNamespace(
        available=True,
        stale=False,
        last_update=datetime(2026, 9, 3, 12, 0, tzinfo=UTC),
        error=None,
        raw_response="PRIVATE STATUS PAYLOAD SENTINEL",
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(),
        _entry(source_status={"temperature": status}, values={"temperature": 18.5}),
    )

    assert set(payload) == {"entry", "coordinator"}
    assert set(payload["entry"]) == {
        "title",
        "location",
        "comparison_years",
        "temperature_station_id",
        "wind_station_id",
        "features",
    }
    assert set(payload["entry"]["features"]) == {
        "temperature",
        "wind",
        "climate",
        "precipitation",
    }
    assert set(payload["coordinator"]) == {
        "last_update_success",
        "last_exception",
        "source_status",
        "calculated_keys",
    }
    assert set(payload["coordinator"]["source_status"]["temperature"]) == {
        "available",
        "stale",
        "last_update",
        "last_attempt",
        "last_success",
        "http_status",
        "error_type",
        "from_cache",
        "period_start",
        "period_end",
    }
    serialized = _serialized(payload)
    assert "PRIVATE TOKEN SENTINEL" not in serialized
    assert "PRIVATE RUNTIME SENTINEL" not in serialized
    assert "PRIVATE PAYLOAD SENTINEL" not in serialized
    assert "PRIVATE STATUS PAYLOAD SENTINEL" not in serialized


async def test_diagnostics_redacts_location_config_and_exception_details() -> None:
    """Coordinates, user labels, URLs and exception messages must not leak."""
    exception = RuntimeError(
        "request failed for https://example.invalid/?lat=57.708870001&lon=11.974560001"
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(), _entry(source_exception=exception)
    )
    serialized = _serialized(payload)

    assert payload["entry"]["title"] == REDACTED
    assert payload["entry"]["location"] == REDACTED
    assert payload["coordinator"]["last_exception"] == "RuntimeError"
    for secret in (
        "57.708870001",
        "11.974560001",
        "PRIVATE LOCATION SENTINEL",
        "PRIVATE ENTRY TITLE SENTINEL",
        "PRIVATE CONFIG NAME SENTINEL",
        "PRIVATE ENTRY TOKEN SENTINEL",
        "private@example.invalid",
        "https://example.invalid/",
    ):
        assert secret not in serialized


async def test_diagnostics_never_exposes_raw_source_error_text() -> None:
    """A provider-controlled error string must be reduced to a safe error type."""
    secret_error = (
        "ClientResponseError for https://example.invalid/archive?"
        "lat=57.708870001&lon=11.974560001 body=PRIVATE ERROR BODY SENTINEL"
    )
    status = SimpleNamespace(
        available=False,
        stale=True,
        last_update=None,
        error=secret_error,
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(), _entry(source_status={"temperature": status})
    )
    serialized = _serialized(payload)

    assert secret_error not in serialized
    assert "57.708870001" not in serialized
    assert "PRIVATE ERROR BODY SENTINEL" not in serialized


async def test_diagnostics_rejects_unapproved_dynamic_source_names() -> None:
    """Unexpected runtime source names must not expand the diagnostic schema."""
    safe_status = SimpleNamespace(
        available=False,
        stale=False,
        last_update=None,
        error=None,
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(),
        _entry(
            source_status={
                "temperature": safe_status,
                "PRIVATE SOURCE NAME SENTINEL": safe_status,
            }
        ),
    )

    assert set(payload["coordinator"]["source_status"]) == {"temperature"}
    assert "PRIVATE SOURCE NAME SENTINEL" not in _serialized(payload)


async def test_diagnostics_output_is_bounded() -> None:
    """Unexpectedly large runtime data must not create an oversized support bundle."""
    oversized_values = {
        f"unexpected_calculated_key_{index:05d}": index for index in range(30_000)
    }
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(), _entry(values=oversized_values)
    )

    assert len(_serialized(payload).encode("utf-8")) <= MAX_DIAGNOSTICS_BYTES


async def test_diagnostics_exposes_safe_refresh_status_and_separate_history() -> None:
    """Support bundles distinguish current observations from historical refreshes."""
    attempted_at = datetime(2026, 9, 4, 12, tzinfo=UTC)
    succeeded_at = datetime(2026, 9, 3, 12, tzinfo=UTC)
    status = SimpleNamespace(
        available=False,
        stale=False,
        last_update=succeeded_at,
        last_attempt=attempted_at,
        last_success=succeeded_at,
        http_status=503,
        error="SmhiApiUnavailableError",
    )
    entry = _entry(source_status={"temperature": status})
    # A completely failed update does not replace coordinator.data. Diagnostics
    # must nevertheless show its latest attempt rather than the old data snapshot.
    entry.runtime_data.coordinator.source_status = {
        "temperature_history": status,
        "wind_history": status,
        "climate": status,
    }
    payload = await async_get_config_entry_diagnostics(SimpleNamespace(), entry)
    statuses = payload["coordinator"]["source_status"]
    assert set(statuses) == {"temperature_history", "wind_history", "climate"}
    assert statuses["climate"]["http_status"] == 503
    assert statuses["climate"]["last_attempt"] == attempted_at
    assert statuses["climate"]["last_success"] == succeeded_at


async def test_cached_normals_and_failed_precipitation_have_separate_status() -> None:
    """Keep the original download time and period visible across a failed refresh."""
    downloaded = datetime(2026, 12, 24, 12, tzinfo=UTC)
    attempted = datetime(2027, 1, 1, 1, tzinfo=UTC)
    entry = _entry(
        source_status={
            "climate": SourceStatus(
                available=True,
                from_cache=True,
                period_start=1991,
                period_end=2020,
                last_update=downloaded,
                last_success=downloaded,
                last_attempt=attempted,
            ),
            "precipitation_history": SourceStatus(
                available=False,
                last_attempt=attempted,
                error="SmhiApiUnavailableError",
                http_status=503,
            ),
        }
    )
    payload = await async_get_config_entry_diagnostics(SimpleNamespace(), entry)
    statuses = payload["coordinator"]["source_status"]
    climate = statuses["climate"]
    assert climate["from_cache"] is True
    assert (climate["period_start"], climate["period_end"]) == (1991, 2020)
    assert climate["last_success"] == climate["last_update"] == downloaded
    assert climate["last_attempt"] == attempted
    precipitation = statuses["precipitation_history"]
    assert precipitation["from_cache"] is False
    assert precipitation["period_start"] is precipitation["period_end"] is None
    assert precipitation["last_success"] is None
    assert precipitation["http_status"] == 503


@pytest.mark.parametrize("invalid", [True, 999, 10000, 2020.0, "PRIVATE PERIOD"])
async def test_diagnostics_rejects_unsafe_cache_metadata(invalid: object) -> None:
    """Do not include arbitrary cache metadata in support bundles."""
    status = SimpleNamespace(
        available=False,
        stale=False,
        last_update=None,
        error=None,
        from_cache="PRIVATE CACHE",
        period_start=invalid,
        period_end=invalid,
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(), _entry(source_status={"precipitation_history": status})
    )
    exposed = payload["coordinator"]["source_status"]["precipitation_history"]
    assert exposed["from_cache"] is False
    assert exposed["period_start"] is exposed["period_end"] is None
    assert "PRIVATE" not in _serialized(payload)


@pytest.mark.parametrize("http_status", [None, 99, 600, True, 503.0, "PRIVATE STATUS"])
async def test_diagnostics_rejects_unsafe_refresh_metadata(http_status: object) -> None:
    """New fields cannot disclose error bodies, URLs, tokens or location strings."""
    status = SimpleNamespace(
        available=False,
        stale=False,
        error=None,
        last_update="PRIVATE TIMESTAMP",
        last_attempt="PRIVATE ATTEMPT",
        last_success="PRIVATE SUCCESS",
        http_status=http_status,
    )
    payload = await async_get_config_entry_diagnostics(
        SimpleNamespace(), _entry(source_status={"climate": status})
    )
    exposed = payload["coordinator"]["source_status"]["climate"]
    assert exposed["http_status"] is None
    assert exposed["last_update"] is None
    assert exposed["last_attempt"] is None
    assert exposed["last_success"] is None
    assert "PRIVATE" not in _serialized(payload)
