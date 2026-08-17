"""Punctuality maths.

Every number Priya could be asked to defend is computed here, in ordinary
deterministic Python. The model's job is to phrase these numbers, never to
derive them — an LLM doing percentile arithmetic in its head is the failure
mode this module exists to prevent.

Headline metric is the **share of trips arriving at or beyond the late
threshold**, reported alongside the **median** delay. Deliberately not the mean:
a single mis-stamped row (TRIP_044 reads as 333 minutes late before repair)
moves a mean enough to change the story, and moves a median not at all.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import median

from .quality import DEFAULT_LATE_THRESHOLD_MIN, Trip


def _percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile. Small n here; no interpolation games."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int(round(pct / 100 * len(ordered) + 0.5))))
    return ordered[rank - 1]


def _in_window(trip: Trip, start_date: str | None, end_date: str | None) -> bool:
    if start_date and trip.service_date < start_date:
        return False
    if end_date and trip.service_date > end_date:
        return False
    return True


def select(
    trips: list[Trip],
    route_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[list[Trip], list[Trip]]:
    """Split the requested slice into (countable, quarantined)."""
    scope = [
        t
        for t in trips
        if _in_window(t, start_date, end_date)
        and (route_id is None or t.route_id.upper() == route_id.upper())
    ]
    countable = [
        t for t in scope if t.verdict != "QUARANTINED" and t.arrival_delay_min is not None
    ]
    quarantined = [t for t in scope if t.verdict == "QUARANTINED"]
    return countable, quarantined


def summarise(
    countable: list[Trip],
    quarantined: list[Trip],
    late_threshold_min: int = DEFAULT_LATE_THRESHOLD_MIN,
) -> dict:
    """Compute the defensible summary for one slice of trips."""
    delays = [t.arrival_delay_min for t in countable]
    late = [t for t in countable if t.arrival_delay_min >= late_threshold_min]

    summary: dict = {
        "trips_counted": len(countable),
        "trips_quarantined": len(quarantined),
        "late_threshold_min": late_threshold_min,
        "trips_late": len(late),
        "share_late_pct": round(100 * len(late) / len(countable), 1) if countable else None,
        "median_delay_min": round(median(delays), 1) if delays else None,
        "p90_delay_min": round(_percentile(delays, 90), 1) if delays else None,
        "max_delay_min": round(max(delays), 1) if delays else None,
        "mean_delay_min": round(sum(delays) / len(delays), 1) if delays else None,
        "days_observed": sorted({t.service_date for t in countable}),
        "days_with_a_late_trip": sorted({t.service_date for t in late}),
    }

    if countable:
        worst = max(countable, key=lambda t: t.arrival_delay_min)
        summary["worst_trip"] = {
            "trip_id": worst.trip_id,
            "service_date": worst.service_date,
            "delay_min": round(worst.arrival_delay_min, 1),
            "vehicle_plate": worst.vehicle_plate,
            "device_id": worst.device_id,
        }

    summary["pattern"] = _pattern_verdict(summary, countable, late)
    summary["confidence"] = _confidence(countable, quarantined)
    return summary


def _pattern_verdict(summary: dict, countable: list[Trip], late: list[Trip]) -> dict:
    """Is this a pattern or a bad day? Stated as a rule, not a vibe.

    Priya's actual question is "is it a real pattern" — so the tool commits to
    an answer and shows the rule it used, rather than leaving the model to
    improvise a verdict from the numbers.
    """
    if not countable:
        return {"verdict": "no_data", "why": "no countable trips in this slice"}

    late_days = {t.service_date for t in late}
    observed_days = {t.service_date for t in countable}
    share = summary["share_late_pct"] or 0

    if len(late_days) >= 3 and share >= 50:
        verdict = "persistent"
        why = (
            f"late on {len(late_days)} of {len(observed_days)} service days and "
            f"{share}% of trips met the late threshold"
        )
    elif len(late_days) >= 2:
        verdict = "recurring"
        why = f"late trips on {len(late_days)} separate service days"
    elif len(late_days) == 1:
        verdict = "isolated"
        why = f"late trips confined to {sorted(late_days)[0]}"
    else:
        verdict = "clean"
        why = "no trip met the late threshold"

    return {
        "verdict": verdict,
        "why": why,
        "rule": "persistent = late on >=3 days AND >=50% of trips late; "
        "recurring = late on >=2 days; isolated = late on 1 day; else clean",
    }


def _confidence(countable: list[Trip], quarantined: list[Trip]) -> dict:
    """How much of the slice survived cleaning, and does that undercut the answer?"""
    total = len(countable) + len(quarantined)
    if total == 0:
        return {"level": "none", "why": "no trips in this slice"}

    dropped_pct = round(100 * len(quarantined) / total, 1)
    if len(countable) < 3:
        level = "low"
        why = f"only {len(countable)} countable trips — too few to call a pattern"
    elif dropped_pct >= 25:
        level = "low"
        why = f"{dropped_pct}% of trips in this slice were quarantined"
    elif dropped_pct > 0:
        level = "medium"
        why = f"{dropped_pct}% of trips quarantined; see data_quality_report"
    else:
        level = "high"
        why = "every trip in this slice passed the quality rules"
    return {"level": level, "why": why, "quarantined_pct": dropped_pct}


# A route with one observed trip can post "100% late" and top a leaderboard on a
# single bad morning. That is the number that gets a regional review torn apart,
# so thin routes are held out of the ranking and listed separately instead.
MIN_TRIPS_FOR_RANKING = 3


def by_route(
    trips: list[Trip],
    start_date: str | None = None,
    end_date: str | None = None,
    late_threshold_min: int = DEFAULT_LATE_THRESHOLD_MIN,
    min_trips: int = MIN_TRIPS_FOR_RANKING,
) -> dict:
    """Per-route summaries, worst first, with thin samples held out.

    Ranks every route on the same rule. There is no vehicle, route or device
    allow-list here, and adding one would make the ranking a claim we could not
    defend — see the TRUST BOUNDARY section of the README.
    """
    routes = sorted({t.route_id for t in trips if t.route_id})
    ranked, thin = [], []
    for route_id in routes:
        countable, quarantined = select(trips, route_id, start_date, end_date)
        summary = summarise(countable, quarantined, late_threshold_min)
        summary["route_id"] = route_id
        label = next((t.route_label for t in countable + quarantined if t.route_label), route_id)
        summary["route_label"] = label
        (ranked if summary["trips_counted"] >= min_trips else thin).append(summary)

    order = lambda s: (-(s["share_late_pct"] or 0), -(s["median_delay_min"] or 0))
    return {
        "ranked": sorted(ranked, key=order),
        "insufficient_sample": sorted(thin, key=order),
        "min_trips_for_ranking": min_trips,
        "note": (
            f"Routes with fewer than {min_trips} countable trips are listed under "
            "insufficient_sample rather than ranked — a single trip can read as "
            "'100% late' and would not survive scrutiny as a leaderboard position."
        ),
    }


def by_vehicle(
    trips: list[Trip],
    start_date: str | None = None,
    end_date: str | None = None,
    late_threshold_min: int = DEFAULT_LATE_THRESHOLD_MIN,
    min_trips: int = MIN_TRIPS_FOR_RANKING,
) -> dict:
    """Per-vehicle summaries, worst first. Same rule for every plate, no exemptions."""
    grouped: dict[str, list[Trip]] = defaultdict(list)
    for trip in trips:
        if _in_window(trip, start_date, end_date) and trip.vehicle_plate:
            grouped[trip.vehicle_plate].append(trip)

    ranked, thin = [], []
    for plate, group in grouped.items():
        countable = [
            t for t in group if t.verdict != "QUARANTINED" and t.arrival_delay_min is not None
        ]
        quarantined = [t for t in group if t.verdict == "QUARANTINED"]
        summary = summarise(countable, quarantined, late_threshold_min)
        summary["vehicle_plate"] = plate
        summary["routes"] = sorted({t.route_id for t in group if t.route_id})
        (ranked if summary["trips_counted"] >= min_trips else thin).append(summary)

    order = lambda s: (-(s["share_late_pct"] or 0), -(s["median_delay_min"] or 0))
    return {
        "ranked": sorted(ranked, key=order),
        "insufficient_sample": sorted(thin, key=order),
        "min_trips_for_ranking": min_trips,
    }


def trip_rows(trips: list[Trip]) -> list[dict]:
    """Flatten trips into the evidence table behind a headline number."""
    rows = []
    for trip in sorted(trips, key=lambda t: (t.service_date, t.scheduled_departure or "")):
        delay = trip.arrival_delay_min
        rows.append(
            {
                "trip_id": trip.trip_id,
                "service_date": trip.service_date,
                "route_id": trip.route_id,
                "vehicle_plate": trip.vehicle_plate,
                "device_id": trip.device_id,
                "scheduled_arrival": trip.raw.get("scheduled_arrival") or None,
                "actual_arrival": trip.raw.get("actual_arrival") or None,
                "arrival_delay_min": round(delay, 1) if delay is not None else None,
                "departure_delay_min": (
                    round(trip.departure_delay_min, 1)
                    if trip.departure_delay_min is not None
                    else None
                ),
                "verdict": trip.verdict,
                "rules": trip.rules,
                "notes": trip.notes,
            }
        )
    return rows
