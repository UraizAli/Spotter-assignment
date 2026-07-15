"""Load the fuel-price CSV and resolve each station's coordinates once.

    python manage.py load_fuel_prices fuel-prices-for-be-assessment.csv

The source file only has city/state, so coordinates are resolved by
deduplicating to unique ``City, State`` locations and looking them up in a
bundled offline U.S. city index (``routing/data/us_cities.csv``). This means the
load is instant, deterministic and needs no network - it never gets
rate-limited. Any location missing from the offline index (e.g. a non-U.S. city
in the source file) can optionally fall back to a free public geocoder, which is
polite/rate-limited and may be throttled; those failures are reported and the
station is simply stored without coordinates.

Results persist in the ``GeocodeCache`` table, so each unique location is
resolved at most once ever and the request path never geocodes stations. The
step is resumable: progress is saved as it goes, so re-running continues where
it left off.
"""
from __future__ import annotations

import csv
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.citylookup import offline_lookup
from routing.external import lookup, normalize_query
from routing.models import FuelStation, GeocodeCache

COLUMN_ALIASES = {
    'opis_id': ['opis truckstop id', 'opis id', 'truckstop id', 'id'],
    'name': ['truckstop name', 'name', 'station name'],
    'address': ['address', 'street', 'street address'],
    'city': ['city'],
    'state': ['state', 'st'],
    'rack_id': ['rack id', 'rackid'],
    'retail_price': ['retail price', 'price', 'retail'],
}


def _column_map(fieldnames: list[str]) -> dict[str, str]:
    normalized = {name: name.strip().lower() for name in fieldnames}
    resolved: dict[str, str] = {}
    for field, aliases in COLUMN_ALIASES.items():
        for original, low in normalized.items():
            if low in aliases:
                resolved[field] = original
                break
    return resolved


