"""Tests: the shared Claude client (core/claude.py), used by the help button, the writing helper, call summaries and marketing captions."""
# ruff: noqa
import os
import urllib.error
from unittest import mock

from django.test import SimpleTestCase

from .. import claude


class Base(SimpleTestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"})
        self.env.start()
        self.addCleanup(self.env.stop)


class Configured(Base):
    def test_configured_needs_a_key(self):
        self.assertTrue(claude.configured())
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertFalse(claude.configured())

    def test_model_defaults_and_can_be_overridden(self):
        self.assertEqual(claude.model(), claude.DEFAULT_MODEL)
        with mock.patch.dict(os.environ, {"ASSISTANT_MODEL": "claude-opus-5-5"}):
            self.assertEqual(claude.model(), "claude-opus-5-5")


class Call(Base):
    def test_no_key_refuses_before_any_request(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            with self.assertRaises(claude.ClaudeError):
                claude.call("system", [{"role": "user", "content": "hi"}])

    def test_success_joins_text_blocks(self):
        with mock.patch.object(claude, "_request", return_value={"content": [{"type": "text", "text": "Hi "}, {"type": "text", "text": "there"}]}) as m:
            self.assertEqual(claude.call("system", [{"role": "user", "content": "hi"}], max_tokens=123), "Hi there")
            payload = m.call_args[0][0]
            self.assertEqual(payload["system"], "system")
            self.assertEqual(payload["messages"], [{"role": "user", "content": "hi"}])
            self.assertEqual(payload["max_tokens"], 123)
            self.assertEqual(payload["model"], claude.DEFAULT_MODEL)

    def test_bad_key_does_not_say_retry(self):
        with mock.patch.object(claude, "_request", side_effect=urllib.error.HTTPError("u", 401, "no", {}, None)):
            try:
                claude.call("s", [{"role": "user", "content": "hi"}])
                self.fail("should have raised")
            except claude.ClaudeError as exc:
                self.assertFalse(exc.retry)
                self.assertIn("key", str(exc))

    def test_busy_says_retry(self):
        with mock.patch.object(claude, "_request", side_effect=urllib.error.HTTPError("u", 429, "busy", {}, None)):
            with self.assertRaises(claude.ClaudeError) as ctx:
                claude.call("s", [{"role": "user", "content": "hi"}])
            self.assertTrue(ctx.exception.retry)

    def test_network_trouble_says_retry(self):
        with mock.patch.object(claude, "_request", side_effect=urllib.error.URLError("down")):
            with self.assertRaises(claude.ClaudeError) as ctx:
                claude.call("s", [{"role": "user", "content": "hi"}])
            self.assertTrue(ctx.exception.retry)

    def test_key_itself_never_leaks_into_the_error(self):
        with mock.patch.object(claude, "_request", side_effect=urllib.error.URLError("sk-ant-test leaked")):
            with self.assertRaises(claude.ClaudeError) as ctx:
                claude.call("s", [{"role": "user", "content": "hi"}])
            self.assertNotIn("sk-ant-test", ctx.exception.detail)
