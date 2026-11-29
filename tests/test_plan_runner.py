"""Phase 2 plan runner: late-bound params, "on" handlers for expected surprises, file_to_clipboard.
The UI is faked: no desktop needed."""

import os
import tempfile
import unittest

from winsight import clip
from winsight.engine import WinsightError
from winsight.flows import Flows, fill_params


class ParamsTest(unittest.TestCase):
    def test_fills_both_spellings_and_keeps_unknown_dollars(self):
        steps = [{"file_to_clipboard": "$file"}, {"click": 'dataitem ~"${chat}"'}, {"type_text": "costs $5"}]
        self.assertEqual(
            fill_params(steps, {"file": "C:\\a.png", "chat": "(You)"}),
            [{"file_to_clipboard": "C:\\a.png"}, {"click": 'dataitem ~"(You)"'}, {"type_text": "costs $5"}],
        )


class FakeFlows(Flows):
    """Steps act on a scripted 'screen': a set of visible selector strings."""

    def __init__(self, screen, effects):
        self.screen, self.effects, self.done = set(screen), effects, []
        self._on, self._handled = [], 0

    def locate(self, sel, wspec, until, timeout, offscreen=False, autoscroll=False):
        if sel.raw in self.screen:
            return 1, None
        raise WinsightError(f"{sel} not found")

    def _step(self, action, step, wspec, t_out):
        target = str(step[action])
        if self.effects.get("blocks") in self.screen and target != self.effects.get("unblock"):
            raise WinsightError("blocked by a dialog")
        self.done.append(f"{action} {target}")
        for gone in self.effects.get(target, {}).get("hides", []):
            self.screen.discard(gone)
        return f"{action} {target}", 1

    def _verify(self, step, wspec):
        return None

    def _recover(self, wspec):
        return "refreshed"


class OnHandlerTest(unittest.TestCase):
    def runner(self, screen, effects, on):
        f = FakeFlows(screen, effects)
        f._on = Flows._parse_on(on)
        f._ledger, f._sending, f._sent, f._note = [], False, False, ""
        return f

    def test_dialog_showing_before_a_step_is_handled_first(self):
        on = {'button "Discard"': [{"click": 'button "Cancel"'}]}
        f = self.runner(
            {'button "Discard"', 'button "Cancel"'}, {'button "Cancel"': {"hides": ['button "Discard"']}}, on
        )
        log = []
        self.assertEqual(f._run_once([{"click": 'button "Send"'}], None, 1.0, log, ""), 0)
        self.assertEqual(f.done, ['click button "Cancel"', 'click button "Send"'])
        self.assertTrue(any("appeared: handling it" in ln for ln in log))

    def test_a_step_blocked_by_a_dialog_is_retried_after_the_handler(self):
        on = {'window "Error"': [{"click": 'button "OK"'}]}
        f = self.runner(
            set(),
            {
                "blocks": 'window "Error"',
                "unblock": 'button "OK"',
                'button "OK"': {"hides": ['window "Error"']},
            },
            on,
        )
        f._handled = 0
        # The dialog appears only after the check before the step ran.
        real = f._handle_surprises
        calls = {"n": 0}

        def appear_then_handle(*a):
            calls["n"] += 1
            if calls["n"] == 2:
                f.screen.add('window "Error"')
            return real(*a)

        f._handle_surprises = appear_then_handle
        f.screen.add('window "Error"')
        self.assertEqual(f._run_once([{"click": 'button "Save"'}], None, 1.0, [], ""), 0)
        self.assertEqual(f.done, ['click button "OK"', 'click button "Save"'])

    def test_handlers_cannot_loop_forever(self):
        on = {'button "Retry"': [{"click": 'button "Close"'}]}  # never makes it go away
        f = self.runner({'button "Retry"'}, {}, on)
        f._run_once(
            [
                {"click": 'button "A"'},
                {"click": 'button "B"'},
                {"click": 'button "C"'},
                {"click": 'button "D"'},
                {"click": 'button "E"'},
            ],
            None,
            1.0,
            [],
            "",
        )
        self.assertEqual(sum(1 for d in f.done if "Close" in d), Flows.MAX_HANDLED)


class AbortTest(unittest.TestCase):
    """Review on PR #13: a run whose caller timed out must not keep acting."""

    def test_an_aborted_run_does_nothing_more(self):
        import threading

        f = FakeFlows({'button "OK"'}, {})
        f._on, f._handled, f._ledger, f._sending, f._sent, f._note = [], 0, [], False, False, ""
        f.abort = threading.Event()
        f.abort.set()
        with self.assertRaises(WinsightError):
            f._run_once([{"click": 'button "OK"'}], None, 1.0, [], "")
        self.assertEqual(f.done, [])


class ClipboardBytesTest(unittest.TestCase):
    def test_dropfiles_layout(self):
        b = clip.drop_files_bytes(["C:\\a.png"])
        self.assertEqual(b[:4], (20).to_bytes(4, "little"))  # offset of the names
        self.assertEqual(b[16:20], (1).to_bytes(4, "little"))  # wide (UTF-16) names
        self.assertTrue(b.endswith("C:\\a.png\0\0".encode("utf-16-le")))

    def test_missing_file_is_refused(self):
        with self.assertRaises(clip.ClipboardError):
            clip.files_to_clipboard([os.path.join(tempfile.gettempdir(), "no-such-file-winsight.png")])


if __name__ == "__main__":
    unittest.main()
