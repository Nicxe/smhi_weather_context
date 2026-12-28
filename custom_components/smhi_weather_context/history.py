"""Fetch and validate one SMHI archive at a time, before replacing its cache."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
import json
from typing import Any

from homeassistant.core import HomeAssistant

from .api import SmhiApiError, SmhiApiResponseError
from .const import PARAM_TEMPERATURE, PARAM_WIND_SPEED
from .metobs import MetObsClient, parse_archive_for_dates
from .models import EntryOptions, Observation
from .pthbv import PthbvClient, validate_daily_data, values_for_calendar_date
from .storage import SourceCache

CACHE_AGE = timedelta(days=28)
NORMAL_PERIOD = (1991, 2020)


@dataclass(slots=True)
class DailyHistory:
    """One local day's samples and the origin of the underlying series."""

    observations: list[Observation] = field(default_factory=list)
    temperatures: dict[int, float] = field(default_factory=dict)
    precipitation: dict[int, float] = field(default_factory=dict)
    retrieved_at: datetime | None = None
    from_cache: bool = False
    fallback_error: SmhiApiError | None = None


def _extract_climate(
    data: dict[str, Any], day: date, *, normals: bool, precipitation: bool
) -> DailyHistory:
    """Extract both requested variables before publishing either."""
    return DailyHistory(
        temperatures=values_for_calendar_date(data, day.month, day.day, "t")
        if normals
        else {},
        precipitation=values_for_calendar_date(data, day.month, day.day, "p")
        if precipitation
        else {},
    )


def _read_climate(
    payload: str, day: date, period: tuple[int, int], normals: bool, precipitation: bool
) -> DailyHistory:
    """Use the same complete-period contract for cached and downloaded series."""
    data = validate_daily_data(
        json.loads(payload),
        *period,
        precipitation=precipitation,
        precipitation_only=not normals,
    )
    return _extract_climate(data, day, normals=normals, precipitation=precipitation)


def _prepare_climate(
    data: dict[str, Any], day: date, normals: bool, precipitation: bool
) -> tuple[DailyHistory, str]:
    """The client has already validated the full period on receipt."""
    samples = _extract_climate(data, day, normals=normals, precipitation=precipitation)
    return samples, json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class HistoryReader:
    """Load station observations, fixed normals and annual precipitation separately."""

    def __init__(
        self,
        hass: HomeAssistant,
        options: EntryOptions,
        metobs: MetObsClient,
        pthbv: PthbvClient,
        cache: SourceCache,
    ) -> None:
        self.hass = hass
        self.options = options
        self.metobs = metobs
        self.pthbv = pthbv
        self.cache = cache

    async def async_archive(self, name: str, day: date, now: datetime) -> DailyHistory:
        """Reject corrupt cache hits and never replace a good file with a bad one."""
        parameter, station = (
            (PARAM_TEMPERATURE, self.options.temperature_station_id)
            if name == "temperature"
            else (PARAM_WIND_SPEED, self.options.wind_station_id)
        )
        key = f"{name}_archive_{station}"
        offsets = set(self.options.comparison_years) | set(range(1, 11))
        parse = partial(
            parse_archive_for_dates,
            month=day.month,
            day=day.day,
            years={day.year - offset for offset in offsets},
        )
        record = await self.cache.async_get(key)
        fallback = None
        if record:
            try:
                observations = await self.hass.async_add_executor_job(
                    parse, record.payload
                )
            except SmhiApiResponseError:
                # Earlier versions could cache a response before parsing it.
                pass
            else:
                fallback = DailyHistory(
                    observations=observations,
                    retrieved_at=record.stored_at,
                    from_cache=True,
                )
                if now - record.stored_at <= CACHE_AGE:
                    return fallback
        try:
            payload = await self.metobs.async_corrected_archive(parameter, station)
            observations = await self.hass.async_add_executor_job(parse, payload)
            # Corrected archives are cumulative. A radically shorter response
            # can still be valid CSV if the transfer ended on a row boundary.
            if fallback and record and len(payload) * 2 < len(record.payload):
                raise SmhiApiResponseError("MetObs archive appears truncated")
        except SmhiApiError as err:
            if fallback is None:
                raise
            fallback.fallback_error = err
            return fallback
        retrieved_at = await self.cache.async_set(
            key, payload, {"parameter": parameter, "station_id": station}
        )
        return DailyHistory(observations=observations, retrieved_at=retrieved_at)

    async def async_climate(
        self,
        day: date,
        now: datetime,
        *,
        normals: bool,
        on_pending: Callable[[DailyHistory], None] | None = None,
    ) -> DailyHistory:
        """Reuse matching legacy series without depending on the latest year."""
        precipitation = self.options.enable_precipitation
        location = self.options.location
        point = f"{location.latitude:.4f}_{location.longitude:.4f}"
        identity = f"{point}_p{int(precipitation)}"
        period = NORMAL_PERIOD if normals else (1961, day.year - 1)
        product = "normal" if normals else "precipitation"
        key = f"pthbv_{product}_{identity}_{period[0]}_{period[1]}"
        candidates = [(key, period, precipitation)]
        # Old releases stored temperature and optionally precipitation together.
        # Last year's series still covers the fixed reference period in January.
        legacy_ends = (day.year - 1, day.year - 2) if normals else (day.year - 1,)
        candidates.extend(
            (f"pthbv_daily_{identity}_through_{end}", (1961, end), precipitation)
            for end in legacy_ends
            if end >= NORMAL_PERIOD[1]
        )
        if normals:
            # Toggling rain keeps the same location and reference period.
            # Only temperature can be reused across the two cache formats.
            alternate = f"pthbv_normal_{point}_p{int(not precipitation)}_{period[0]}_{period[1]}"
            candidates.append((alternate, period, False))
        fallback = None
        for candidate, years, include_rain in candidates:
            record = await self.cache.async_get(candidate)
            if not record:
                continue
            try:
                samples = await self.hass.async_add_executor_job(
                    _read_climate, record.payload, day, years, normals, include_rain
                )
            except SmhiApiError, ValueError, TypeError:
                continue
            samples.retrieved_at = record.stored_at
            samples.from_cache = True
            if include_rain == precipitation and now - record.stored_at <= CACHE_AGE:
                return samples
            fallback = samples
            break
        if fallback and on_pending is not None:
            on_pending(fallback)
        try:
            if normals:
                data = await self.pthbv.async_daily(
                    location, *period, precipitation=precipitation
                )
            else:
                data = await self.pthbv.async_daily(
                    location, *period, precipitation_only=True
                )
        except SmhiApiError as err:
            if fallback is None:
                raise
            fallback.fallback_error = err
            return fallback
        samples, payload = await self.hass.async_add_executor_job(
            _prepare_climate, data, day, normals, precipitation
        )
        samples.retrieved_at = await self.cache.async_set(
            key, payload, {"source": "PTHBV"}
        )
        return samples
