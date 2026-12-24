import csv
import gzip
import itertools
import json
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from planner.models import Place
from planner.services.geo import cell_of

COLUMNS = (
    "kind", "category", "name", "brand", "lat", "lon", "cell", "address", "city", "region", "country",
    "website", "phone", "score", "summary", "image", "wiki", "photo",
)  # fmt: skip


class Command(BaseCommand):
    help = "Replace every place in the database with data/places.csv.gz and data/photo_spots.json"

    def add_arguments(self, parser):
        parser.add_argument("file", nargs="?", type=Path, default=settings.BASE_DIR / "data" / "places.csv.gz")
        parser.add_argument("--photos", type=Path, default=settings.BASE_DIR / "data" / "photo_spots.json")

    def handle(self, *args, file, photos, **options):
        if not file.exists():
            raise CommandError(f"{file} does not exist. Run scripts/build_places.py first.")
        if not photos.exists():
            raise CommandError(f"{photos} does not exist. Run scripts/build_photo_spots.py first.")
        spots = json.loads(photos.read_text(encoding="utf-8"))["spots"]
        csv.field_size_limit(sys.maxsize)
        with gzip.open(file, "rt", newline="", encoding="utf-8") as handle, transaction.atomic():
            rows = (self.row(raw) for raw in itertools.chain(csv.DictReader(handle), spots))
            if connection.vendor == "postgresql":
                self.copy(rows)
            else:
                Place.objects.all().delete()
                Place.objects.bulk_create((Place(**dict(zip(COLUMNS, row))) for row in rows), batch_size=2000)
        self.stdout.write(self.style.SUCCESS(f"{Place.objects.count():,} places loaded"))

    @staticmethod
    def row(raw):
        lat, lon = float(raw["lat"]), float(raw["lon"])
        values = {**raw, "lat": lat, "lon": lon, "score": float(raw["score"]), "cell": cell_of(lat, lon)}
        return tuple(values.get(name, {} if name == "photo" else "") for name in COLUMNS)

    @staticmethod
    def copy(rows):
        table = connection.ops.quote_name(Place._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE {table} RESTART IDENTITY")
            with cursor.copy(f"COPY {table} ({', '.join(COLUMNS)}) FROM STDIN") as copy:
                for *row, photo in rows:
                    copy.write_row((*row, json.dumps(photo)))
            cursor.execute(f"ANALYZE {table}")
