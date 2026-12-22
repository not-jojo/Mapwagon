import os

from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create or update database tables. On Vercel this only runs for production builds."

    def handle(self, *args, **options):
        if os.getenv("VERCEL") and os.getenv("VERCEL_ENV") != "production":
            self.stdout.write("Preview build: leaving the database alone")
            return
        call_command("migrate", interactive=False)
        call_command("createcachetable")
