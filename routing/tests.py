"""Unit tests for the local geometry helpers and the fuel-stop optimizer.

These run without any network access or database.
"""
import numpy as np
from django.test import SimpleTestCase

from routing.geo import cumulative_route_miles, match_stations_to_route
from routing.optimizer import Candidate, plan_fuel_stops


class GeoTests(SimpleTestCase):
    def test_cumulative_route_miles_monotonic(self):
        coords = np.array([[40.0, -75.0], [40.0, -76.0], [40.0, -77.0]])
        cum = cumulative_route_miles(coords)
        self.assertEqual(cum[0], 0.0)
        self.assertTrue(np.all(np.diff(cum) > 0))

    def test_match_keeps_only_corridor_stations(self):
        # A dense route (like a real one) running west along the 40th parallel.
        route = np.array([[40.0, lon] for lon in np.linspace(-75.0, -80.0, 200)])
        slat = np.array([40.0, 45.0])   # first on the route, second far north
        slon = np.array([-77.0, -77.0])
        matches = match_stations_to_route(slat, slon, route, corridor_miles=5)
        self.assertEqual([m.index for m in matches], [0])

    def test_match_mile_marker_accurate_on_long_route(self):
        # A dense ~1000 vertex route; decimation must not distort mile markers.
        route = np.array([[40.0, lon] for lon in np.linspace(-75.0, -85.0, 1000)])
        cum = cumulative_route_miles(route)
        # A station right on the route near its longitudinal midpoint.
        mid_lon = -80.0
        matches = match_stations_to_route(
            np.array([40.0]), np.array([mid_lon]), route, corridor_miles=5
        )
        self.assertEqual(len(matches), 1)
        self.assertLess(matches[0].distance_off_route, 1.0)
        # Mile marker should land near the true midpoint mileage (within ~2 mi).
        self.assertAlmostEqual(matches[0].mile_marker, cum[-1] / 2, delta=2.0)


def _c(mile, price):
    return Candidate(mile=mile, price=price, name='S', city='C', state='TX',
                     latitude=30.0, longitude=-95.0)


class OptimizerTests(SimpleTestCase):
    def test_short_trip_needs_no_refuel_stop(self):
        plan = plan_fuel_stops([_c(0, 3.50), _c(100, 3.20)], total_miles=250, range_miles=500, mpg=10)
        refuels = [s for s in plan.stops if not s.candidate.is_origin_fill]
        self.assertEqual(len(refuels), 0)
        self.assertAlmostEqual(plan.total_cost, 25.0 * 3.50, places=2)

    def test_long_trip_respects_range(self):
        candidates = [_c(m, 3.00 + (m % 7) * 0.05) for m in range(0, 1300, 25)]
        plan = plan_fuel_stops(candidates, total_miles=1200, range_miles=500, mpg=10)
        miles = [s.mile for s in plan.stops] + [1200]
        gaps = [b - a for a, b in zip(miles, miles[1:])]
        self.assertTrue(all(g <= 500 + 1e-6 for g in gaps), gaps)

    def test_total_gallons_matches_consumption(self):
        candidates = [_c(m, 3.20) for m in range(0, 1600, 40)]
        plan = plan_fuel_stops(candidates, total_miles=1500, range_miles=500, mpg=10)
        self.assertAlmostEqual(sum(s.gallons for s in plan.stops), 150.0, places=3)

    def test_no_stations_is_infeasible(self):
        plan = plan_fuel_stops([], total_miles=300, range_miles=500, mpg=10)
        self.assertFalse(plan.feasible)
        self.assertEqual(plan.total_cost, 0.0)

    def test_prefers_cheaper_far_band_station(self):
        candidates = [_c(0, 3.90), _c(300, 3.80), _c(480, 3.10)]
        plan = plan_fuel_stops(candidates, total_miles=900, range_miles=500, mpg=10, min_leg_fraction=0.5)
        refuels = [s for s in plan.stops if not s.candidate.is_origin_fill]
        self.assertTrue(any(abs(s.mile - 480) < 1 for s in refuels))
