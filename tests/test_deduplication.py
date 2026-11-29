"""Repeated UIA identities are aliases; equal labels are not."""

from types import SimpleNamespace

from winsight import engine
from winsight.flows import match, parse_selector


def node(role, name, rid, children=(), rect=(10, 10, 100, 40)):
    result = engine.Node(None, role, name, rect, False)
    result._p = {
        "rid": rid,
        "aid": "",
        "enabled": True,
        "focused": False,
        "password": False,
        "pats": frozenset(),
        "value": None,
        "readonly": None,
        "toggle": None,
        "expand": None,
        "selected": False,
        "landmark": "",
    }
    result.children = list(children)
    for child in result.children:
        child.parent = result
    return result


def test_document_aliases_are_merged_for_rendering_and_selector_matching(monkeypatch):
    first = node("document", "WhatsApp", (2,), [node("button", "New chat", (3,))])
    alias = node("document", "WhatsApp", (2,), [node("button", "New chat", (3,))])
    tree = node("window", "WhatsApp", (1,), [first, alias])
    engine.deduplicate_tree(tree)
    assert list(tree.walk()) == [tree, first, first.children[0]]
    assert match(tree, parse_selector('button "New chat"')) == [first.children[0]]
    registry = engine.Registry()
    registry.windows[123] = "w1"
    lines = engine.Renderer(registry, 123, 150, False, False).emit(tree, 0, is_root=True)
    assert sum('button "New chat"' in line.text for line in lines) == 1


def test_partial_alias_preserves_additional_children_and_parent_links():
    button = node("button", "First", (3,))
    extra = node("edit", "Message", (4,))
    first = node("document", "App", (2,), [button])
    alias = node("document", "App", (2,), [node("button", "First", (3,)), extra])
    tree = node("window", "App", (1,), [first, alias])
    assert engine.deduplicate_tree(tree) is tree
    assert tree.children == [first]
    assert first.children == [button, extra]
    assert button.parent is first and extra.parent is first
    assert engine.deduplicate_tree(tree) is tree  # safe to run after a piecewise merge
    assert first.children == [button, extra]


def test_equal_labels_and_positions_with_different_ids_are_kept():
    first, second = node("button", "Send", (2,)), node("button", "Send", (3,))
    tree = node("window", "App", (1,), [first, second])
    engine.deduplicate_tree(tree)
    assert tree.children == [first, second]
    assert match(tree, parse_selector('button "Send" [2]')) == [second]


def test_identityless_controls_are_not_merged_by_label_or_position():
    first, second = node("button", "Send", None), node("button", "Send", None)
    tree = node("window", "App", None, [first, second])
    engine.deduplicate_tree(tree)
    assert tree.children == [first, second]


def test_exact_object_alias_and_ancestor_cycle_do_not_duplicate_or_loop():
    child = node("button", "Send", (2,))
    tree = node("window", "App", (1,), [child, child])
    child.children = [tree]
    engine.deduplicate_tree(tree)
    assert list(tree.walk()) == [tree, child]
    assert tree.parent is None and child.parent is tree


def test_native_reply_is_deduplicated_before_consumers_see_it():
    def raw(handle, role, rid, children=()):
        return {
            "h": handle,
            "role": role,
            "name": role,
            "rid": rid,
            "rect": [0, 0, 100, 100],
            "en": True,
            "kids": list(children),
        }

    reply = raw(
        1,
        "window",
        [1],
        [
            raw(2, "document", [2], [raw(3, "button", [3])]),
            raw(4, "document", [2], [raw(5, "button", [3]), raw(6, "edit", [4])]),
        ],
    )
    tree = engine._core_node(reply, 123)
    assert [n.role for n in tree.walk()] == ["window", "document", "button", "edit"]
    assert tree.children[0].children[1].parent is tree.children[0]


def test_batched_reader_deduplicates_cached_runtime_ids(monkeypatch):
    class Cached:
        def __init__(self, value, children=()):
            self.value, self.children = value, list(children)

        def BuildUpdatedCache(self, request):
            return self

        def GetCachedChildren(self):
            return SimpleNamespace(Length=len(self.children), GetElement=lambda i: self.children[i])

    cached = Cached(
        node("window", "App", (1,)),
        [
            Cached(node("button", "Send", (2,))),
            Cached(node("button", "Send", (2,))),
        ],
    )
    monkeypatch.setattr(engine, "_cache_request", lambda onscreen: None)
    monkeypatch.setattr(engine, "_read_node", lambda value: value.value)
    assert len(list(engine._read_batched(cached, True).walk())) == 2


def test_piecewise_reader_deduplicates_aliases_across_branches(monkeypatch):
    a = node("document", "App", (2,), [node("button", "Send", (3,))])
    b = node("document", "App", (2,), [node("button", "Send", (3,))])
    root = node("window", "App", (1,))
    element = SimpleNamespace(FindAll=lambda *_: SimpleNamespace(Length=2, GetElement=lambda i: [a, b][i]))
    monkeypatch.setattr(engine, "refresh", lambda _: root)
    monkeypatch.setattr(engine, "_uia", lambda: SimpleNamespace(ControlViewCondition=None))
    monkeypatch.setattr(engine, "_class_of", lambda _: "TestControl")
    monkeypatch.setattr(engine, "_read_batched", lambda value, _: value)
    assert [n.role for n in engine._read_piecewise(element, True).walk()] == ["window", "document", "button"]
