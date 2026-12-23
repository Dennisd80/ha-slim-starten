"""Tests voor de rekenkern (zonder Home Assistant)."""

from datetime import date, datetime, time, timedelta, timezone

from custom_components.slim_starten.planner import (
    QUARTER,
    SOURCE_BATTERY,
    SOURCE_GRID,
    SOURCE_SOLAR_BATTERY,
    SOURCE_SURPLUS,
    CostParams,
    Quarter,
    deadline_for,
    energy_cost,
    in_quiet_hours,
    plan_run,
)
from custom_components.slim_starten.profiles import RunAccumulator, build_profile
from custom_components.slim_starten.runtime import runs_from_rows
from custom_components.slim_starten.sources import (
    merge_quarters,
    parse_price_quarters,
    parse_timeline,
    solar_quarters_from_wh_hours,
)
from custom_components.slim_starten.summary import summary

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 12, 18, 20, 3, tzinfo=TZ)


def quarters(prices, **kwargs):
    start = datetime(2026, 12, 18, 20, 0, tzinfo=TZ)
    return [Quarter(start + i * QUARTER, p, **kwargs) for i, p in enumerate(prices)]


def test_grid_cost_is_price():
    cost, sources = energy_cost(Quarter(NOW, 0.30), 0.5, None, CostParams())
    assert cost == 0.15
    assert sources == {SOURCE_GRID: 0.5}


def test_surplus_with_full_battery_costs_export_price():
    q = Quarter(
        NOW, 0.30, export_price=0.05, solar_kwh=1.0, house_kwh=0.2, battery_soc=100
    )
    cost, sources = energy_cost(q, 0.5, 0.32, CostParams())
    assert round(cost, 4) == 0.025
    assert sources == {SOURCE_SURPLUS: 0.5}


def test_surplus_that_would_charge_battery_costs_rte_times_value():
    q = Quarter(
        NOW, 0.30, export_price=0.05, solar_kwh=1.0, house_kwh=0.2, battery_soc=50
    )
    cost, sources = energy_cost(q, 0.5, 0.32, CostParams(rte=0.725))
    assert round(cost, 4) == round(0.5 * 0.725 * 0.32, 4)
    assert sources == {SOURCE_SOLAR_BATTERY: 0.5}


def test_battery_only_used_when_cheaper_than_grid():
    q = Quarter(NOW, 0.40, battery_soc=60)
    cost, sources = energy_cost(q, 1.0, 0.32, CostParams())
    assert cost == 0.32 and sources == {SOURCE_BATTERY: 1.0}
    q = Quarter(NOW, 0.25, battery_soc=60)
    cost, sources = energy_cost(q, 1.0, 0.32, CostParams())
    assert cost == 0.25 and sources == {SOURCE_GRID: 1.0}


def test_battery_below_reserve_is_not_used():
    q = Quarter(NOW, 0.40, battery_soc=15)
    _, sources = energy_cost(q, 1.0, 0.32, CostParams(battery_reserve_soc=20))
    assert sources == {SOURCE_GRID: 1.0}


def test_plan_picks_cheapest_window():
    prices = [0.35] * 8 + [0.20] * 8 + [0.35] * 8
    plan = plan_run(
        NOW, [0.25, 0.25], quarters(prices), CostParams(), NOW + timedelta(hours=6)
    )
    assert plan.best.start == datetime(2026, 12, 18, 22, 0, tzinfo=TZ)
    assert round(plan.best.cost, 3) == 0.1
    assert round(plan.now.cost, 3) == 0.175


def test_plan_starts_now_when_difference_is_tiny():
    prices = [0.300] * 4 + [0.298] * 20
    plan = plan_run(
        NOW, [0.5], quarters(prices), CostParams(), NOW + timedelta(hours=5)
    )
    assert plan.best.start == NOW
    assert plan.reason.startswith("wachten scheelt te weinig")


def test_plan_respects_deadline_and_quiet_hours():
    prices = [0.35] * 4 + [0.10] * 20
    plan = plan_run(
        NOW,
        [0.5, 0.5],
        quarters(prices),
        CostParams(),
        NOW + timedelta(hours=6),
        quiet=(time(21, 0), time(7, 0)),
    )
    assert plan.best is None or plan.best.end <= datetime(
        2026, 12, 18, 21, 0, tzinfo=TZ
    )


