from django.db import models


class GeocodeCache(models.Model):
    """Persistent store of resolved locations.

    Every geocode lookup (fuel stations at load time, and start/finish on the
    request path) is saved here keyed by a normalized query string. Subsequent
    lookups of the same location are served from the database with zero external
    API calls - so we call the free geocoder once per location, ever.
    """

    query = models.CharField(max_length=255, unique=True)
    latitude = models.FloatField()
    longitude = models.FloatField()
    display_name = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'{self.query} -> ({self.latitude}, {self.longitude})'


class FuelStation(models.Model):
    """A retail fuel/truck stop loaded from the assessment price list.

    The source CSV only provides a mailing address (city + state) and a retail
    price. Latitude/longitude are resolved once at load time from a bundled
    offline U.S. city index so that no geocoding API calls are needed on the
    request path.
    """

    opis_id = models.IntegerField(db_index=True, help_text='OPIS Truckstop ID from the source file.')
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=128, db_index=True)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    retail_price = models.DecimalField(
        max_digits=6, decimal_places=3, help_text='Retail price per gallon (USD).'
    )

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['latitude', 'longitude']),
            models.Index(fields=['state', 'city']),
        ]
        ordering = ['retail_price']

    def __str__(self) -> str:
        return f'{self.name} ({self.city}, {self.state}) @ ${self.retail_price}/gal'

    @property
    def is_geocoded(self) -> bool:
        return self.latitude is not None and self.longitude is not None
