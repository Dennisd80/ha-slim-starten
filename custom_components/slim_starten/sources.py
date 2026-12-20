"""Bronnen omzetten naar kwartieren: Tibber-prijzen en het OmniBattery-plan.

Alleen pure functies op attribuutwaarden, zodat ze zonder Home Assistant te
testen zijn.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

from .planner import QUARTER, Quarter

ParseDatetime = Callable[[str], datetime | None]


def _parse(parse: ParseDatetime, value: object) -> datetime | None:
    if not value:
        return None
    try:
        return parse(str(value))
    except ValueError:
        return None


def _to_euro(values: list, unit: str | None) -> list[float | None]:
    """Zet prijzen om naar euro per kWh (Tibber publiceert vaak in cent)."""
    numbers = [v for v in values if isinstance(v, (int, float))]
    in_cents = (unit or "").lower().startswith("ct") or (numbers and max(numbers) > 5)
    factor = 0.01 if in_cents else 1.0
    return [v * factor if isinstance(v, (int, float)) else None for v in values]


def parse_price_quarters(
    attribute: object, unit: str | None, parse: ParseDatetime
) -> dict[datetime, tuple[float | None, float | None]]:
    """Lees ``outlook_quarters``: begin, minuten, prijzen en de kale prijs.

    Geeft per kwartier (all-in prijs, kale energieprijs) in euro per kWh.
    """
    if not isinstance(attribute, dict):
        return {}
    start = _parse(parse, attribute.get("start"))
    if start is None or int(attribute.get("minutes", 0) or 0) != 15:
        return {}
    prices = _to_euro(list(attribute.get("prices") or []), unit)
    energy = _to_euro(list(attribute.get("energy") or []), unit)
    out = {}
    for index, price in enumerate(prices):
        bare = energy[index] if index < len(energy) else None
        out[start + index * QUARTER] = (price, bare)
    return out


def parse_timeline(attributes: dict, parse: ParseDatetime) -> dict[datetime, dict]:
    """Lees de dagelijkse bedrijfstijdlijn van OmniBattery.

    Per kwartier: prijs, zonverwachting, verwacht huisverbruik, geplande
    ontlading en geplande laadstand. Morgen tot 12:00 staat in
    ``extended_horizon``, met alleen tijden en (soms) prijzen.
    """
    out: dict[datetime, dict] = {}
    if not attributes or not attributes.get("timeline_available"):
        return out
    if int(attributes.get("interval_minutes", 0) or 0) != 15:
        return out
    local_date = attributes.get("local_date")
    generated = _parse(parse, attributes.get("generated_at"))
    if not local_date or generated is None:
        return out
    try:
        day = date.fromisoformat(local_date)
    except ValueError:
        return out
    midnight = generated.replace(
        year=day.year,
        month=day.month,
        day=day.day,
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    series = attributes.get("series") or {}
    operations = attributes.get("operations") or {}
    count = int(attributes.get("interval_count", 96) or 96)

    def pick(source: dict, key: str, index: int) -> float | None:
        values = source.get(key) or []
        if index < len(values) and isinstance(values[index], (int, float)):
            return float(values[index])
        return None

    for index in range(count):
        start = midnight + index * QUARTER
        out[start] = {
            "price": pick(series, "price_per_kwh", index),
            "solar_kwh": pick(series, "solar_forecast_kwh", index) or 0.0,
            "house_kwh": pick(series, "consumption_forecast_kwh", index) or 0.0,
            "battery_discharge_kwh": pick(
                operations, "planned_discharge_from_battery_kwh", index
            )
            or 0.0,
            "battery_soc": pick(operations, "planned_soc_pct", index),
        }

    extended = attributes.get("extended_horizon") or {}
    ext_start = _parse(parse, extended.get("start"))
    if ext_start is not None:
        prices = extended.get("price_per_kwh") or []
        for index in range(int(extended.get("interval_count", 0) or 0)):
            price = prices[index] if index < len(prices) else None
            out.setdefault(ext_start + index * QUARTER, {})["price"] = (
                float(price) if isinstance(price, (int, float)) else None
            )
    return out


def merge_quarters(
    prices: dict[datetime, tuple[float | None, float | None]],
    timeline: dict[datetime, dict],
    *,
    from_time: datetime,
    count: int,
    net_metering_until: date,
    house_fallback: dict[int, float] | None = None,
    solar_fallback: dict[datetime, float] | None = None,
) -> list[Quarter]:
    """Voeg prijzen en het accuplan samen tot een lijst kwartieren.

    Tibber-prijzen gaan voor; ontbreken die, dan geldt de prijs uit het plan.
    Tot het einde van de saldering is terugleveren evenveel waard als afnemen;
    daarna geldt de kale energieprijs.
    """
    out = []
    first = from_time.replace(
        minute=from_time.minute - from_time.minute % 15, second=0, microsecond=0
    )
    for index in range(count):
        start = first + index * QUARTER
        price, bare = prices.get(start, (None, None))
        plan = timeline.get(start, {})
        if price is None:
            price = plan.get("price")
        if start.date() < net_metering_until:
            export = price
        else:
            export = bare
        house = plan.get("house_kwh")
        if not house and house_fallback is not None:
            house = house_fallback.get(start.hour * 4 + start.minute // 15, 0.0)
        out.append(
            Quarter(
                start=start,
                price=price,
                export_price=export,
                solar_kwh=solar_for(plan, start, solar_fallback),
                house_kwh=house or 0.0,
                battery_discharge_kwh=plan.get("battery_discharge_kwh", 0.0) or 0.0,
                battery_soc=plan.get("battery_soc"),
            )
        )
    return out


def solar_for(
    plan: dict, start: datetime, fallback: dict[datetime, float] | None
) -> float:
    """Zon uit het accuplan; ontbreekt die (morgen), dan uit Forecast.Solar."""
    value = plan.get("solar_kwh")
    if value is None and fallback is not None:
        return fallback.get(start, 0.0)
    return value or 0.0


def solar_quarters_from_wh_hours(
    wh_hours: dict[str, float], parse: ParseDatetime
) -> dict[datetime, float]:
    """Zet Forecast.Solar-uurwaarden (Wh per uur) om naar kWh per kwartier."""
    out: dict[datetime, float] = {}
    for key, wh in wh_hours.items():
        start = _parse(parse, key)
        if start is None or not isinstance(wh, (int, float)):
            continue
        for index in range(4):
            moment = start + index * QUARTER
            out[moment] = out.get(moment, 0.0) + wh / 4000
    return out


def house_profile(attributes: dict) -> dict[int, float]:
    """Verwacht huisverbruik per kwartier van de dag (OmniBattery-profiel)."""
    values = (attributes or {}).get("interval_profile_kwh") or []
    return {i: float(v) for i, v in enumerate(values) if isinstance(v, (int, float))}


def horizon_end(now: datetime, count: int) -> datetime:
    return now + timedelta(minutes=15 * count)
