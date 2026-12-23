"""Rekenkern van Slim Starten: effectieve prijs per kwartier en de beste start.

Dit bestand importeert niets uit Home Assistant, zodat de rekenregels los te
testen zijn. Alle prijzen zijn in euro per kWh, alle energie in kWh per
kwartier.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

QUARTER = timedelta(minutes=15)

SOURCE_SURPLUS = "overschot"
SOURCE_SOLAR_BATTERY = "zon_accu"
SOURCE_BATTERY = "accu"
SOURCE_GRID = "net"

# Uit het ontwerp: wachten is pas de moeite als het meer dan dit scheelt.
MIN_SAVING_EUR = 0.05
MIN_SAVING_FRACTION = 0.10


@dataclass(frozen=True)
class Quarter:
    """Wat er over één kwartier bekend is."""

    start: datetime
    price: float | None
    """Netprijs p, all-in (euro/kWh)."""
    export_price: float | None = None
    """Wat terugleveren oplevert v (euro/kWh). None: gelijk aan ``price``."""
    solar_kwh: float = 0.0
    house_kwh: float = 0.0
    battery_discharge_kwh: float = 0.0
    battery_soc: float | None = None


@dataclass(frozen=True)
class CostParams:
    """Instellingen van het kostenmodel."""

    rte: float = 0.82
    battery_full_soc: float = 98.0
    battery_reserve_soc: float = 20.0
    battery_value: float | None = None
    """w: waarde van een kWh in de accu. None: afgeleid uit het plan."""


@dataclass(frozen=True)
class QuarterCost:
    """Kosten van energie in één kwartier, per bron."""

    start: datetime
    price: float | None
    cost_per_kwh: float | None
    source: str | None


@dataclass
class Option:
    """Een mogelijke starttijd met de verwachte kosten."""

    start: datetime
    end: datetime
    cost: float
    sources: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "start": self.start.isoformat(),
            "eind": self.end.isoformat(),
            "kosten": round(self.cost, 3),
            "bronnen_kwh": {k: round(v, 3) for k, v in self.sources.items() if v},
        }


@dataclass
class Plan:
    """Uitkomst van de planner voor één run."""

    best: Option | None
    now: Option | None
    options: list[Option]
    deadline: datetime
    reason: str

    @property
    def saving(self) -> float | None:
        if self.best is None or self.now is None:
            return None
        return self.now.cost - self.best.cost


def floor_quarter(moment: datetime) -> datetime:
    """Rond af naar het begin van het kwartier."""
    return moment.replace(
        minute=moment.minute - moment.minute % 15, second=0, microsecond=0
    )


def battery_value(quarters: list[Quarter], params: CostParams) -> float | None:
    """Waarde w van een kWh in de accu.

    Gelijk aan de gemiddelde netprijs van de kwartieren waarin het plan de accu
    laat ontladen: die kWh vervangt dan netstroom. Zonder geplande ontlading
    wordt het 80e percentiel van de bekende prijzen genomen.
    """
    if params.battery_value is not None:
        return params.battery_value
    discharge = [
        q.price for q in quarters if q.battery_discharge_kwh > 0 and q.price is not None
    ]
    if discharge:
        return statistics.fmean(discharge)
    prices = sorted(q.price for q in quarters if q.price is not None)
    if not prices:
        return None
    return prices[min(len(prices) - 1, int(len(prices) * 0.8))]


def energy_cost(
    quarter: Quarter, energy: float, value: float | None, params: CostParams
) -> tuple[float | None, dict[str, float]]:
    """Kosten van ``energy`` kWh extra verbruik in één kwartier.

    Volgorde: eerst het zonne-overschot, dan de accu of het net, wat het
    goedkoopst is (de uitsluiting in OmniBattery gaat per kwartier op prijs).
    """
    if energy <= 0:
        return 0.0, {}
    if quarter.price is None:
        return None, {}
    export = quarter.export_price if quarter.export_price is not None else quarter.price
    surplus = max(quarter.solar_kwh - quarter.house_kwh, 0.0)
    from_surplus = min(energy, surplus)
    rest = energy - from_surplus
    sources: dict[str, float] = {}
    cost = 0.0

    if from_surplus > 0:
        battery_full = (
            quarter.battery_soc is not None
            and quarter.battery_soc >= params.battery_full_soc
        )
        if battery_full or value is None:
            cost += from_surplus * export
            sources[SOURCE_SURPLUS] = from_surplus
        else:
            # Deze zon was anders de accu in gegaan; het verlies is wat die kWh
            # later had opgeleverd, min het rendementsverlies. Nooit lager dan
            # wat terugleveren had opgebracht.
            lost = max(params.rte * value, export)
            cost += from_surplus * lost
            sources[SOURCE_SOLAR_BATTERY] = from_surplus

    if rest > 0:
        battery_available = (
            value is not None
            and quarter.battery_soc is not None
            and quarter.battery_soc > params.battery_reserve_soc
            and value < quarter.price
        )
        if battery_available:
            cost += rest * value
            sources[SOURCE_BATTERY] = rest
        else:
            cost += rest * quarter.price
            sources[SOURCE_GRID] = rest
    return cost, sources


def quarter_costs(quarters: list[Quarter], params: CostParams) -> list[QuarterCost]:
    """Effectieve prijs per kwartier voor de eerste kWh van een apparaat."""
    value = battery_value(quarters, params)
    out = []
    for q in quarters:
        cost, sources = energy_cost(q, 1.0, value, params)
        source = max(sources, key=sources.get) if sources else None
        out.append(QuarterCost(q.start, q.price, cost, source))
    return out


def in_quiet_hours(moment: datetime, quiet: tuple[time, time] | None) -> bool:
    """Valt dit moment in de stille uren (die over middernacht mogen lopen)?"""
    if quiet is None:
        return False
    begin, end = quiet
    now = moment.timetz().replace(tzinfo=None)
    if begin <= end:
        return begin <= now < end
    return now >= begin or now < end


def deadline_for(
    now: datetime,
    max_delay: timedelta,
    finish_before: time | None,
    duration: timedelta = timedelta(0),
) -> datetime:
    """Laatste moment waarop de run klaar moet zijn.

    Zonder ``finish_before`` is dat ``now + max_delay``. Met een tijdstip is het
    het laatste moment met die kloktijd binnen die periode, als dat er is. Past
    de run daar niet meer voor, dan geldt dezelfde kloktijd een dag later.
    """
    limit = now + max_delay
    if finish_before is None:
        return limit
    candidate = limit.replace(
        hour=finish_before.hour, minute=finish_before.minute, second=0, microsecond=0
    )
    if candidate > limit:
        candidate -= timedelta(days=1)
    if candidate < now + duration:
        # Bij een korter maximaal uitstel zou een dag later te ver weg zijn.
        if max_delay < timedelta(days=1):
            return limit
        candidate += timedelta(days=1)
    return candidate


def evaluate_start(
    start: datetime,
    profile: list[float],
    by_start: dict[datetime, Quarter],
    value: float | None,
    params: CostParams,
) -> Option | None:
    """Kosten van een run die op ``start`` begint; None als een prijs ontbreekt."""
    base = floor_quarter(start)
    total = 0.0
    sources: dict[str, float] = {}
    for index, energy in enumerate(profile):
        quarter = by_start.get(base + index * QUARTER)
        if quarter is None:
            return None
        cost, used = energy_cost(quarter, energy, value, params)
        if cost is None:
            return None
        total += cost
        for key, amount in used.items():
            sources[key] = sources.get(key, 0.0) + amount
    end = start + len(profile) * QUARTER
    return Option(start=start, end=end, cost=total, sources=sources)


def plan_run(
    now: datetime,
    profile: list[float],
    quarters: list[Quarter],
    params: CostParams,
    deadline: datetime,
    quiet: tuple[time, time] | None = None,
    keep: int = 3,
) -> Plan:
    """Zoek het goedkoopste startkwartier tussen nu en de deadline."""
    if not profile:
        return Plan(None, None, [], deadline, "geen profiel")
    by_start = {q.start: q for q in quarters}
    value = battery_value(quarters, params)
    duration = len(profile) * QUARTER

    def allowed(start: datetime) -> bool:
        if start + duration > deadline:
            return False
        moment = start
        while moment < start + duration:
            if in_quiet_hours(moment, quiet):
                return False
            moment += QUARTER
        return True

    now_option = evaluate_start(now, profile, by_start, value, params)
    options: list[Option] = []
    if now_option is not None and allowed(now):
        options.append(now_option)
    start = floor_quarter(now) + QUARTER
    while start + duration <= deadline:
        if allowed(start):
            option = evaluate_start(start, profile, by_start, value, params)
            if option is not None:
                options.append(option)
        start += QUARTER

    if not options:
        reason = (
            "geen prijzen" if now_option is None else "geen tijdvak binnen de grenzen"
        )
        return Plan(None, now_option, [], deadline, reason)

    ranked = sorted(options, key=lambda option: (option.cost, option.start))
    best = ranked[0]
    reason = "goedkoopste tijdvak"
    threshold = max(MIN_SAVING_EUR, MIN_SAVING_FRACTION * abs(best.cost))
    if (
        now_option is not None
        and best.start != now
        # Nooit "nu" kiezen als dat in de stille uren of voorbij de deadline valt.
        and allowed(now)
        and now_option.cost - best.cost <= threshold
    ):
        best = now_option
        reason = "wachten scheelt te weinig (hooguit 5 cent of 10 %)"
    picked = [best] + [o for o in ranked if o is not best][: max(keep - 1, 0)]
    return Plan(best, now_option, picked, deadline, reason)
