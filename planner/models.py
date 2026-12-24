import secrets

from django.db import models
from django.urls import reverse


def new_slug():
    return secrets.token_urlsafe(9)


class Place(models.Model):
    """Somewhere worth stopping. Loaded in bulk by `manage.py load_places`."""

    class Kind(models.TextChoices):
        SIGHT = "sight", "Sight"
        STAY = "stay", "Place to stay"
        FUEL = "fuel", "Gas station"
        EV = "ev", "EV charger"

    kind = models.CharField(max_length=5, choices=Kind)
    category = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    brand = models.CharField(max_length=60, blank=True)
    lat = models.FloatField()
    lon = models.FloatField()
    cell = models.IntegerField(editable=False, help_text="0.1 degree grid square, used to search along a road")
    address = models.CharField(max_length=140, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.CharField(max_length=10, blank=True)
    country = models.CharField(max_length=2, blank=True)
    website = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=24, blank=True)
    score = models.FloatField(default=0, help_text="0 to 1: how well known or how certain this place is")
    summary = models.CharField(max_length=200, blank=True)
    image = models.CharField(max_length=240, blank=True, help_text="Wikimedia Commons file name")
    wiki = models.CharField(max_length=240, blank=True, help_text="English Wikipedia page name")
    photo = models.JSONField(default=dict, blank=True, help_text="Tips and photo credit. Only for photo spots.")

    class Meta:
        indexes = [models.Index(fields=["kind", "cell"], name="place_kind_cell")]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        from .services.geo import cell_of

        self.cell = cell_of(self.lat, self.lon)
        super().save(*args, **kwargs)


class Hits(models.Model):
    """How often one visitor used something in one stretch of time. See security.hit."""

    bucket = models.CharField(max_length=80, primary_key=True)
    uses = models.PositiveIntegerField(default=0)
    ends = models.BigIntegerField(db_index=True, help_text="Unix time after which this row can go")


class Trip(models.Model):
    slug = models.CharField(max_length=20, unique=True, default=new_slug, editable=False)
    owner = models.CharField(max_length=40, db_index=True, editable=False)
    title = models.CharField(max_length=160)
    start_date = models.DateField()
    days = models.PositiveSmallIntegerField(default=1)
    distance_m = models.PositiveIntegerField(default=0)
    duration_s = models.PositiveIntegerField(default=0)
    prefs = models.JSONField(default=dict)
    route = models.JSONField(default=dict)
    plan = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("trip", args=[self.slug])
