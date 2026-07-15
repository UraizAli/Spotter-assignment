"""Django settings for the fuelroute project."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    'DJANGO_SECRET_KEY',
    'django-insecure-j=ot=+$j_c+xlo8fimh3rt$i@9_z$t5g4&_0b)+m2m)6%(27-z',
)

DEBUG = os.environ.get('DJANGO_DEBUG', 'True').lower() in {'1', 'true', 'yes', 'on'}

ALLOWED_HOSTS = os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'routing',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'fuelroute.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'fuelroute.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

REST_FRAMEWORK = {
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
        'rest_framework.renderers.BrowsableAPIRenderer',
    ],
}

# ---------------------------------------------------------------------------
# Fuel-route configuration
# ---------------------------------------------------------------------------
# Vehicle assumptions from the assignment.
VEHICLE_MAX_RANGE_MILES = float(os.environ.get('VEHICLE_MAX_RANGE_MILES', 500))
VEHICLE_MPG = float(os.environ.get('VEHICLE_MPG', 10))

# A station within this many miles of the route counts as "along the route".
ROUTE_CORRIDOR_MILES = float(os.environ.get('ROUTE_CORRIDOR_MILES', 5))

# The departure top-up is priced at the cheapest station within this many miles
# of the start; each mandatory refuel should advance at least MIN_LEG_FRACTION
# of a tank so the vehicle actually uses its range.
ORIGIN_FILL_RADIUS_MILES = float(os.environ.get('ORIGIN_FILL_RADIUS_MILES', 50))
MIN_LEG_FRACTION = float(os.environ.get('MIN_LEG_FRACTION', 0.5))

# Free third-party services.
#   * Routing: OSRM public demo server (keyless, one call per request).
#   * Geocoding: a provider chain so we never depend on (or hammer) a single
#     service - Nominatim (reliable, keyless) first, then Photon, then an
#     optional free-tier keyed provider (Geoapify) for extra speed/reliability.
OSRM_BASE_URL = os.environ.get('OSRM_BASE_URL', 'https://router.project-osrm.org')
NOMINATIM_BASE_URL = os.environ.get('NOMINATIM_BASE_URL', 'https://nominatim.openstreetmap.org')
PHOTON_BASE_URL = os.environ.get('PHOTON_BASE_URL', 'https://photon.komoot.io')
# Optional: set GEOAPIFY_API_KEY (free tier) to add a fast, reliable provider.
GEOAPIFY_API_KEY = os.environ.get('GEOAPIFY_API_KEY', '')
GEOAPIFY_BASE_URL = os.environ.get('GEOAPIFY_BASE_URL', 'https://api.geoapify.com')

GEOCODER_USER_AGENT = os.environ.get('GEOCODER_USER_AGENT', 'fuelroute-assignment/1.0')
HTTP_TIMEOUT_SECONDS = float(os.environ.get('HTTP_TIMEOUT_SECONDS', 15))
