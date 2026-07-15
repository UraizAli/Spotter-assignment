"""Cost-effective fuel-stop selection along a route.

Model:
  * Range R = 500 mi, efficiency 10 mpg, so a full tank holds R / mpg gallons.
  * The vehicle departs with a full tank and only needs to refuel when the
    remaining distance exceeds its range - so trips <= R need no stop and longer
    trips show multiple stops.
  * At each mandatory refuel we pick the cheapest station reachable within one
    tank (preferring the far band so the range is actually used). Fuel for the
    leg up to each stop is priced at that stop; the first leg is priced at the
    cheapest station near the origin. Total gallons purchased therefore equals
    the trip's consumption, total_miles / mpg.
"""
from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-9


@dataclass
class Candidate:
    mile: float
    price: float
    name: str
    city: str
    state: str
    latitude: float
    longitude: float
    off_route_miles: float = 0.0
    opis_id: int | None = None
    is_origin_fill: bool = False


@dataclass
class FuelStop:
    candidate: Candidate
    gallons: float
    cost: float
    mile: float


@dataclass
class FuelPlan:
    stops: list[FuelStop] = field(default_factory=list)
    total_cost: float = 0.0
    total_gallons: float = 0.0
    total_miles: float = 0.0
    feasible: bool = True
    warnings: list[str] = field(default_factory=list)


def _origin_reference(candidates: list[Candidate], range_miles: float, origin_fill_radius: float) -> Candidate | None:
    """Station used to price the departure top-up: cheapest near the start."""
    near = [c for c in candidates if c.mile <= origin_fill_radius + EPS]
    if near:
        return min(near, key=lambda c: c.price)
    reachable = [c for c in candidates if c.mile <= range_miles + EPS]
    pool = reachable or candidates
    return min(pool, key=lambda c: c.mile) if pool else None


def plan_fuel_stops(
    candidates: list[Candidate],
    total_miles: float,
    range_miles: float,
    mpg: float,
    origin_fill_radius: float = 50.0,
    min_leg_fraction: float = 0.5,
) -> FuelPlan:
    plan = FuelPlan(total_miles=total_miles, total_gallons=total_miles / mpg)
    candidates = sorted(candidates, key=lambda c: c.mile)

    origin_ref = _origin_reference(candidates, range_miles, origin_fill_radius)
    if origin_ref is None:
        plan.feasible = False
        plan.warnings.append('No fuel stations were found along this route.')
        return plan

    origin = Candidate(
        mile=0.0,
        price=origin_ref.price,
        name=f'Origin fill-up near {origin_ref.city}, {origin_ref.state}',
        city=origin_ref.city,
        state=origin_ref.state,
        latitude=origin_ref.latitude,
        longitude=origin_ref.longitude,
        off_route_miles=origin_ref.off_route_miles,
        opis_id=origin_ref.opis_id,
        is_origin_fill=True,
    )

    fueling_points: list[Candidate] = [origin]
    pos = 0.0
    guard = 0
    while (total_miles - pos) > range_miles + EPS:
        window = [c for c in candidates if pos + EPS < c.mile <= pos + range_miles + EPS]
        if not window:
            plan.feasible = False
            plan.warnings.append(
                f'No fuel station within {range_miles:.0f} mi after mile {pos:.0f}; '
                'the price data may not fully cover this route.'
            )
            break
        far_band = [c for c in window if c.mile >= pos + range_miles * min_leg_fraction]
        pool = far_band or window
        chosen = min(pool, key=lambda c: (c.price, -c.mile))
        fueling_points.append(chosen)
        pos = chosen.mile
        guard += 1
        if guard > 10000:
            break

    cost = 0.0
    for i, fp in enumerate(fueling_points):
        leg_end = fueling_points[i + 1].mile if i + 1 < len(fueling_points) else total_miles
        gallons = max(0.0, leg_end - fp.mile) / mpg
        stop_cost = gallons * fp.price
        cost += stop_cost
        plan.stops.append(FuelStop(candidate=fp, gallons=gallons, cost=stop_cost, mile=fp.mile))

    plan.total_cost = cost
    return plan
