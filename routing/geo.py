"""Local geometry helpers: distances and matching stations to a route.

Pure NumPy computation - no external calls - so this stays fast on the request
path even with thousands of candidate stations.
"""
from __future__ import annotations

from typing import NamedTuple

import numpy as np

EARTH_RADIUS_MILES = 3958.7613


def haversine_miles_vec(lat: np.ndarray, lon: np.ndarray, lat0: float, lon0: float) -> np.ndarray:
    """Distance in miles from many points to a single point."""
    lat_r = np.radians(lat)
    lon_r = np.radians(lon)
    lat0_r, lon0_r = np.radians(lat0), np.radians(lon0)
    dlat = lat_r - lat0_r
    dlon = lon_r - lon0_r
    a = np.sin(dlat / 2) ** 2 + np.cos(lat_r) * np.cos(lat0_r) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))


def cumulative_route_miles(coords: np.ndarray) -> np.ndarray:
    """Cumulative distance (miles) at each vertex of the route polyline."""
    if len(coords) < 2:
        return np.zeros(len(coords))
    lat = np.radians(coords[:, 0])
    lon = np.radians(coords[:, 1])
    dlat = np.diff(lat)
    dlon = np.diff(lon)
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(dlon / 2) ** 2
    seg = 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))
    return np.concatenate([[0.0], np.cumsum(seg)])


class StationMatch(NamedTuple):
    index: int                 # index into the input station arrays
    distance_off_route: float  # miles from the route polyline
    mile_marker: float         # miles from the route start


def _decimate_by_distance(cum_miles: np.ndarray, resolution_miles: float) -> np.ndarray:
    """Indices of route vertices spaced ~``resolution_miles`` apart (endpoints kept).

    A full cross-country OSRM geometry has tens of thousands of vertices spaced a
    fraction of a mile apart. For corridor matching (tolerance measured in miles)
    that resolution is wasteful, so we thin the polyline to roughly one vertex per
    ``resolution_miles`` before the distance search - a big speed-up with no
    meaningful loss of accuracy.
    """
    n = len(cum_miles)
    if n <= 2 or resolution_miles <= 0:
        return np.arange(n)
    buckets = np.floor(cum_miles / resolution_miles).astype(np.int64)
    keep = np.ones(n, dtype=bool)
    keep[1:] = buckets[1:] != buckets[:-1]
    keep[0] = keep[-1] = True
    return np.flatnonzero(keep)


def match_stations_to_route(
    station_lat: np.ndarray,
    station_lon: np.ndarray,
    route_coords: np.ndarray,
    corridor_miles: float,
    resolution_miles: float = 1.0,
    chunk_size: int = 2048,
) -> list[StationMatch]:
    """Keep stations within ``corridor_miles`` of the route and locate them along it.

    For each station we find the nearest (thinned) route vertex; the distance to
    it is the off-route distance and its cumulative mileage is the mile-marker.
    The distance search is fully vectorized in station-chunks (bounded memory),
    so it scales to a cross-country route with thousands of candidate stations.
    """
    if len(route_coords) == 0 or len(station_lat) == 0:
        return []

    cum_miles = cumulative_route_miles(route_coords)
    keep = _decimate_by_distance(cum_miles, resolution_miles)
    rlat = np.radians(route_coords[keep, 0])
    rlon = np.radians(route_coords[keep, 1])
    rmiles = cum_miles[keep]
    cos_rlat = np.cos(rlat)

    slat = np.radians(np.asarray(station_lat, dtype=float))
    slon = np.radians(np.asarray(station_lon, dtype=float))
    cos_slat = np.cos(slat)

    matches: list[StationMatch] = []
    for start in range(0, len(slat), chunk_size):
        end = min(start + chunk_size, len(slat))
        dlat = rlat[None, :] - slat[start:end, None]
        dlon = rlon[None, :] - slon[start:end, None]
        a = np.sin(dlat / 2) ** 2 + cos_slat[start:end, None] * cos_rlat[None, :] * np.sin(dlon / 2) ** 2
        dists = 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))  # (chunk, V)

        nearest = np.argmin(dists, axis=1)
        rows = np.arange(end - start)
        off_route = dists[rows, nearest]
        within = np.flatnonzero(off_route <= corridor_miles)
        for j in within:
            matches.append(StationMatch(start + int(j), float(off_route[j]), float(rmiles[nearest[j]])))
    return matches
