"""Browser views: the ACTIVE tab's page, and the browser's own dialogs over it (no desktop needed).

Regression for: a Facebook tab opened over a playing YouTube tab. Chrome exposed only the YouTube page in
the window's tree, so winsight showed YouTube; and Chrome's "Sign in to www.facebook.com" saved-password
picker, drawn in the browser's own UI, was cut off by the page-only view.
"""

import unittest
from unittest import mock

from winsight import engine
from winsight.engine import Node, browser_dialogs, browser_page


def node(role, name="", children=(), value=None, rect=(0, 0, 100, 100)):
    n = Node(None, role, name, rect, False)
    n._p = {
        "rid": None,
        "aid": "",
        "enabled": True,
        "focused": False,
        "password": False,
        "pats": frozenset(),
        "value": value,
        "readonly": None,
        "toggle": None,
        "expand": None,
        "selected": None,
        "landmark": "",
    }
    for c in children:
        c.parent = n
        n.children.append(c)
    return n


def chrome_window(dialog=True):
    youtube = node(
        "document",
        "(15204) Jethalal - YouTube",
        [node("button", "Play (k)")],
        value="https://www.youtube.com/watch?v=x",
        rect=(0, 0, 1900, 900),
    )
    picker = node(
        "window",
        "Sign in to www.facebook.com",
        [
            node("text", "Sign in to www.facebook.com"),
            node(
                "group",
                "Account selection",
                [node("radiobutton", "a@example.com Password • Google Password Manager")],
            ),
            node("button", "Sign in"),
            node("button", "Cancel"),
        ],
        rect=(700, 70, 1150, 450),
    )
    ui = node("pane", "Facebook - Google Chrome", [picker] if dialog else [])
    return node("window", "Facebook - Google Chrome", [ui, node("pane", "", [youtube])])


class ActiveTabTest(unittest.TestCase):
    def test_reads_the_active_tabs_render_window_when_the_tree_shows_another_tab(self):
        facebook = node(
            "document", "Facebook", [node("edit", "Email")], value="https://www.facebook.com/login"
        )
        with (
            mock.patch.object(engine, "_window_text", lambda h: "Facebook - Google Chrome"),
            mock.patch.object(engine, "_render_children", lambda h: [11, 12]),
            mock.patch.object(engine, "_uia", lambda: mock.Mock(ElementFromHandle=lambda h: h)),
            mock.patch.object(
                engine,
                "read_tree",
                lambda el, onscreen: node("pane", "", [facebook]) if el == 12 else node("pane", "", []),
            ),
        ):
            page = browser_page(1, chrome_window())
        self.assertEqual(page.value, "https://www.facebook.com/login")

    def test_a_matching_page_in_the_tree_needs_no_extra_reads(self):
        tree = chrome_window()
        with (
            mock.patch.object(engine, "_window_text", lambda h: "(15204) Jethalal - YouTube - Google Chrome"),
            mock.patch.object(engine, "_render_children", side_effect=AssertionError("not needed")),
        ):
            self.assertIn("youtube.com", browser_page(1, tree).value)


class AppKeyTest(unittest.TestCase):
    """Review on PR #13: routes and learned actions must be filed under the ACTIVE tab's site."""

    def test_app_key_uses_the_active_tab_not_the_biggest_page(self):
        from winsight import learn

        facebook = node("document", "Facebook", [], value="https://www.facebook.com/login")
        with (
            mock.patch.object(learn, "_proc_of", lambda h: "chrome.exe"),
            mock.patch.object(engine, "_window_text", lambda h: "Facebook - Google Chrome"),
            mock.patch.object(engine, "_render_children", lambda h: [12]),
            mock.patch.object(engine, "_uia", lambda: mock.Mock(ElementFromHandle=lambda h: h)),
            mock.patch.object(engine, "read_tree", lambda el, onscreen: node("pane", "", [facebook])),
        ):
            self.assertEqual(learn.app_key(1, chrome_window()), "facebook.com/login")


class BrowserDialogTest(unittest.TestCase):
    def test_the_browsers_own_dialog_is_found_outside_the_page(self):
        tree = chrome_window()
        page = next(n for n in tree.walk() if n.role == "document")
        found = browser_dialogs(tree, page)
        self.assertEqual([d.name for d in found], ["Sign in to www.facebook.com"])

    def test_dialogs_drawn_by_the_page_itself_are_not_duplicated(self):
        in_page = node("document", "Site", [node("window", "Cookie consent", [node("button", "Accept")])])
        tree = node("window", "Site - Google Chrome", [node("pane", "", [in_page])])
        self.assertEqual(browser_dialogs(tree, in_page), [])

    def test_no_dialog_no_lines(self):
        tree = chrome_window(dialog=False)
        self.assertEqual(browser_dialogs(tree, next(n for n in tree.walk() if n.role == "document")), [])


if __name__ == "__main__":
    unittest.main()
