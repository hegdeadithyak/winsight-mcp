"""Sources of truth: real names behind displayed ones, and checks that use them."""

from winsight import engine, flows, truth


def test_hidden_extension_maps_to_the_real_file():
    names = ["item-03.txt.txt", "notes.txt", "folder"]
    assert truth.real_name("item-03.txt", names, hidden=True) == "item-03.txt.txt"
    assert truth.real_name("notes", names, hidden=True) == "notes.txt"
    assert truth.real_name("folder", names, hidden=True) == "folder"  # folders show as they are


def test_ambiguous_display_gives_no_answer():
    # "a" could be a.txt or a.log when extensions are hidden: no guess
    assert truth.real_name("a", ["a.txt", "a.log"], hidden=True) is None


def test_shown_extensions_mean_the_display_is_the_name():
    assert truth.real_name("report.txt", ["report.txt"], hidden=False) == "report.txt"
    assert truth.real_name("report", ["report.txt"], hidden=False) is None


def test_annotate_ignores_windows_without_a_provider():
    tree = engine.Node(None, "window", "x", (0, 0, 1, 1), False)
    assert truth.annotate(0, tree, "Notepad", "x") == 0


def _item(display: str, real: str | None) -> engine.Node:
    n = engine.Node(None, "listitem", display, (0, 0, 100, 20), False)
    n._p = {
        "rid": None,
        "aid": "",
        "enabled": True,
        "focused": False,
        "password": False,
        "pats": frozenset(),
        "value": None,
        "readonly": None,
        "toggle": None,
        "expand": None,
        "selected": None,
        "landmark": "",
    }
    n.real = real
    return n


def test_exact_check_uses_the_real_name():
    shown_wrong = _item("item-03.txt", "item-03.txt.txt")  # what the rename produced
    check = flows.checking(flows.parse_selector('listitem "item-03.txt"'))
    assert flows._score(shown_wrong, check) == 0  # the display matches, the file does not: not verified
    right = _item("item-03", "item-03.txt")
    assert flows._score(right, check) > 0


def test_finding_an_item_accepts_display_or_real_name():
    n = _item("item-03.txt", "item-03.txt.txt")
    assert flows._score(n, flows.parse_selector('listitem "item-03.txt"')) > 0  # by what is shown
    assert flows._score(n, flows.parse_selector('listitem "item-03.txt.txt"')) > 0  # by the real name


def test_items_without_a_real_name_behave_as_before():
    n = _item("Save", None)
    assert flows._score(n, flows.checking(flows.parse_selector('listitem "Save"'))) > 0
    assert flows._score(n, flows.checking(flows.parse_selector('listitem "Save as"'))) == 0
