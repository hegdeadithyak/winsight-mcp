"""The screen graph: screens as nodes, actions as edges, and path search toward a goal."""

import tempfile
import unittest
from pathlib import Path

from winsight.observe import _shortcut
from winsight.screens import ScreenGraph, action_key, describe_paths, step_for, structural

CHAT = [
    'button "Attach"',
    'edit "Type a message"',
    'button "Voice message"',
    'dataitem "Amma 21:36 Video call"',
    'text "Today"',
    'button "Search"',
]
ATTACH_MENU = ['menuitem "Document"', 'menuitem "Photos & videos"', 'menuitem "Camera"']
PREVIEW = ['button "Send"', 'edit "Add a caption"', 'button "Add file"']


def graph():
    return ScreenGraph(Path(tempfile.mkdtemp()) / "screens.json")


class ScreenIdentityTest(unittest.TestCase):
    def test_rows_and_text_are_content_not_identity(self):
        self.assertEqual(
            structural(CHAT),
            ['button "Attach"', 'button "Search"', 'button "Voice message"', 'edit "Type a message"'],
        )

    def test_a_short_plain_list_is_navigation(self):
        nav = ['listitem "Standard"', 'listitem "Scientific"', 'listitem "Graphing"', 'button "Settings"']
        self.assertEqual(
            structural(nav),
            ['button "Settings"', 'listitem "Graphing"', 'listitem "Scientific"', 'listitem "Standard"'],
        )
        chats = ['dataitem "Amma 21:36"', 'dataitem "Roblox 12:53"', 'button "New chat"']
        self.assertEqual(structural(chats), ['button "New chat"'])  # times: content, left out
        files = ['listitem "friday.png"', 'listitem "notes"', 'button "Copy"']
        self.assertEqual(structural(files), ['button "Copy"'])  # file names: content, left out

    def test_a_row_is_stored_generically(self):
        self.assertEqual(action_key("click", "dataitem", "Amma 21:36 Video call"), "click dataitem (a row)")
        self.assertEqual(action_key("click", "button", "Attach"), 'click button "Attach"')

    def test_similar_screens_are_one_node(self):
        g = graph()
        a = g.node("whatsapp.root.exe", CHAT)
        b = g.node("whatsapp.root.exe", CHAT + ['button "Emoji"'])
        c = g.node("whatsapp.root.exe", ATTACH_MENU)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_a_menu_opened_over_a_screen_is_another_screen(self):
        g = graph()
        base = [f'button "B{i}"' for i in range(40)]
        menu = [
            f'listitem "{n} Calculator"' for n in ("Standard", "Scientific", "Graphing", "Programmer", "Date")
        ]
        self.assertNotEqual(g.node("calc", base), g.node("calc", base + menu))


class PathTest(unittest.TestCase):
    def test_finds_the_click_path_to_a_goal_screen(self):
        g = graph()
        g.record(
            "whatsapp.root.exe", CHAT, 'click button "Attach"', [], "user", opened=[{"shows": ATTACH_MENU}]
        )
        g.record("whatsapp.root.exe", ATTACH_MENU, 'click menuitem "Document"', PREVIEW, "user")
        found = g.paths("whatsapp", "attach a document and send it", start_labels=CHAT)
        self.assertEqual(found[0]["steps"], ['click button "Attach"', 'click menuitem "Document"'])
        text = describe_paths(found)
        self.assertIn('{"click": "button \\"Attach\\""}', text)

    def test_sources_are_counted(self):
        g = graph()
        g.record("notepad.exe", ['button "File"'], 'click button "File"', ['menuitem "Save as"'], "user")
        g.record("notepad.exe", ['button "File"'], 'click button "File"', ['menuitem "Save as"'], "agent")
        g.record("notepad.exe", ['button "File"'], 'click button "File"', ['menuitem "Save as"'], "peek")
        self.assertEqual(g.stats()["notepad.exe"]["by"], {"user": 1, "agent": 1, "peek": 1})

    def test_no_path_without_evidence(self):
        self.assertEqual(graph().paths("whatsapp", "send"), [])

    def test_persists(self):
        g = graph()
        for _ in range(5):  # saved every few records
            g.record("notepad.exe", ['button "File"'], 'click button "File"', ['menuitem "Save as"'], "user")
        self.assertEqual(ScreenGraph(g.path).stats()["notepad.exe"]["edges"], 1)


class RedactionTest(unittest.TestCase):
    """Review on PR #13: content in a clicked text or link must not be stored."""

    def test_content_is_never_a_recorded_label(self):
        from winsight.screens import recorded_label

        self.assertEqual(recorded_label("text", "Hey, are we still on for dinner at 8?"), "(content)")
        self.assertEqual(recorded_label("hyperlink", "Re: your invoice from Acme, due 12/01"), "(content)")
        self.assertEqual(recorded_label("hyperlink", "Settings"), "Settings")
        self.assertEqual(recorded_label("dataitem", "Amma 21:36 Video call"), "(a row)")
        self.assertEqual(
            recorded_label("button", "Contact info +00 00000 00000 (You)"), "Contact info # (You)"
        )
        self.assertEqual(recorded_label("edit", "Reply to a.b@example.com"), "Reply to (email)")

    def test_content_links_are_not_screen_identity(self):
        labs = structural(
            ['hyperlink "Re: your invoice from Acme, due 12/01"', 'hyperlink "Inbox"', 'button "Compose"']
        )
        self.assertEqual(labs, ['button "Compose"', 'hyperlink "Inbox"'])


class StepTest(unittest.TestCase):
    def test_templated_names_become_contains_matches(self):
        self.assertEqual(
            step_for('click button "like this video along with # other people"'),
            {"click": 'button ~"like this video along with"'},
        )
        self.assertIsNone(step_for("click dataitem (a row)"))


class ShortcutTest(unittest.TestCase):
    def test_plain_keys_are_never_named(self):
        self.assertIsNone(_shortcut(ord("A")))  # a typed letter: only "typing happened"
        self.assertEqual(_shortcut(0x0D), "enter")
        self.assertEqual(_shortcut(0x1B), "escape")


if __name__ == "__main__":
    unittest.main()
