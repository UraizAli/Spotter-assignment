"""The single fuel-optimized route endpoint."""
from __future__ import annotations

import time

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.views.generic import TemplateView
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

import hashlib

from .external import (
    ExternalServiceError,
    Location,
    Route,
    geocode,
    get_call_count,
    get_route,
    normalize_query,
    reset_call_count,
)
from .geo import match_stations_to_route
from .models import FuelStation
from .optimizer import Candidate, plan_fuel_stops
from .serializers import RouteRequestSerializer

# Fuel prices and routes are static, so identical trips can be cached and served
# with zero external calls.
ROUTE_CACHE_TTL = 60 * 60 * 24  # 24 hours


def _load_candidates(route: Route) -> list[Candidate]:
    """Stations within the route corridor, as optimizer candidates."""
    coords = route.coordinates
    lat, lon = coords[:, 0], coords[:, 1]
    pad = settings.ROUTE_CORRIDOR_MILES / 69.0
    lon_pad = settings.ROUTE_CORRIDOR_MILES / (69.0 * max(np.cos(np.radians(float(lat.mean()))), 0.01))

    rows = list(
        FuelStation.objects.filter(
            latitude__isnull=False,
            longitude__isnull=False,
            latitude__gte=float(lat.min()) - pad,
            latitude__lte=float(lat.max()) + pad,
            longitude__gte=float(lon.min()) - lon_pad,
            longitude__lte=float(lon.max()) + lon_pad,
        ).values('opis_id', 'name', 'city', 'state', 'retail_price', 'latitude', 'longitude')
    )
    if not rows:
        return []

    slat = np.fromiter((r['latitude'] for r in rows), dtype=float, count=len(rows))
    slon = np.fromiter((r['longitude'] for r in rows), dtype=float, count=len(rows))
    matches = match_stations_to_route(slat, slon, coords, settings.ROUTE_CORRIDOR_MILES)

    candidates = []
    for m in matches:
        r = rows[m.index]
        candidates.append(
            Candidate(
                mile=m.mile_marker,
                price=float(r['retail_price']),
                name=r['name'],
                city=r['city'],
                state=r['state'],
                latitude=r['latitude'],
                longitude=r['longitude'],
                off_route_miles=m.distance_off_route,
                opis_id=r['opis_id'],
            )
        )
    return candidates


def _geojson(route: Route, start: Location, finish: Location, stops) -> dict:
    """Build a GeoJSON FeatureCollection - the map of the route."""
    features = [
        {
            'type': 'Feature',
            'properties': {'kind': 'route', 'distance_miles': round(route.total_miles, 1)},
            'geometry': {
                'type': 'LineString',
                'coordinates': [[round(float(lon), 6), round(float(lat), 6)] for lat, lon in route.coordinates],
            },
        },
        _point('start', start.name, start.longitude, start.latitude),
        _point('finish', finish.name, finish.longitude, finish.latitude),
    ]
    for i, s in enumerate(stops, start=1):
        c = s.candidate
        features.append({
            'type': 'Feature',
            'properties': {
                'kind': 'origin_fill' if c.is_origin_fill else 'fuel_stop',
                'order': i,
                'name': c.name,
                'city': c.city,
                'state': c.state,
                'price_per_gallon': round(c.price, 3),
                'gallons': round(s.gallons, 2),
                'cost_usd': round(s.cost, 2),
                'mile_marker': round(s.mile, 1),
            },
            'geometry': {'type': 'Point', 'coordinates': [round(c.longitude, 6), round(c.latitude, 6)]},
        })
    return {'type': 'FeatureCollection', 'features': features}


def _point(kind: str, name: str, lon: float, lat: float) -> dict:
    return {
        'type': 'Feature',
        'properties': {'kind': kind, 'name': name},
        'geometry': {'type': 'Point', 'coordinates': [round(lon, 6), round(lat, 6)]},
    }