def test_plan_without_prices():
    plan = plan_run(
        NOW, [0.5], quarters([None] * 8), CostParams(), NOW + timedelta(hours=2)
    )
    assert plan.best is None
    assert plan.reason == "geen prijzen"


def test_quiet_hours_over_midnight():
    quiet = (time(23, 0), time(7, 0))
    assert in_quiet_hours(datetime(2026, 1, 1, 2, 0, tzinfo=TZ), quiet)
    assert not in_quiet_hours(datetime(2026, 1, 1, 12, 0, tzinfo=TZ), quiet)


def test_deadline_with_finish_before():
    deadline = deadline_for(NOW, timedelta(hours=24), time(14, 45))
    assert deadline == datetime(2026, 12, 19, 14, 45, tzinfo=TZ)
    assert deadline_for(NOW, timedelta(hours=3), None) == NOW + timedelta(hours=3)


def test_deadline_rolls_over_when_run_does_not_fit():
    now = datetime(2026, 12, 19, 12, 0, tzinfo=TZ)
    run = timedelta(hours=4)
    day = timedelta(hours=24)
    assert deadline_for(now, day, time(15, 0), run) == datetime(
        2026, 12, 20, 15, 0, tzinfo=TZ
    )
    assert deadline_for(now, day, time(17, 0), run) == datetime(
        2026, 12, 19, 17, 0, tzinfo=TZ
    )
    # Kort uitstel gaat voor: niet stilletjes een dag langer.
    short = timedelta(hours=5)
    assert deadline_for(now, short, time(15, 0), run) == now + short


def test_disturbed_runs_do_not_count():
    runs = [
        {"program": "eco", "quarters": [0.2]},
        {"program": "eco", "quarters": [0.2]},
        {"program": "eco", "quarters": [0.9], "verstoord": True},
        {"program": "eco", "quarters": [0.9], "verstoord": True},
        {"program": "eco", "quarters": [0.9], "verstoord": True},
    ]
    assert build_profile(runs, "eco", 1.0, 180).quarters == [0.2]
    # Zonder genoeg schone runs is een verstoord profiel beter dan geen.
    assert build_profile(runs[2:], "eco", 1.0, 180).quarters == [0.9]


def test_profile_uses_median_of_program_runs():
    runs = [
        {"program": "eco", "quarters": [0.1, 0.5, 0.1]},
        {"program": "eco", "quarters": [0.1, 0.6, 0.1]},
        {"program": "eco", "quarters": [0.1, 0.7, 0.1]},
        {"program": "kort", "quarters": [0.4]},
    ]
    profile = build_profile(runs, "eco", 1.0, 180)
    assert profile.quarters == [0.1, 0.6, 0.1]
    assert profile.runs == 3


def test_profile_default_without_runs():
    profile = build_profile([], None, 1.2, 180)
    assert len(profile.quarters) == 12
    assert round(profile.kwh, 3) == 1.2


def test_run_accumulator_splits_over_quarters():
    acc = RunAccumulator(0)
    acc.add(1800, 2.0)
    assert [round(q, 3) for q in acc.quarters] == [0.5, 0.5]


def test_runs_from_phase_rows_subtracts_baseline():
    begin = datetime(2026, 12, 15, 2, 15, tzinfo=TZ)
    finish = begin + timedelta(minutes=30)
    t0 = begin.timestamp()
    rows = [(t0 - 1800 + i * 300, 0.02) for i in range(6)]
    rows += [(t0 + i * 300, 2.22) for i in range(6)]
    run = runs_from_rows(rows, begin, finish, derived=True)
    assert run is not None
    assert round(run["kwh"], 2) == 1.1


def test_parse_tibber_quarters_in_cents():
    attr = {
        "start": "2026-12-18T20:00:00+01:00",
        "minutes": 15,
        "prices": [33.0, 32.0],
        "energy": [16.0, 15.0],
    }
    parsed = parse_price_quarters(attr, "ct/kWh", datetime.fromisoformat)
    first = datetime(2026, 12, 18, 20, 0, tzinfo=TZ)
    assert parsed[first] == (0.33, 0.16)


