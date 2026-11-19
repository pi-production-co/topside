"""Tests: the help button that helps people find pages (core/assistant.py)."""
# ruff: noqa
import json
import os
from unittest import mock

from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from .. import assistant
from ..models import ChangeLog
from .common import DashboardBase


class Base(DashboardBase):
    def setUp(self):
        super().setUp()
        assistant._hits.clear()
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key", "CRM_ASSISTANT": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        assistant._hits.clear()
        super().tearDown()

    def request_for(self, user):
        r = RequestFactory().get("/")
        r.user = user
        return r

    def ask(self, question="where do I send a purchase order", reply='{"answer": "Open Purchase orders.", "pages": ["p1"]}', history=None, client=None):
        seen = {}

        def fake(system, messages):
            seen["system"], seen["messages"] = system, messages
            return reply
        with mock.patch.object(assistant, "call_model", fake):
            r = (client or self.client).post(reverse("assistant_ask"), json.dumps({"question": question, "history": history or []}), content_type="application/json")
        return r, seen


class Pages(Base):
    def test_only_pages_this_person_may_open_are_listed(self):
        owner = {p["title"] for p in assistant.pages_for(self.request_for(self.boss))}
        self.assertIn("Import from Housecall Pro", owner)
        limited = self.limited_user("view_job")
        mine = {p["title"] for p in assistant.pages_for(self.request_for(limited))}
        self.assertNotIn("Import from Housecall Pro", mine)
        self.assertLessEqual(mine, owner)

    def test_ids_are_unique_and_every_link_is_a_page_of_this_site(self):
        pages = assistant.pages_for(self.request_for(self.boss))
        self.assertGreater(len(pages), 20)
        self.assertEqual(len({p["id"] for p in pages}), len(pages))
        self.assertEqual(len({p["url"] for p in pages}), len(pages))
        self.assertTrue(all(p["url"].startswith("/") and not p["url"].startswith("//") for p in pages))

    @override_settings(MENU_SLIM=True)
    def test_with_the_slim_menu_a_tab_page_says_which_door_and_tab(self):
        where = {p["title"]: p["where"] for p in assistant.pages_for(self.request_for(self.boss))}
        self.assertIn("tab", where["Prospects"])

    def test_the_prompt_the_service_gets_names_only_the_pages_this_person_may_open(self):
        _r, seen = self.ask()
        self.assertIn("Import from Housecall Pro", seen["system"])
        self.assertNotIn("test-key", seen["system"])                              # the key is never part of what is sent as text
        self.limited_user("view_job")
        _r, seen = self.ask()
        self.assertNotIn("Import from Housecall Pro", seen["system"])


class Answers(Base):
    def test_an_answer_comes_back_with_links_only_to_listed_pages(self):
        pages = assistant.pages_for(self.request_for(self.boss))
        r, _ = self.ask(reply=json.dumps({"answer": "Try these.", "pages": ["p1", "p2", "p2", "p9999", "nonsense", 7, "p3", "p4"]}))
        data = r.json()
        self.assertEqual(data["answer"], "Try these.")
        self.assertEqual([l["url"] for l in data["links"]], [pages[0]["url"], pages[1]["url"], pages[2]["url"]])      # at most three, no repeats, no invented ones

    def test_text_that_is_not_json_is_still_shown_without_links(self):
        data = self.ask(reply="You can find that under Jobs.")[0].json()
        self.assertEqual((data["answer"], data["links"]), ("You can find that under Jobs.", []))

    def test_json_wrapped_in_other_text_is_still_understood(self):
        data = self.ask(reply='Sure! {"answer": "Here.", "pages": ["p1"]} Hope that helps.')[0].json()
        self.assertEqual((data["answer"], len(data["links"])), ("Here.", 1))

    def test_an_earlier_part_of_the_chat_is_passed_on_trimmed_and_alternating(self):
        hist = [{"role": "assistant", "content": "stray"}] + [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 900} for i in range(8)]
        _r, seen = self.ask(question="and then?", history=hist)
        msgs = seen["messages"]
        self.assertEqual(msgs[0]["role"], "user")
        self.assertLessEqual(len(msgs), 5)
        self.assertTrue(all(len(m["content"]) <= 600 + len("\nand then?") for m in msgs))
        self.assertEqual(msgs[-1]["role"], "user")
        self.assertTrue(msgs[-1]["content"].endswith("and then?"))
        roles = [m["role"] for m in msgs]
        self.assertTrue(all(a != b for a, b in zip(roles, roles[1:])))

    def test_nothing_is_stored(self):
        before = ChangeLog.objects.count()
        self.ask()
        self.assertEqual(ChangeLog.objects.count(), before)


