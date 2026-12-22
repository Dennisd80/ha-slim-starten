"""Profielen per programma, afgeleid uit vastgelegde runs.

Een run is een lijst kWh per kwartier vanaf de start. Het profiel van een
programma is per kwartier de mediaan over de laatste runs, over de mediane
looptijd. Ook dit bestand gebruikt geen Home Assistant.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

MAX_RUNS_PER_PROGRAM = 10
MIN_RUNS_FOR_PROFILE = 2
# Meer dan 3 kWh in een kwartier (12 kW) kan een huishoudapparaat niet:
# zo'n run komt uit een sprong in een teller en telt niet mee.
MAX_QUARTER_KWH = 3.0
SOURCE_MEASURED = "gemeten"
SOURCE_PHASE = "fase"
SOURCE_DEFAULT = "standaard"


@dataclass(frozen=True)
class Profile:
    program: str | None
    quarters: list[float]
    runs: int
    source: str

    def add_energy(self, ts: float, kwh: float) -> None:
        """Voeg energie uit een teller toe aan het kwartier van ``ts``."""
        if kwh <= 0:
            self._last_ts = max(self._last_ts, ts)
            return
        index = max(int((ts - self.start_ts) // 900), 0)
        while len(self.quarters) <= index:
            self.quarters.append(0.0)
        self.quarters[index] += kwh
        self._last_ts = max(self._last_ts, ts)

    @property
    def kwh(self) -> float:
        return sum(self.quarters)

    @property
    def minutes(self) -> int:
        return len(self.quarters) * 15

    @property
    def peak_kw(self) -> float:
        return max(self.quarters, default=0.0) * 4


def percentile(values: list[float], fraction: float) -> float | None:
    """Eenvoudig percentiel zonder interpolatie."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * fraction)))]


def plausible(run: dict) -> bool:
    """Een run met kwartieren binnen wat een apparaat kan verbruiken."""
    quarters = run.get("quarters") or []
    return bool(quarters) and max(quarters) <= MAX_QUARTER_KWH


def default_profile(kwh: float, minutes: int) -> list[float]:
    """Vlak profiel als er nog niets geleerd is."""
    count = max(1, round(minutes / 15))
    return [kwh / count] * count


def build_profile(
    runs: list[dict], program: str | None, default_kwh: float, default_minutes: int
) -> Profile:
    """Profiel voor een programma uit de opgeslagen runs.

    Runs van hetzelfde programma gaan voor. Zijn dat er te weinig, dan tellen
    alle runs van het apparaat mee. Zijn er helemaal te weinig, dan volgt een
    vlak standaardprofiel.
    """
    usable = [r for r in runs if plausible(r)]
    # Runs waarbij een ander apparaat op de fase meedraaide tellen alleen mee
    # zolang er nog te weinig schone runs zijn.
    clean = [r for r in usable if not r.get("verstoord")]
    if len(clean) >= MIN_RUNS_FOR_PROFILE:
        usable = clean
    same = [r for r in usable if program and r.get("program") == program]
    chosen = same if len(same) >= MIN_RUNS_FOR_PROFILE else usable
    chosen = chosen[-MAX_RUNS_PER_PROGRAM:]
    if len(chosen) < MIN_RUNS_FOR_PROFILE:
        return Profile(
            program, default_profile(default_kwh, default_minutes), 0, SOURCE_DEFAULT
        )
    length = round(statistics.median(len(r["quarters"]) for r in chosen))
    quarters = []
    for index in range(length):
        values = [
            r["quarters"][index] if index < len(r["quarters"]) else 0.0 for r in chosen
        ]
        quarters.append(round(statistics.median(values), 4))
    sources = {r.get("source", SOURCE_MEASURED) for r in chosen}
    source = SOURCE_PHASE if sources == {SOURCE_PHASE} else SOURCE_MEASURED
    return Profile(program if chosen is same else None, quarters, len(chosen), source)


class RunAccumulator:
    """Telt energie per kwartier vanaf de start van een run."""

    def __init__(self, start_ts: float) -> None:
        self.start_ts = start_ts
        self.quarters: list[float] = []
        self._last_ts = start_ts

    def add(self, ts: float, power_kw: float) -> None:
        """Voeg het vermogen toe over de tijd sinds de vorige meting."""
        if ts <= self._last_ts:
            return
        power_kw = max(power_kw, 0.0)
        moment = self._last_ts
        while moment < ts:
            index = int((moment - self.start_ts) // 900)
            boundary = self.start_ts + (index + 1) * 900
            step_end = min(ts, boundary)
            while len(self.quarters) <= index:
                self.quarters.append(0.0)
            self.quarters[index] += power_kw * (step_end - moment) / 3600
            moment = step_end
        self._last_ts = ts

    def add_energy(self, ts: float, kwh: float) -> None:
        """Voeg energie uit een teller toe aan het kwartier van ``ts``."""
        if kwh <= 0:
            self._last_ts = max(self._last_ts, ts)
            return
        index = max(int((ts - self.start_ts) // 900), 0)
        while len(self.quarters) <= index:
            self.quarters.append(0.0)
        self.quarters[index] += kwh
        self._last_ts = max(self._last_ts, ts)

    @property
    def kwh(self) -> float:
        return sum(self.quarters)