def test_timeline_and_merge():
    attrs = {
        "timeline_available": True,
        "interval_minutes": 15,
        "interval_count": 96,
        "local_date": "2026-12-18",
        "generated_at": "2026-12-18T10:51:00+01:00",
        "series": {
            "price_per_kwh": [0.30] * 96,
            "solar_forecast_kwh": [0.0] * 96,
            "consumption_forecast_kwh": [0.2] * 96,
        },
        "operations": {
            "planned_discharge_from_battery_kwh": [0.0] * 96,
            "planned_soc_pct": [50.0] * 96,
        },
    }
    timeline = parse_timeline(attrs, datetime.fromisoformat)
    merged = merge_quarters(
        {}, timeline, from_time=NOW, count=4, net_metering_until=date(2027, 1, 1)
    )
    assert merged[0].start == datetime(2026, 12, 18, 20, 0, tzinfo=TZ)
    assert merged[0].price == 0.30
    assert merged[0].export_price == 0.30
    assert merged[0].battery_soc == 50.0


def test_export_price_after_net_metering():
    prices = {datetime(2027, 1, 2, 12, 0, tzinfo=TZ): (0.30, 0.10)}
    merged = merge_quarters(
        prices,
        {},
        from_time=datetime(2027, 1, 2, 12, 0, tzinfo=TZ),
        count=1,
        net_metering_until=date(2027, 1, 1),
    )
    assert merged[0].export_price == 0.10


def test_implausible_run_is_ignored():
    runs = [
        {"program": "eco", "quarters": [0.2, 0.3]},
        {"program": "eco", "quarters": [112.0, 0.3]},
        {"program": "eco", "quarters": [0.2, 0.3]},
    ]
    profile = build_profile(runs, "eco", 1.0, 60)
    assert profile.runs == 2
    assert profile.quarters == [0.2, 0.3]


def test_forecast_solar_fills_missing_solar():
    solar = solar_quarters_from_wh_hours(
        {"2026-12-19T12:00:00+01:00": 800}, datetime.fromisoformat
    )
    noon = datetime(2026, 12, 19, 12, 0, tzinfo=TZ)
    assert solar[noon] == 0.2
    merged = merge_quarters(
        {noon: (0.30, 0.15)},
        {},
        from_time=noon,
        count=1,
        net_metering_until=date(2027, 1, 1),
        solar_fallback=solar,
    )
    assert merged[0].solar_kwh == 0.2
    # Het accuplan gaat voor als het zon heeft.
    merged = merge_quarters(
        {noon: (0.30, 0.15)},
        {noon: {"solar_kwh": 0.05}},
        from_time=noon,
        count=1,
        net_metering_until=date(2027, 1, 1),
        solar_fallback=solar,
    )
    assert merged[0].solar_kwh == 0.05


def test_summary_counts_other_moment_only_from_one_cent():
    decisions = [
        {
            "beste_start": "2026-12-19T23:30:00+01:00",
            "werkelijke_start": "2026-12-20T03:45:00+01:00",
            "verschil": 0.003,
        },
        {
            "beste_start": "2026-12-19T23:30:00+01:00",
            "werkelijke_start": "2026-12-20T03:45:00+01:00",
            "verschil": 0.05,
        },
    ]
    result = summary(decisions)
    assert result["beoordeeld"] == 2
    assert result["ander_moment"] == 1
    assert result["totaal_verschil"] == 0.053


def test_small_saving_starts_now():
    """Wachten voor een paar cent is de moeite niet (ontwerp: 5 cent of 10 %)."""
    prices = [0.30] * 4 + [0.26] * 4 + [0.30] * 8
    plan = plan_run(
        NOW, [0.25] * 4, quarters(prices), CostParams(), NOW + timedelta(hours=3)
    )
    assert plan.best.start == NOW
    assert "te weinig" in plan.reason


def test_small_saving_never_starts_in_quiet_hours():
    """Valt nu in de stille uren, dan wint nu starten nooit."""
    prices = [0.30] * 4 + [0.26] * 4 + [0.30] * 8
    plan = plan_run(
        NOW,
        [0.25] * 4,
        quarters(prices),
        CostParams(),
        NOW + timedelta(hours=3),
        quiet=(time(20, 0), time(21, 0)),
    )
    assert plan.best.start >= datetime(2026, 12, 18, 21, 0, tzinfo=TZ)