class Command(BaseCommand):
    help = 'Load fuel stations from the assessment CSV and geocode them once via a free API.'

    def add_arguments(self, parser):
        parser.add_argument('csv_path', type=str)
        parser.add_argument(
            '--network-fallback', action='store_true',
            help='For locations missing from the offline index, try a public '
                 'geocoder (polite/rate-limited; may be throttled).',
        )
        parser.add_argument('--min-interval', type=float, default=1.1,
                            help='Min seconds between network-fallback calls (politeness).')

    def handle(self, *args, **options):
        csv_path = Path(options['csv_path']).expanduser()
        if not csv_path.exists():
            raise CommandError(f'File not found: {csv_path}')

        records, skipped_price = self._read_records(csv_path)

        # Map each station to a geocode query + cache key.
        for r in records:
            r['query'] = f"{r['city']}, {r['state']}, USA"
            r['key'] = normalize_query(r['query'])

        # Resolve the unique, not-yet-cached locations (resumable).
        have = set(GeocodeCache.objects.values_list('query', flat=True))
        unique = {}
        for r in records:
            unique.setdefault(r['key'], r['query'])
        missing = {k: q for k, q in unique.items() if k not in have}

        self.stdout.write(
            f'{len(records):,} stations, {len(unique):,} unique locations '
            f'({len(missing):,} to resolve, {len(unique) - len(missing):,} already cached).'
        )
        self.stdout.flush()

        still_missing = missing
        if missing:
            still_missing = self._resolve_offline(missing)

        if still_missing and options['network_fallback']:
            self._geocode_network(still_missing, options['min_interval'])
        elif still_missing:
            self.stdout.write(self.style.WARNING(
                f'{len(still_missing):,} locations are not in the offline U.S. city '
                'index (typically non-U.S. cities in the source file). Re-run with '
                '--network-fallback to try a public geocoder for these; otherwise '
                'those stations are stored without coordinates and skipped in routing.'
            ))

        # Build the final coordinate lookup from the cache and create stations.
        # GeocodeCache is keyed by the normalized query, matching the request path.
        coords = {row['query']: (row['latitude'], row['longitude'])
                  for row in GeocodeCache.objects.values('query', 'latitude', 'longitude')}

        stations = []
        geocoded = 0
        for r in records:
            latlon = coords.get(r['key'])
            if latlon:
                geocoded += 1
            stations.append(FuelStation(
                opis_id=r['opis_id'], name=r['name'], address=r['address'],
                city=r['city'], state=r['state'], rack_id=r['rack_id'], retail_price=r['price'],
                latitude=latlon[0] if latlon else None,
                longitude=latlon[1] if latlon else None,
            ))

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=2000)

        self.stdout.write(self.style.SUCCESS(
            f'Loaded {len(stations):,} stations '
            f'({geocoded:,} geocoded, {len(stations) - geocoded:,} without coordinates, '
            f'{skipped_price:,} skipped for bad price).'
        ))

    def _read_records(self, csv_path: Path):
        with csv_path.open(newline='', encoding='utf-8-sig') as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                raise CommandError('CSV has no header row.')
            cols = _column_map(reader.fieldnames)
            for required in ('name', 'city', 'state', 'retail_price'):
                if required not in cols:
                    raise CommandError(f'Missing "{required}" column. Headers: {reader.fieldnames}')
            rows = list(reader)

        seen_ids: set[str] = set()
        records = []
        skipped_price = 0
        for row in rows:
            opis = (row.get(cols['opis_id']) or '').strip() if 'opis_id' in cols else ''
            if opis and opis in seen_ids:
                continue
            if opis:
                seen_ids.add(opis)
            raw_price = (row.get(cols['retail_price']) or '').strip().replace('$', '')
            try:
                price = Decimal(raw_price)
            except (InvalidOperation, ValueError):
                skipped_price += 1
                continue
            records.append({
                'opis_id': int(float(opis)) if opis else 0,
                'name': (row.get(cols['name']) or '').strip(),
                'address': (row.get(cols['address']) or '').strip() if 'address' in cols else '',
                'city': (row.get(cols['city']) or '').strip(),
                'state': (row.get(cols['state']) or '').strip()[:2].upper(),
                'rack_id': self._int(row, cols, 'rack_id'),
                'price': price,
            })
        return records, skipped_price

    def _resolve_offline(self, missing: dict[str, str]) -> dict[str, str]:
        """Resolve locations from the bundled offline index; persist the hits.

        Returns the sub-dict that the offline index could not resolve, so the
        caller can decide whether to try the network for them.
        """
        resolved, unresolved = [], {}
        for key, query in missing.items():
            hit = offline_lookup(query)
            if hit is None:
                unresolved[key] = query
                continue
            lat, lon, name = hit
            resolved.append(GeocodeCache(query=key, latitude=lat, longitude=lon, display_name=name))

        if resolved:
            GeocodeCache.objects.bulk_create(resolved, batch_size=1000, ignore_conflicts=True)
        self.stdout.write(self.style.SUCCESS(
            f'Resolved {len(resolved):,} locations from the offline U.S. city index '
            f'({len(unresolved):,} not found offline).'
        ))
        return unresolved

    def _geocode_network(self, missing: dict[str, str], min_interval: float):
        """Optional, polite network fallback for locations missing from the index.

        Runs single-threaded at <= 1 request / ``min_interval`` seconds to respect
        public geocoder usage policies. If the service rate-limits us (HTTP 429),
        lookups return nothing and we report it; the run is resumable, so re-running
        continues from where it stopped.
        """
        session = requests.Session()
        session.headers.update({'User-Agent': settings.GEOCODER_USER_AGENT})
        total, done, found, buffer, last = len(missing), 0, 0, [], 0.0
        self.stdout.write(f'Network fallback for {total:,} locations (<= 1 call / {min_interval:g}s)...')
        for key, query in missing.items():
            wait = min_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            result = lookup(query, session)
            done += 1
            if result is not None:
                lat, lon, name = result
                buffer.append(GeocodeCache(query=key, latitude=lat, longitude=lon, display_name=name))
                found += 1
            if len(buffer) >= 50:
                GeocodeCache.objects.bulk_create(buffer, ignore_conflicts=True)
                buffer.clear()
            if done % 50 == 0:
                self.stdout.write(f'  geocoded {done:,}/{total:,} ({found:,} resolved)')
                self.stdout.flush()
        if buffer:
            GeocodeCache.objects.bulk_create(buffer, ignore_conflicts=True)
        if found < total:
            self.stdout.write(self.style.WARNING(
                f'Network fallback resolved {found:,}/{total:,}. Unresolved locations '
                'may be non-U.S. or the public geocoder may have rate-limited us '
                '(HTTP 429). Re-run to resume; those stations are stored without '
                'coordinates and skipped in routing.'
            ))

    @staticmethod
    def _int(row, cols, field):
        if field not in cols:
            return None
        raw = (row.get(cols[field]) or '').strip()
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return None
