"""Calls to the free, keyless third-party services.

Geocoding : Photon (https://photon.komoot.io) - OpenStreetMap based.
Routing   : OSRM public server (https://router.project-osrm.org).

On a request we make at most three calls: geocode(start), geocode(finish) and
one route call. Station coordinates are geocoded once at import time (see the
``load_fuel_prices`` command), never on the request path.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings

from .citylookup import offline_lookup
from .models import GeocodeCache

METERS_PER_MILE = 1609.344

# Per-thread counter of *actual* outbound HTTP requests to third-party services,
# so a request can report exactly how many external calls it made. Offline and
# DB-cached resolutions never touch the network and so are never counted.
_calls = threading.local()


def reset_call_count() -> None:
    _calls.n = 0


def get_call_count() -> int:
    return getattr(_calls, 'n', 0)


def _count_call() -> None:
    _calls.n = getattr(_calls, 'n', 0) + 1


def normalize_query(query: str) -> str:
    """Canonical cache key for a location string."""
    return re.sub(r'\s+', ' ', (query or '').strip().lower())


class ExternalServiceError(Exception):
    """Raised when a provider fails or a location/route can't be resolved."""


@dataclass
class Location:
    query: str
    name: str
    latitude: float
    longitude: float


@dataclass
class Route:
    coordinates: np.ndarray   # (N, 2) array of [lat, lon]
    total_miles: float


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({'User-Agent': settings.GEOCODER_USER_AGENT})
    return s


# --- Individual geocoding providers. Each returns (lat, lon, name) or None. ---

def nominatim_lookup(query: str, session: requests.Session | None = None) -> tuple[float, float, str] | None:
    session = session or _session()
    _count_call()
    try:
        resp = session.get(
            f'{settings.NOMINATIM_BASE_URL}/search',
            params={'q': query, 'format': 'jsonv2', 'countrycodes': 'us', 'limit': 1},
            timeout=settings.HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        results = resp.json()
    except (requests.RequestException, ValueError):
        return None
    if not results:
        return None
    top = results[0]
    return float(top['lat']), float(top['lon']), top.get('display_name', query)


def photon_lookup(query: str, session: requests.Session | None = None) -> tuple[float, float, str] | None:
    session = session or _session()
    _count_call()
    try:
        resp = session.get(
            f'{settings.PHOTON_BASE_URL}/api/',
            params={'q': query, 'limit': 5, 'lang': 'en'},
            timeout=settings.HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        features = resp.json().get('features', [])
    except (requests.RequestException, ValueError):
        return None
    chosen = next((f for f in features if f.get('properties', {}).get('countrycode') == 'US'), None)
    chosen = chosen or (features[0] if features else None)
    if chosen is None:
        return None
    lon, lat = chosen['geometry']['coordinates']
    props = chosen.get('properties', {})
    name = ', '.join(p for p in (props.get('name'), props.get('state'), props.get('countrycode')) if p)
    return float(lat), float(lon), name or query


def geoapify_lookup(query: str, session: requests.Session | None = None) -> tuple[float, float, str] | None:
    if not settings.GEOAPIFY_API_KEY:
        return None
    session = session or _session()
    _count_call()
    try:
        resp = session.get(
            f'{settings.GEOAPIFY_BASE_URL}/v1/geocode/search',
            params={'text': query, 'filter': 'countrycode:us', 'limit': 1,
                    'apiKey': settings.GEOAPIFY_API_KEY},
            timeout=settings.HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        features = resp.json().get('features', [])
    except (requests.RequestException, ValueError):
        return None
    if not features:
        return None
    lon, lat = features[0]['geometry']['coordinates']
    name = features[0].get('properties', {}).get('formatted', query)
    return float(lat), float(lon), name


# Provider chain: try each in order until one resolves the location. The offline
# U.S. city index goes first, so a "City, State" resolves with zero network
# calls; free-form queries (e.g. a full street address) fall through to the
# network providers.
PROVIDER_CHAIN = (offline_lookup, geoapify_lookup, nominatim_lookup, photon_lookup)


def lookup(query: str, session: requests.Session | None = None) -> tuple[float, float, str] | None:
    """Resolve a location via the provider chain (no caching, no DB)."""
    query = (query or '').strip()
    if not query:
        return None
    session = session or _session()
    for provider in PROVIDER_CHAIN:
        result = provider(query, session)
        if result is not None:
            return result
    return None


def geocode(query: str, session: requests.Session | None = None) -> Location:
    """Resolve a U.S. location, database cache first.

    Cache hit -> 0 external calls. Cache miss -> one call to the first provider
    that answers, then the result is stored so it is never fetched again.
    """
    query = (query or '').strip()
    if not query:
        raise ExternalServiceError('Empty location provided.')

    key = normalize_query(query)
    cached = GeocodeCache.objects.filter(query=key).first()
    if cached is not None:
        return Location(query=query, name=cached.display_name or query,
                        latitude=cached.latitude, longitude=cached.longitude)

    result = lookup(query, session)
    if result is None:
        raise ExternalServiceError(f'Could not find a location for {query!r}.')
    lat, lon, name = result
    GeocodeCache.objects.update_or_create(
        query=key, defaults={'latitude': lat, 'longitude': lon, 'display_name': name}
    )
    return Location(query=query, name=name, latitude=lat, longitude=lon)


def get_route(start: Location, finish: Location, session: requests.Session | None = None) -> Route:
    """Fetch a driving route between two locations with a single OSRM call."""
    session = session or _session()
    url = (
        f'{settings.OSRM_BASE_URL}/route/v1/driving/'
        f'{start.longitude},{start.latitude};{finish.longitude},{finish.latitude}'
    )
    _count_call()
    try:
        resp = session.get(
            url,
            params={'overview': 'full', 'geometries': 'geojson', 'alternatives': 'false', 'steps': 'false'},
            timeout=settings.HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as exc:
        raise ExternalServiceError(f'Routing failed: {exc}') from exc

    routes = payload.get('routes') or []
    if not routes:
        raise ExternalServiceError('No drivable route found between the requested locations.')

    best = routes[0]
    lonlat = np.asarray(best['geometry']['coordinates'], dtype=float)  # [lon, lat]
    coords = lonlat[:, ::-1]  # -> [lat, lon]
    return Route(coordinates=coords, total_miles=best['distance'] / METERS_PER_MILE)
