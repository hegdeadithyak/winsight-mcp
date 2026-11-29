"""The experience graph: successful flows become reusable routes that get stronger with use."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from winsight.engine import WinsightError
from winsight.experience import Experience, fill, templatize
from winsight.flows import Flows

SEND_FILE = [
    {"file_to_clipboard": "C:\\Users\\a\\friday.png"},
    {"click": 'dataitem ~"Roblox"'},
    {"click": 'edit ~"Type a message"'},
    {"key": "ctrl+v", "expect": 'button ~"Send"'},
    {"click": 'button ~"Send"'},
]


def store():
    return Experience(Path(tempfile.mkdtemp()) / "experience.json")


class TemplateTest(unittest.TestCase):
    def test_request_values_become_parameters(self):
        steps, ex = templatize(SEND_FILE, {"chat": "Roblox"})
        self.assertEqual(steps[0], {"file_to_clipboard": "$file"})
        self.assertEqual(steps[1], {"click": 'dataitem ~"$chat"'})
        self.assertEqual(ex, {"chat": "Roblox", "file": "C:\\Users\\a\\friday.png"})
        self.assertEqual(fill(steps, ex), SEND_FILE)

    def test_typed_text_and_values_are_parameters(self):
        steps, ex = templatize(
            [{"type_text": "good night"}, {"set_value": "edit", "value": "notes.txt"}], None
        )
        self.assertEqual([steps[0]["type_text"], steps[1]["value"]], ["$text", "$value"])


class GraphTest(unittest.TestCase):
    def test_same_flow_again_strengthens_one_route(self):
        x = store()
        a = x.record(
            "whatsapp.root.exe", "send a file to a chat", SEND_FILE, {"chat": "Roblox"}, "whatsapp", 3.0
        )
        other = [dict(s) for s in SEND_FILE]
        other[0] = {"file_to_clipboard": "D:\\b.pdf"}
        other[1] = {"click": 'dataitem ~"Amma"'}
        b = x.record("whatsapp.root.exe", "send a file to a chat", other, {"chat": "Amma"}, "whatsapp", 2.0)
        self.assertEqual(a, b)
        r = x.get(a)
        self.assertEqual((r["ok"], r["params"]), (2, ["file", "chat"]))

    def test_failure_weakens_and_keeps_the_reason(self):
        x = store()
        rid = x.record("whatsapp.root.exe", "send a file to a chat", SEND_FILE, {"chat": "Roblox"})
        before = Experience.strength(x.get(rid))
        x.record(
            "whatsapp.root.exe", "", [], route_id=rid, ok=False, error="3 ✗ click: message box not found"
        )
        r = x.get(rid)
        self.assertLess(Experience.strength(r), before)
        self.assertIn("message box", r["last_error"])

    def test_a_failure_with_no_known_route_records_nothing(self):
        x = store()
        self.assertIsNone(x.record("notepad.exe", "type", SEND_FILE, ok=False))
        self.assertEqual(x.routes, {})

    def test_best_prefers_matching_reliable_recent_routes(self):
        x = store()
        send = x.record("whatsapp.root.exe", "send a file to a chat", SEND_FILE, {"chat": "Roblox"})
        x.record("notepad.exe", "write text in a new note", [{"launch": "notepad"}, {"type_text": "hi"}])
        flaky = x.record(
            "whatsapp.root.exe",
            "send a file to a chat by attach button",
            [{"click": 'button "Attach"'}, {"click": 'menuitem "Document"'}, {"key": "enter"}],
        )
        for _ in range(3):
            x.record("whatsapp.root.exe", "", [], route_id=flaky, ok=False, error="dialog")
        found = x.best("send the installer to the Roblox group on WhatsApp")
        self.assertEqual(found[0]["id"], send)
        self.assertNotIn("notepad.exe", [r["app"] for r in found])
        self.assertEqual(x.best("send a file", app="notepad"), [])

    def test_persists_across_instances(self):
        x = store()
        rid = x.record("explorer.exe", "find a file by name", [{"key": "ctrl+e"}, {"type_text": "friday"}])
        self.assertEqual(Experience(x.path).get(rid)["intent"], "find a file by name")


class FakeFlows(Flows):
    """run() without a desktop: the step runner reports success; the app is fixed."""

    def __init__(self, x):
        self.experience, self.ran = x, []

    def _run(self, steps, window, timeout, save_as, repeat, on):
        self.ran.append(steps)
        return f"status: done in 1.5s · {len(steps)} step(s) · verified 1"

    def _route_window(self, window):
        return 1

    def _app_key(self, hwnd):
        return "whatsapp.root.exe"

    def _stable_step(self, step):
        return step


class ReplayTest(unittest.TestCase):
    def test_a_run_with_intent_is_learned_and_replayed_with_new_values(self):
        f = FakeFlows(store())
        out = f.run(SEND_FILE, "whatsapp", intent="send a file to a chat", params={"chat": "Roblox"})
        rid = re.search(r"is route (r\w+)", out).group(1)
        f.run_route(rid, {"file": "D:\\new.pdf", "chat": "Amma"})
        self.assertEqual(f.ran[-1][0], {"file_to_clipboard": "D:\\new.pdf"})
        self.assertEqual(f.ran[-1][1], {"click": 'dataitem ~"Amma"'})
        self.assertEqual(f.experience.get(rid)["ok"], 2)

    def test_replay_never_reuses_last_times_values(self):
        f = FakeFlows(store())
        out = f.run(
            [{"click": 'edit ~"Type a message"'}, {"type_text": "see you at 5"}, {"key": "enter"}],
            "whatsapp",
            intent="send a text message in the open chat",
        )
        rid = re.search(r"is route (r\w+)", out).group(1)
        with self.assertRaises(WinsightError) as e:
            f.run_route(rid, {})
        self.assertIn("$text", str(e.exception))

    def test_flows_without_a_stated_intent_are_not_learned(self):
        f = FakeFlows(store())
        f.run([{"click": 'button "OK"'}], "notepad")
        f.run(
            [{"click": 'dataitem ~"Amma"'}, {"click": 'edit ~"Type a message"'}, {"key": "ctrl+v"}],
            "whatsapp",
        )
        self.assertEqual(f.experience.routes, {})  # fragments of a bigger flow never become routes

    def test_routes_lists_and_shows_one(self):
        f = FakeFlows(store())
        f.run(SEND_FILE, "whatsapp", intent="send a file to a chat", params={"chat": "Roblox"})
        listing = f.routes("send a file on whatsapp")
        rid = listing.split(" ", 1)[0]
        self.assertIn('"send a file to a chat"', listing)
        self.assertEqual(json.loads(f.routes(id=rid))["params"], ["file", "chat"])


if __name__ == "__main__":
    unittest.main()