class MapView(TemplateView):
    """A small HTML page that calls the JSON API and draws the result on a map.

    The API stays JSON-first; this page is just a client of ``/api/route/`` that
    renders the returned GeoJSON with MapLibre GL JS plus a fuel summary.
    """

    template_name = 'routing/map.html'


class RoutePlanView(APIView):
    """Plan a fuel-optimized route between two U.S. locations.

    GET/POST params: ``start`` and ``finish`` (e.g. "Chicago, IL").
    Returns the route map (GeoJSON), the optimal fuel stops and the total
    fuel cost (10 mpg, 500-mile range).
    """

    def get(self, request: Request) -> Response:
        return self._handle(request.query_params)

    def post(self, request: Request) -> Response:
        return self._handle(request.data)

    def _handle(self, data) -> Response:
        req = RouteRequestSerializer(data=data)
        req.is_valid(raise_exception=True)
        start_q = req.validated_data['start']
        finish_q = req.validated_data['finish']

        key_src = f'{normalize_query(start_q)}|{normalize_query(finish_q)}'
        cache_key = f'route:{hashlib.sha1(key_src.encode()).hexdigest()}'
        cached = cache.get(cache_key)
        if cached is not None:
            return Response({**cached, 'cached': True, 'external_api_calls': 0})

        # Count the actual outbound HTTP calls this request makes: offline- and
        # DB-cached geocodes are free, so a typical trip is one OSRM route call.
        reset_call_count()
        started = time.perf_counter()
        try:
            start = geocode(start_q)
            finish = geocode(finish_q)
            route = get_route(start, finish)
        except ExternalServiceError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        api_calls = get_call_count()

        candidates = _load_candidates(route)
        fuel = plan_fuel_stops(
            candidates,
            total_miles=route.total_miles,
            range_miles=settings.VEHICLE_MAX_RANGE_MILES,
            mpg=settings.VEHICLE_MPG,
            origin_fill_radius=settings.ORIGIN_FILL_RADIUS_MILES,
            min_leg_fraction=settings.MIN_LEG_FRACTION,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000

        refuel_count = sum(1 for s in fuel.stops if not s.candidate.is_origin_fill)
        payload = {
            'start': {'query': start.query, 'name': start.name,
                      'latitude': round(start.latitude, 6), 'longitude': round(start.longitude, 6)},
            'finish': {'query': finish.query, 'name': finish.name,
                       'latitude': round(finish.latitude, 6), 'longitude': round(finish.longitude, 6)},
            'route': {'total_distance_miles': round(route.total_miles, 1), 'provider': 'OSRM'},
            'fuel': {
                'total_cost_usd': round(fuel.total_cost, 2),
                'total_gallons': round(fuel.total_gallons, 2),
                'mpg': settings.VEHICLE_MPG,
                'vehicle_range_miles': settings.VEHICLE_MAX_RANGE_MILES,
                'number_of_refuel_stops': refuel_count,
            },
            'fuel_stops': [
                {
                    'order': i,
                    'name': s.candidate.name,
                    'city': s.candidate.city,
                    'state': s.candidate.state,
                    'latitude': round(s.candidate.latitude, 6),
                    'longitude': round(s.candidate.longitude, 6),
                    'price_per_gallon': round(s.candidate.price, 3),
                    'gallons_purchased': round(s.gallons, 2),
                    'stop_cost_usd': round(s.cost, 2),
                    'mile_marker': round(s.mile, 1),
                    'is_origin_fill': s.candidate.is_origin_fill,
                }
                for i, s in enumerate(fuel.stops, start=1)
            ],
            'map': _geojson(route, start, finish, fuel.stops),
            'external_api_calls': api_calls,
            'processing_time_ms': round(elapsed_ms, 1),
            'warnings': fuel.warnings,
            'cached': False,
        }
        cache.set(cache_key, payload, ROUTE_CACHE_TTL)
        return Response(payload)
