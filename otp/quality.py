"""Load trips.csv and decide, row by row, what we are willing to count.

The export is a raw 7am dump. Some rows are wrong in ways that change the
answer, so every row carries a verdict and a reason, and nothing is dropped
silently. `data_quality_report` re-reads these verdicts, which is what makes
a headline number checkable rather than taken on faith.

Verdicts:
    COUNTED     — used in metrics
    CORRECTED   — repaired on unambiguous evidence, then counted (audit trail kept)
    QUARANTINED — excluded; we cannot state a delay for it honestly
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))

# A trip is "late" at or beyond this arrival delay. Not in the data, not in the
# brief — this is our call, and it is the first thing we would confirm with Priya.
DEFAULT_LATE_THRESHOLD_MIN = 5

# Beyond this, a delay is a broken clock rather than a bad morning.
IMPLAUSIBLE_DELAY_MIN = 180

TS_FIELDS = (
    "scheduled_departure",
    "actual_departure",
    "scheduled_arrival",
    "actual_arrival",
)


@dataclass
class Trip:
    trip_id: str
    service_date: str
    route_id: str
    route_label: str
    vehicle_plate: str
    device_id: str
    booked_seats: int | None
    capacity: int | None

    scheduled_departure: datetime | None = None
    actual_departure: datetime | None = None
    scheduled_arrival: datetime | None = None
    actual_arrival: datetime | None = None

    verdict: str = "COUNTED"
    rules: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def arrival_delay_min(self) -> float | None:
        if self.scheduled_arrival is None or self.actual_arrival is None:
            return None
        return (self.actual_arrival - self.scheduled_arrival).total_seconds() / 60

    @property
    def departure_delay_min(self) -> float | None:
        if self.scheduled_departure is None or self.actual_departure is None:
            return None
        return (self.actual_departure - self.scheduled_departure).total_seconds() / 60

    @property
    def actual_runtime_min(self) -> float | None:
        if self.actual_departure is None or self.actual_arrival is None:
            return None
        return (self.actual_arrival - self.actual_departure).total_seconds() / 60

    @property
    def scheduled_runtime_min(self) -> float | None:
        if self.scheduled_departure is None or self.scheduled_arrival is None:
            return None
        return (self.scheduled_arrival - self.scheduled_departure).total_seconds() / 60

    def quarantine(self, rule: str, note: str) -> None:
        self.verdict = "QUARANTINED"
        self.rules.append(rule)
        self.notes.append(note)

    def correct(self, rule: str, note: str) -> None:
        if self.verdict != "QUARANTINED":
            self.verdict = "CORRECTED"
        self.rules.append(rule)
        self.notes.append(note)


def _parse_ts(value: str | None) -> tuple[datetime | None, str | None]:
    """Return (datetime, problem). A problem string means we could not trust it."""
    raw = (value or "").strip()
    if not raw:
        return None, "missing"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        # e.g. '2026-06-17T08:60:00+05:30' — minute 60 is not a time.
        return None, "unparseable"
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST), "naive"
    if parsed.utcoffset() != IST.utcoffset(None):
        return parsed, "wrong_offset"
    return parsed, None


def _int(value: str | None) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _dup_key(row: dict) -> tuple[str, str, str]:
    return (
        row.get("route_id", ""),
        row.get("vehicle_plate", ""),
        (row.get("scheduled_departure") or "").strip(),
    )


def _identity(row: dict) -> tuple:
    """Everything except the trip_id — two rows equal here are the same trip twice."""
    return tuple(v for k, v in sorted(row.items()) if k != "trip_id")


def load_trips(path: str | Path) -> list[Trip]:
    """Load trips.csv and apply every quality rule. Nothing is dropped silently."""
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
    trips: list[Trip] = []

    for row in rows:
        trip = Trip(
            trip_id=row.get("trip_id", ""),
            service_date=row.get("service_date", ""),
            route_id=row.get("route_id", ""),
            route_label=row.get("route_label", ""),
            vehicle_plate=row.get("vehicle_plate", ""),
            device_id=row.get("device_id", ""),
            booked_seats=_int(row.get("booked_seats")),
            capacity=_int(row.get("capacity")),
            raw=dict(row),
        )

        # R1/R2 — timestamp integrity.
        for fieldname in TS_FIELDS:
            parsed, problem = _parse_ts(row.get(fieldname))
            setattr(trip, fieldname, parsed)
            if problem == "unparseable":
                trip.quarantine(
                    "R1_malformed_timestamp",
                    f"{fieldname}={row.get(fieldname)!r} is not a valid time",
                )
            elif problem == "missing" and fieldname in (
                "scheduled_arrival",
                "actual_arrival",
            ):
                trip.quarantine(
                    "R4_missing_arrival",
                    f"{fieldname} is blank, so arrival delay cannot be computed",
                )
            elif problem == "wrong_offset":
                trip.notes.append(f"{fieldname} carried offset {parsed.utcoffset()}")

        trips.append(trip)

    _apply_offset_repair(trips)
    _apply_impossible_runtime(trips)
    _apply_duplicates(trips)
    _apply_implausible_delay(trips)
    return trips


def _apply_offset_repair(trips: list[Trip]) -> None:
    """R2 — a timestamp stamped with the wrong UTC offset.

    TRIP_044's actual_arrival arrives as +00:00 while every other field on the
    row is +05:30, which reads as 333 minutes late. We only repair it when the
    wall-clock reading produces a believable runtime and the UTC reading does
    not; that cross-check is the evidence, and it is recorded on the row.
    """
    for trip in trips:
        if trip.verdict == "QUARANTINED":
            continue
        for fieldname in TS_FIELDS:
            value: datetime | None = getattr(trip, fieldname)
            if value is None or value.utcoffset() == IST.utcoffset(None):
                continue

            as_wall_clock = value.replace(tzinfo=IST)
            before = trip.arrival_delay_min
            setattr(trip, fieldname, as_wall_clock)
            after = trip.arrival_delay_min
            runtime = trip.actual_runtime_min
            scheduled = trip.scheduled_runtime_min

            plausible = (
                runtime is not None
                and scheduled is not None
                and 0 < runtime < scheduled + IMPLAUSIBLE_DELAY_MIN
            )
            if plausible:
                trip.correct(
                    "R2_wrong_utc_offset",
                    f"{fieldname} was stamped {value.utcoffset()}; every other field on "
                    f"this row is +05:30. Read as IST wall-clock the runtime is "
                    f"{runtime:.0f}m against {scheduled:.0f}m scheduled, so the delay is "
                    f"{after:.0f}m rather than {before:.0f}m.",
                )
            else:
                setattr(trip, fieldname, value)
                trip.quarantine(
                    "R2_wrong_utc_offset",
                    f"{fieldname} has offset {value.utcoffset()} and reinterpreting it "
                    f"as IST does not produce a believable runtime",
                )


def _apply_impossible_runtime(trips: list[Trip]) -> None:
    """R3 — the bus arrives before it leaves."""
    for trip in trips:
        if trip.verdict == "QUARANTINED":
            continue
        runtime = trip.actual_runtime_min
        if runtime is not None and runtime < 0:
            trip.quarantine(
                "R3_impossible_runtime",
                f"actual_arrival is {abs(runtime):.0f}m before actual_departure",
            )


def _apply_duplicates(trips: list[Trip]) -> None:
    """R5/R6 — the same trip reported more than once.

    An exact re-send is safe to collapse. A re-send that *disagrees* about the
    times is not: picking a winner would be inventing an answer, so every copy
    is quarantined and named in the report for a human to settle.
    """
    groups: dict[tuple, list[Trip]] = defaultdict(list)
    for trip in trips:
        groups[_dup_key(trip.raw)].append(trip)

    for key, group in groups.items():
        if len(group) < 2 or not key[2]:
            continue

        by_identity: dict[tuple, list[Trip]] = defaultdict(list)
        for trip in group:
            by_identity[_identity(trip.raw)].append(trip)

        # R5 — byte-identical copies: keep the first, retire the rest.
        for copies in by_identity.values():
            for dup in copies[1:]:
                dup.quarantine(
                    "R5_exact_duplicate",
                    f"identical in every field except trip_id to {copies[0].trip_id}",
                )

        # R6 — copies that disagree on the actual times.
        survivors = [t for t in group if t.verdict != "QUARANTINED"]
        if len(survivors) > 1:
            names = ", ".join(sorted(t.trip_id for t in survivors))
            for trip in survivors:
                others = sorted(t.trip_id for t in survivors if t is not trip)
                trip.quarantine(
                    "R6_conflicting_duplicate",
                    f"same route/vehicle/scheduled_departure as {', '.join(others)} but "
                    f"the reported times differ; conflicting set: {names}. Not resolved "
                    f"automatically — a human should decide which report is real.",
                )


def _apply_implausible_delay(trips: list[Trip]) -> None:
    """R7 — a delay so large it is a broken clock, not a bad morning."""
    for trip in trips:
        if trip.verdict == "QUARANTINED":
            continue
        delay = trip.arrival_delay_min
        if delay is not None and abs(delay) > IMPLAUSIBLE_DELAY_MIN:
            trip.quarantine(
                "R7_implausible_delay",
                f"arrival delay of {delay:.0f}m exceeds the {IMPLAUSIBLE_DELAY_MIN}m "
                f"plausibility ceiling and no correction rule explains it",
            )


# A device produces timestamps; it does not control how many times the pipeline
# re-sends a row. Blaming a unit for duplicate delivery would point maintenance
# at the wrong box, so the two classes of fault are counted separately.
TELEMETRY_RULES = {
    "R1_malformed_timestamp",
    "R2_wrong_utc_offset",
    "R3_impossible_runtime",
    "R4_missing_arrival",
    "R7_implausible_delay",
}
PIPELINE_RULES = {"R5_exact_duplicate", "R6_conflicting_duplicate"}


def device_reliability(trips: list[Trip]) -> list[dict]:
    """Telemetry-fault rate per device.

    A flaky unit shows up on more than one trip, so a device with repeated
    *telemetry* faults is a hardware story, not a punctuality story. Duplicate
    delivery is counted too, but separately, because it is an ingestion fault
    rather than something the box on the bus did.
    """
    total: Counter = Counter()
    telemetry: Counter = Counter()
    pipeline: Counter = Counter()
    reasons: dict[str, set[str]] = defaultdict(set)

    for trip in trips:
        total[trip.device_id] += 1
        if trip.verdict == "COUNTED":
            continue
        fired = set(trip.rules)
        reasons[trip.device_id].update(fired)
        if fired & TELEMETRY_RULES:
            telemetry[trip.device_id] += 1
        if fired & PIPELINE_RULES:
            pipeline[trip.device_id] += 1

    out = []
    for device, count in sorted(total.items()):
        out.append(
            {
                "device_id": device,
                "trips": count,
                "telemetry_faults": telemetry[device],
                "telemetry_fault_rate_pct": (
                    round(100 * telemetry[device] / count, 1) if count else 0.0
                ),
                "duplicate_deliveries": pipeline[device],
                "rules_seen": sorted(reasons[device]),
                # Two or more independent telemetry faults on one unit is a
                # pattern worth a maintenance ticket, not a coincidence.
                "suspect_hardware": telemetry[device] >= 2,
            }
        )
    return sorted(out, key=lambda d: (-d["telemetry_faults"], -d["duplicate_deliveries"]))