class Safeguards(Base):
    def test_off_without_a_key_or_with_the_switch_off(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertFalse(self.client.get(reverse("assistant_status")).json()["on"])
            self.assertIn("not switched on", self.ask()[0].json()["error"])
        with mock.patch.dict(os.environ, {"CRM_ASSISTANT": "0"}):
            self.assertFalse(self.client.get(reverse("assistant_status")).json()["on"])
        self.assertTrue(self.client.get(reverse("assistant_status")).json()["on"])

    def test_not_signed_in_or_not_staff_gets_nothing(self):
        anon = Client()
        self.assertEqual(anon.get(reverse("assistant_status")).status_code, 403)
        self.assertEqual(anon.post(reverse("assistant_ask"), "{}", content_type="application/json").status_code, 403)
        from django.contrib.auth import get_user_model
        plain = get_user_model().objects.create_user("plain", password="pw", is_staff=False)
        c = Client()
        c.force_login(plain)
        self.assertEqual(c.get(reverse("assistant_status")).status_code, 403)

    def test_a_question_must_be_there_and_not_too_long(self):
        self.assertIn("Type what", self.ask(question="  ")[0].json()["error"])
        self.assertIn("under", self.ask(question="x" * 401)[0].json()["error"])

    def test_each_person_is_limited_per_hour(self):
        with mock.patch.object(assistant, "PER_HOUR", 2):
            self.assertNotIn("error", self.ask()[0].json())
            self.assertNotIn("error", self.ask()[0].json())
            self.assertIn("asked a lot", self.ask()[0].json()["error"])

    def test_when_the_service_fails_the_person_gets_a_sentence_not_an_error_page(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            r = self.client.post(reverse("assistant_ask"), json.dumps({"question": "where is x"}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("could not answer", r.json()["error"])

    def test_bad_requests_are_refused_politely(self):
        self.assertEqual(self.client.post(reverse("assistant_ask"), "not json", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(reverse("assistant_ask"), "[1,2]", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(reverse("assistant_ask")).status_code, 405)

    def test_the_request_needs_the_csrf_token_from_the_status_call(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.boss)
        body = json.dumps({"question": "where is x"})
        self.assertEqual(c.post(reverse("assistant_ask"), body, content_type="application/json").status_code, 403)
        token = c.get(reverse("assistant_status")).json()["csrf"]
        with mock.patch.object(assistant, "call_model", lambda s, m: '{"answer": "ok", "pages": []}'):
            self.assertEqual(c.post(reverse("assistant_ask"), body, content_type="application/json", HTTP_X_CSRFTOKEN=token).json()["answer"], "ok")


class Reasons(Base):
    """When the AI service says no, the owner is told why (billing, key, model); everyone else only gets the friendly sentence."""

    def refuse(self, code, message, kind="invalid_request_error"):
        import io
        import urllib.error
        body = json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()
        return urllib.error.HTTPError("https://api.anthropic.com/v1/messages", code, "x", {}, io.BytesIO(body))

    def post(self, client=None):
        return (client or self.client).post(reverse("assistant_ask"), json.dumps({"question": "where is x"}), content_type="application/json")

    def test_the_owner_sees_what_the_service_said(self):
        with mock.patch("urllib.request.urlopen", side_effect=self.refuse(400, "Your credit balance is too low to access the API.")):
            data = self.post().json()
        self.assertIn("could not answer", data["error"])
        self.assertIn("HTTP 400", data["detail"])
        self.assertIn("credit balance is too low", data["detail"])

    def test_a_staff_member_without_owner_rights_only_sees_the_friendly_sentence(self):
        self.limited_user("view_job")
        with mock.patch("urllib.request.urlopen", side_effect=self.refuse(404, "model: not found", "not_found_error")):
            data = self.post().json()
        self.assertIn("could not answer", data["error"])
        self.assertNotIn("detail", data)

    def test_the_key_never_appears_in_the_reason(self):
        with mock.patch("urllib.request.urlopen", side_effect=self.refuse(401, "invalid x-api-key: test-key", "authentication_error")):
            data = self.post().json()
        self.assertIn("authentication_error", data["detail"])
        self.assertNotIn("test-key", data["detail"])

    def test_network_trouble_is_named_too(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
            self.assertIn("Could not reach the service (timed out)", self.post().json()["detail"])


class Page(Base):
    def test_the_script_is_on_every_page_and_only_builds_the_button_when_the_service_says_on(self):
        self.assertContains(self.client.get(reverse("hcp_import")), "core/assistant.js")

    def test_the_call_queue_keeps_the_script_too(self):
        # Unfold draws its page scripts from a template variable called "scripts"; a page must never pass its own under that name (the call queue once did, and lost the button)
        self.assertContains(self.client.get(reverse("call_queue")), "core/assistant.js")

    def test_the_button_lifts_itself_above_the_save_bar(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / "static" / "core" / "assistant.js").read_text(encoding="utf-8")
        self.assertIn("submit-row", js)

    def test_the_button_is_called_ask_topside_with_the_word_hidden_on_phones(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / "static" / "core" / "assistant.js").read_text(encoding="utf-8")
        self.assertIn('"Ask Topside"', js)
        self.assertIn("Ask Topside: ask where to find something", js)
        self.assertIn("max-width:640px", js)

    def test_the_script_never_puts_text_in_as_html(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parent.parent / "static" / "core" / "assistant.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
