"""Ids that stay the same across re-renders, window ids that survive a recreated window, and the
situation line. Fake elements and windows: no desktop needed."""

import unittest
from unittest import mock

from winsight import engine
from winsight.engine import Engine, Line, Node, Registry, Renderer, View


def node(role, name, rid, aid="", children=(), focused=False):
    n = Node(None, role, name, (10, 10, 50, 30), False)
    n._p = {
        "rid": rid,
        "aid": aid,
        "enabled": True,
        "focused": focused,
        "password": False,
        "pats": frozenset({"invoke"}),
        "value": None,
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


class FakeWindows:
    """hwnd -> (process, class, title); a closed window is removed."""

    def __init__(self, **wins):
        self.wins = {int(k[1:]): v for k, v in wins.items()}

    def patches(self):
        return [
            mock.patch.object(engine, "_proc_of", lambda h: self.wins.get(h, ("?",))[0]),
            mock.patch.object(engine, "_class_name", lambda h: self.wins.get(h, ("", ""))[1]),
            mock.patch.object(engine, "_window_text", lambda h: self.wins.get(h, ("", "", ""))[2]),
            mock.patch.object(engine, "user32", mock.Mock(IsWindow=lambda h: h in self.wins)),
        ]

    def __enter__(self):
        self._p = self.patches()
        for p in self._p:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self._p:
            p.stop()


def render(reg, tree, hwnd=1):
    return Renderer(reg, hwnd, 600, False, False).emit(tree, 0, is_root=True)


def ids(lines):
    return {ln.text.split(" ", 2)[2].split('"')[1]: ln.eid for ln in lines if '"' in ln.text}


class StableIdTest(unittest.TestCase):
    def test_rerendered_elements_keep_their_ids(self):
        with FakeWindows(h1=("whatsapp.root.exe", "WinUI", "WhatsApp")):
            reg = Registry()
            first = ids(
                render(
                    reg,
                    node(
                        "pane",
                        "",
                        (1,),
                        children=[node("button", "Attach", (2,)), node("edit", "Type a message", (3,))],
                    ),
                )
            )
            # A re-render: every element has a new runtime id.
            second = ids(
                render(
                    reg,
                    node(
                        "pane",
                        "",
                        (11,),
                        children=[node("button", "Attach", (12,)), node("edit", "Type a message", (13,))],
                    ),
                )
            )
            self.assertEqual(first, second)

    def test_twins_keep_their_order_and_never_share_an_id(self):
        with FakeWindows(h1=("explorer.exe", "CabinetWClass", "packaging")):
            reg = Registry()
            a = render(
                reg,
                node("pane", "", (1,), children=[node("button", "Open", (2,)), node("button", "Open", (3,))]),
            )
            b = render(
                reg,
                node("pane", "", (9,), children=[node("button", "Open", (7,)), node("button", "Open", (8,))]),
            )
            self.assertEqual([ln.eid for ln in a], [ln.eid for ln in b])
            self.assertEqual(len({ln.eid for ln in b}), 2)

    def test_a_live_element_keeps_its_id_when_a_twin_appears_before_it(self):
        with FakeWindows(h1=("app.exe", "C", "T")):
            reg = Registry()
            first = render(reg, node("pane", "", (1,), children=[node("button", "Send", (2,))]))
            # A new "Send" appears first; the old one (same runtime id) keeps its id.
            second = render(
                reg,
                node("pane", "", (1,), children=[node("button", "Send", (5,)), node("button", "Send", (2,))]),
            )
            self.assertEqual(second[1].eid, first[0].eid)
            self.assertNotEqual(second[0].eid, second[1].eid)

    def test_same_label_in_another_window_gets_its_own_id(self):
        with FakeWindows(
            h1=("explorer.exe", "CabinetWClass", "a"), h2=("explorer.exe", "CabinetWClass", "b")
        ):
            reg = Registry()
            a = render(reg, node("pane", "", (1,), children=[node("button", "Back", (2,))]), hwnd=1)
            b = render(reg, node("pane", "", (3,), children=[node("button", "Back", (4,))]), hwnd=2)
            self.assertNotEqual(a[0].eid, b[0].eid)


class WindowIdTest(unittest.TestCase):
    def test_recreated_window_keeps_its_id(self):
        with FakeWindows(h4=("whatsapp.root.exe", "WinUI", "WhatsApp")) as w:
            reg = Registry()
            self.assertEqual(reg.wid(4), "w1")
            del w.wins[4]
            w.wins[16] = ("whatsapp.root.exe", "WinUI", "(77) WhatsApp")
            self.assertEqual(reg.wid(16), "w1")
            self.assertEqual(reg.hwnd("w1"), 16)

    def test_two_explorer_windows_never_swap_ids(self):
        with FakeWindows(
            h1=("explorer.exe", "CabinetWClass", "a"), h2=("explorer.exe", "CabinetWClass", "b")
        ) as w:
            reg = Registry()
            reg.wid(1), reg.wid(2)
            del w.wins[1]
            w.wins[3] = ("explorer.exe", "CabinetWClass", "c")
            self.assertEqual(reg.wid(3), "w3")


class SituationTest(unittest.TestCase):
    def test_focus_and_in_window_dialog_with_buttons(self):
        e = Engine.__new__(Engine)
        e.reg = Registry()
        v = View(
            1,
            [
                Line(0, "e109", 'e109 edit "Type a message" [focused]'),
                Line(1, "e16", 'e16 window "Discard selection?"'),
                Line(2, "e14", 'e14 button "Discard"'),
                Line(2, "e15", 'e15 button "Cancel" [focused]'),
                Line(1, "e30", 'e30 button "Close"'),
            ],
            0,
        )
        with (
            FakeWindows(h1=("whatsapp.root.exe", "WinUI", "WhatsApp")),
            mock.patch.object(engine, "_top_windows", lambda: []),
        ):
            s = e.situation(v)
        self.assertIn('focus e109 edit "Type a message"', s)
        self.assertIn('BLOCKING dialog e16 "Discard selection?" [e14 Discard] [e15 Cancel]', s)
        self.assertNotIn("e30", s)

    def test_nothing_to_say_is_no_line(self):
        e = Engine.__new__(Engine)
        e.reg = Registry()
        with (
            FakeWindows(h1=("notepad.exe", "Notepad", "x")),
            mock.patch.object(engine, "_top_windows", lambda: []),
        ):
            self.assertEqual(e.situation(View(1, [Line(0, "e1", 'e1 button "OK"')], 0)), "")


if __name__ == "__main__":
    unittest.main()
