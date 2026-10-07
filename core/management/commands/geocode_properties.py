import time

from django.core.management.base import BaseCommand
from django.db.models import Q

from core.geocoding import geocode_property
from core.models import Property


class Command(BaseCommand):
    help = "Find latitude/longitude for properties that don't have them yet (for aerial views)."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Redo every property, even ones that already have coordinates.")

    def handle(self, *args, **opts):
        qs = Property.objects.all() if opts["all"] else Property.objects.filter(Q(latitude__isnull=True) | Q(longitude__isnull=True))
        total = qs.count()
        if not total:
            self.stdout.write("Every property already has coordinates.")
            return
        found = 0
        missed = []
        for prop in qs:
            if geocode_property(prop):
                found += 1
            else:
                missed.append(prop)
            time.sleep(0.2)  # be polite to the free service
        self.stdout.write(self.style.SUCCESS(f"Located {found} of {total} properties."))
        for prop in missed:
            self.stdout.write(self.style.WARNING(f"  Could not find: {prop.address}, {prop.city} {prop.state} (property #{prop.pk})"))
