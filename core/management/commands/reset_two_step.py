"""Emergency reset of one person's two-step sign-in (a lost phone with no recovery codes, and no other owner to do it from Users).

    python manage.py reset_two_step <username>

Run it where the app's database settings are (for example in Render's Shell). It switches that login's two-step off; when two-step is required for their role they are asked to set it
up again the next time they open Topside. Nothing else about the login changes.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from core.models import TwoStep


class Command(BaseCommand):
    help = "Switch off one login's two-step sign-in (a lost phone)."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **opts):
        user = get_user_model().objects.filter(username__iexact=opts["username"]).first()
        if user is None:
            raise CommandError(f"No login named {opts['username']}.")
        n = TwoStep.objects.filter(user=user).delete()[0]
        self.stdout.write(f"Two-step sign-in {'switched off' if n else 'was not on'} for {user.get_username()}.")
