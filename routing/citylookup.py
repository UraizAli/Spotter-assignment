"""Offline U.S. city -> coordinate index.

The assessment price list only gives each station a ``City, State`` (no
coordinates), and the start/finish are typically given the same way. Rather than
calling a public geocoder thousands of times at load (which is slow and gets
rate-limited), we resolve ``City, State`` locally from a bundled index of ~30k
U.S. cities.

This makes station geocoding:
  * instant (no network),
  * rate-limit free and deterministic,
  * fully restart-safe.

The index is loaded once, lazily, and cached in-process. ``offline_lookup`` has
the same ``(query, session) -> (lat, lon, name) | None`` shape as the network
providers, so it can be the first link in the geocoding provider chain: a
``City, State`` resolves offline (0 calls), and anything it can't parse (e.g. a
full street address) falls through to the network providers.
"""
from __future__ import annotations

import csv
import re
import threading
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'data' / 'us_cities.csv'

# Full state/territory name -> USPS code, so "Chicago, Illinois" also resolves.
STATE_NAME_TO_CODE = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'district of columbia': 'DC', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI',
    'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY',
    'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC',
    'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT',
    'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV',
    'wisconsin': 'WI', 'wyoming': 'WY', 'puerto rico': 'PR',
}
STATE_CODES = set(STATE_NAME_TO_CODE.values())

# Tokens that just mean "United States" and can be dropped from a query tail.
_COUNTRY_TOKENS = {'usa', 'us', 'u.s.', 'u.s.a.', 'united states', 'united states of america'}

_index: dict[tuple[str, str], tuple[float, float]] | None = None
_lock = threading.Lock()


def _norm(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').strip().lower())


def _load_index() -> dict[tuple[str, str], tuple[float, float]]:
    """Load (city, state) -> (lat, lon) from the bundled CSV, once."""
    global _index
    if _index is not None:
        return _index
    with _lock:
        if _index is not None:
            return _index
        index: dict[tuple[str, str], tuple[float, float]] = {}
        if DATA_FILE.exists():
            with DATA_FILE.open(newline='', encoding='utf-8') as fh:
                for row in csv.DictReader(fh):
                    try:
                        key = (_norm(row['city']), row['state'].strip().upper())
                        index.setdefault(key, (float(row['latitude']), float(row['longitude'])))
                    except (KeyError, ValueError):
                        continue
        _index = index
        return _index


def _state_to_code(token: str) -> str | None:
    token = token.strip()
    if len(token) == 2 and token.upper() in STATE_CODES:
        return token.upper()
    return STATE_NAME_TO_CODE.get(_norm(token))


def resolve(city: str, state: str) -> tuple[float, float] | None:
    """Look up coordinates for an explicit city + state (code or full name)."""
    code = _state_to_code(state)
    if not code:
        return None
    return _load_index().get((_norm(city), code))


def offline_lookup(query: str, session=None) -> tuple[float, float, str] | None:
    """Provider-chain entry: resolve a ``City, State[, USA]`` query offline.

    ``session`` is accepted (and ignored) so this matches the network providers'
    signature. Returns ``None`` for anything that isn't a recognizable
    city/state pair, so the caller can fall back to a network geocoder.
    """
    parts = [p.strip() for p in (query or '').split(',') if p.strip()]
    if parts and _norm(parts[-1]) in _COUNTRY_TOKENS:
        parts = parts[:-1]
    if len(parts) < 2:
        return None
    city, state = parts[0], parts[1]
    coords = resolve(city, state)
    if coords is None:
        return None
    lat, lon = coords
    code = _state_to_code(state)
    return lat, lon, f'{parts[0]}, {code}, US'
