# Fuel-Optimized Route API

A Django REST Framework API that, given a **start** and **finish** within the USA,
returns:

1. a **map of the route** (as GeoJSON),
2. the **cost-effective fuel stops** along it for a vehicle with a **500-mile max
   range** (multiple stops for longer trips), and
3. the **total fuel cost**, assuming **10 miles per gallon**, using the provided
   fuel-price list.

There is a **single endpoint**: `GET /api/route/`.

---

## Free APIs used

- **Routing / map:** [OSRM](https://project-osrm.org/) public server (keyless) —
  **one** call per request returns the route geometry and distance.
- **Geocoding:** a **bundled offline U.S. city index**
  (`routing/data/us_cities.csv`, ~30k cities) resolves any `City, State` with no
  network call at all. A free public geocoder (Nominatim, keyless) is only a
  fallback for free-form queries the offline index can't parse (e.g. a full
  street address).

### Call the API once, store it, reuse it

Third-party calls are minimised — a typical request makes exactly **one**
external call (the OSRM route):

- **Fuel stations** are resolved **once** at load time from the offline city
  index (instant, no network, no rate limits) and stored in the database. They
  are never geocoded again, and never on the request path.
- **Start/finish** given as `City, State` resolve from the same offline index
  (**0 calls**). Only a free-form address that the index can't parse costs one
  geocoder call, and it is cached (`GeocodeCache`) so every later request for it
  is free.
- **Whole routes** are cached by (start, finish): an identical trip is returned
  instantly with **0 external calls**.

So a request makes **1** external call in the common case (route only), **0**
for a repeated trip, and at most 3 (two address geocodes + one route) if both
endpoints are un-cached free-form addresses. The response reports the exact
number of outbound calls it made in `external_api_calls`.

---

## Setup

```bash
python3.11 -m venv venv           # Python 3.10+ (Django 5.2 requirement)
source venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py load_fuel_prices fuel-prices-for-be-assessment.csv
python manage.py runserver
```

`load_fuel_prices` reads the CSV, **deduplicates** stations to unique
`City, State` locations and resolves their coordinates from the bundled offline
U.S. city index — so the load is **instant** (~2 s for the full file),
deterministic, needs no network, and is never rate-limited. Coordinates are
cached in the `GeocodeCache` table, so the step is **resumable**: re-running
continues from where it left off and the request path never geocodes stations.

For the provided file this resolves **~98%** of stations; the ~2% left without
coordinates are almost entirely **non-U.S. (Canadian) cities** in the source
data, which are out of scope for a USA route and are simply skipped in routing.

### Geocoding a location outside the offline index

If you want to also resolve those few missing (or non-U.S.) locations, re-run
with a network fallback:

```bash
python manage.py load_fuel_prices fuel-prices-for-be-assessment.csv --network-fallback
```

**Limitation:** this fallback calls a free public geocoder and is deliberately
throttled to ≤ 1 request/second to respect usage policies. Public geocoders
(Nominatim/Photon) can still **rate-limit (HTTP 429)** or be unreachable; when
that happens those lookups return nothing, the affected stations are stored
without coordinates, and the run can simply be re-run to resume. This is why the
default path avoids the network entirely.

---

## Usage

```bash
curl "http://127.0.0.1:8000/api/route/?start=Chicago,%20IL&finish=Houston,%20TX"
```

Response (trimmed):

```jsonc
{
  "start":  { "query": "Chicago, IL", "name": "Chicago, Illinois, US", "latitude": 41.88, "longitude": -87.62 },
  "finish": { "query": "Houston, TX", "name": "Houston, Texas, US",    "latitude": 29.76, "longitude": -95.36 },
  "route":  { "total_distance_miles": 1084.6, "provider": "OSRM" },
  "fuel": {
    "total_cost_usd": 341.20,
    "total_gallons": 108.5,
    "mpg": 10.0,
    "vehicle_range_miles": 500.0,
    "number_of_refuel_stops": 2
  },
  "fuel_stops": [
    { "order": 1, "name": "Origin fill-up near ...", "price_per_gallon": 3.12, "gallons_purchased": 48.2, "stop_cost_usd": 150.4, "mile_marker": 0.0, "is_origin_fill": true },
    { "order": 2, "name": "PILOT TRAVEL CENTER ...", "city": "...", "state": "AR", "price_per_gallon": 2.98, "gallons_purchased": 45.0, "stop_cost_usd": 134.1, "mile_marker": 470.3, "is_origin_fill": false }
  ],
  "map": { "type": "FeatureCollection", "features": [ /* route LineString + stop/start/finish Points */ ] },
  "external_api_calls": 1,
  "processing_time_ms": 180.4,
  "warnings": []
}
```

The `map` field is a GeoJSON `FeatureCollection` (the route as a `LineString`
plus the start, finish and fuel stops as `Point`s). It can be rendered as-is by
any map library — e.g. **MapLibre GL JS**, Leaflet, Mapbox, or geojson.io — so a
front-end map can be added later without any API change. (A front-end is
intentionally out of scope here; the deliverable is the JSON/GeoJSON API.)

You can also `POST` a JSON body: `{"start": "...", "finish": "..."}`.

---

## How fuel stops & cost are computed

Assumptions (configurable via env vars): range **R = 500 mi**, **10 mpg** → a
full tank is 50 gallons.

1. **Corridor match** — stations within `ROUTE_CORRIDOR_MILES` (5 mi) of the
   route are projected onto it to get a mile-marker (vectorised with NumPy;
   pre-filtered to the route's bounding box for speed).
2. **Range-driven stops** — the vehicle starts with a full tank and only refuels
   when the remaining distance exceeds its range. At each refuel it picks the
   **cheapest reachable station**, preferring the far part of the tank so the
   range is actually used. Every leg between stops is `≤ 500 mi`.
3. **Cost** — fuel for the leg up to each stop is priced at that stop; the first
   leg is priced at the cheapest station near the start. Total gallons therefore
   equal the trip's consumption (`distance / 10`), and `total_cost_usd` is the
   sum of `gallons × price`.

---

## Project layout

```
fuelroute/            # Django project (settings, urls)
routing/
  models.py           # FuelStation + GeocodeCache (our persistent store)
  citylookup.py       # offline City,State -> lat/lon index
  data/us_cities.csv  # bundled ~30k U.S. city coordinates
  external.py         # offline + network geocoding, OSRM routing, call counting
  geo.py              # haversine + route-corridor matching (NumPy, vectorized)
  optimizer.py        # fuel-stop selection + total cost
  serializers.py      # request validation
  views.py            # the /api/route/ endpoint
  urls.py
  management/commands/load_fuel_prices.py
manage.py
requirements.txt
```

## Tests

```bash
python manage.py test routing
```
