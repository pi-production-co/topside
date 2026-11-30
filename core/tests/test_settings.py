"""Tests: settings.py startup guards."""
# ruff: noqa
from .common import TestCase, _subprocess, _sys, settings


class DebugFailsClosedTests(TestCase):
    def run_settings(self, **env):
        base = {k: v for k, v in __import__("os").environ.items() if k not in ("DJANGO_DEBUG", "RENDER_EXTERNAL_HOSTNAME")}
        code = "import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'\nfrom django.conf import settings as s\nprint(s.DEBUG)"
        return _subprocess.run([_sys.executable, "-c", code], cwd=str(settings.BASE_DIR), env={**base, **env}, capture_output=True, text=True, timeout=60)

    def test_debug_defaults_on_for_a_plain_computer(self):
        out = self.run_settings()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "True")

    def test_debug_can_still_be_turned_off_explicitly(self):
        out = self.run_settings(DJANGO_DEBUG="0", DJANGO_SECRET_KEY="a" * 40)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")

    def test_a_render_deploy_that_forgot_django_debug_fails_to_start(self):
        # Render sets RENDER_EXTERNAL_HOSTNAME itself; if DJANGO_DEBUG was never set on top of that,
        # defaulting to DEBUG=True would quietly ship verbose error pages to the public.
        out = self.run_settings(RENDER_EXTERNAL_HOSTNAME="app.onrender.com")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("DJANGO_DEBUG", out.stderr)

    def test_a_render_deploy_that_set_django_debug_explicitly_is_fine(self):
        out = self.run_settings(RENDER_EXTERNAL_HOSTNAME="app.onrender.com", DJANGO_DEBUG="0", DJANGO_SECRET_KEY="a" * 40)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")
