"""winsight-core's replies become the same Node objects the Python UIA reader makes."""

from winsight import core, engine


def _reply():
    return {
        "h": 1,
        "role": "window",
        "name": "Task Manager",
        "rect": [0, 0, 800, 600],
        "off": False,
        "en": True,
        "foc": False,
        "pw": False,
        "fw": "XAML",
        "rid": [42, 7],
        "pats": [],
        "kids": [
            {
                "h": 2,
                "role": "listitem",
                "name": "Performance",
                "rect": [10, 50, 120, 80],
                "off": False,
                "en": True,
                "foc": False,
                "pw": False,
                "rid": [42, 8],
                "pats": ["select", "scrollitem"],
                "sel": False,
                "lm": 80003,
                "kids": [],
            },
            {
                "h": 3,
                "role": "edit",
                "name": "Search box",
                "rect": [300, 5, 600, 30],
                "off": False,
                "en": True,
                "foc": True,
                "pw": True,
                "rid": [42, 9],
                "pats": ["value"],
                "ro": False,
                "val": "secret",
                "kids": [],
            },
        ],
    }


def test_core_reply_becomes_nodes():
    root = engine._core_node(_reply(), hwnd=99)
    assert isinstance(root.el, core.CoreEl) and root.el.h == 1 and root.el.hwnd == 99
    perf, search = root.children
    assert perf.parent is root and perf.role == "listitem" and perf.rect == (10, 50, 120, 80)
    assert perf.pats == frozenset({"select", "scrollitem"}) and perf.selected is False
    assert perf.landmark == "navigation" and perf.rid == (42, 8) and perf.visible
    assert search.focused and search.password and search.readonly is False


def test_core_routing_respects_off(monkeypatch):
    monkeypatch.setenv("WINSIGHT_CORE", "off")
    assert core.routes(12345) is False
    assert core.client() is None


def test_watching_uses_the_cores_view_of_a_click():
    from winsight import observe

    t = observe.Touched.of_core(
        {
            "role": "listitem",
            "name": " Performance ",
            "pw": False,
            "siblings": ["Processes", "Performance", "Users"],
        }
    )
    assert (t.role, t.name, t.password) == ("listitem", "Performance", False)
    assert observe.Observer._navigation_row(t, t.name)
    hidden = observe.Touched.of_core({"role": "edit", "name": "Password", "pw": True, "siblings": None})
    assert hidden.password and hidden.siblings() is None


def test_control_wraps_core_elements():
    c = engine.control(core.CoreEl(5, 99))
    assert isinstance(c, core.CoreControl) and c.Element.h == 5
