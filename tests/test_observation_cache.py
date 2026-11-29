"""Cache reuse must be tied to trusted change events, including events arriving during a read."""

from types import SimpleNamespace

from winsight import engine


class Watcher:
    def __init__(self, trusted=True):
        self.serial, self.is_trusted = 0, trusted

    def trusted(self, pid):
        return self.is_trusted

    def mark(self, pids):
        return self.serial

    def changed(self, pids, token):
        return self.serial != token


def setup(monkeypatch, trusted=True):
    e, w, reads = engine.Engine(), Watcher(trusted), []
    monkeypatch.setenv("WINSIGHT_LIVE", "1")
    monkeypatch.setattr(engine, "watcher", lambda: w)
    monkeypatch.setattr(engine, "user32", SimpleNamespace(IsWindow=lambda _: True))
    e._content_pids = lambda _: [1]

    def read(*args):
        tree = object()
        reads.append(tree)
        return tree

    monkeypatch.setattr(engine, "read_window", read)
    return e, w, reads


def test_quiet_trusted_tree_is_reused_and_event_or_action_invalidates_it(monkeypatch):
    e, w, reads = setup(monkeypatch)
    first = e.live_tree(1)
    assert e.live_tree(1) is first and len(reads) == 1
    w.serial += 1
    second = e.live_tree(1)
    assert second is not first and len(reads) == 2
    e.forget_live(1)
    assert e.live_tree(1) is not second and len(reads) == 3


def test_untrusted_process_does_not_reuse_a_quiet_cached_tree(monkeypatch):
    e, _, reads = setup(monkeypatch, trusted=False)
    assert e.live_tree(1) is not e.live_tree(1)
    assert len(reads) == 2


def test_event_during_read_forces_another_read(monkeypatch):
    e, w, reads = setup(monkeypatch)
    original = engine.read_window

    def read(*args):
        result = original(*args)
        w.serial += 1
        return result

    monkeypatch.setattr(engine, "read_window", read)
    assert e.live_tree(1) is not e.live_tree(1)
    assert len(reads) == 2
