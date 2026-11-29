"""Background peek-ahead: fill the transition map while the user is away.

Run by Windows Task Scheduler every few minutes (see ``winsight-peek --install``).
Modes (--mode, default "shadow"):

* shadow:   clones of the user's apps are opened on winsight's hidden desktop
            (see shadow.py), their menus peeked, and closed. The user's screen,
            input and focus are never touched, so it runs while the user works.
* in-place: no clones; peeks the user's own windows on the real desktop, and only
            while the user is idle (visible: menus open and close on screen).
* both:     shadow first, then in-place for apps that can't be cloned.
* off:      do nothing (keeps the task installed but idle).

WINSIGHT_SHADOW=0 turns shadow cloning off everywhere (this job and explore()).
Neither mode ever presses action buttons.

    winsight-peek                         # one run (what the task does)
    winsight-peek --mode in-place --force # ignore the idle check (testing)
    winsight-peek --install [MIN] [--mode M]   # register the scheduled task
    winsight-peek --uninstall             # remove it
    winsight-peek --status                # what was cloned or skipped, and why
"""

from __future__ import annotations

import argparse
import ctypes
import msvcrt
import os
import subprocess
import sys
import time
from datetime import datetime

from . import debug_trace

debug_trace.configure()

LOG_MAX_BYTES = 200_000
TASK_NAME = "winsight peek-ahead"


def _log(msg: str) -> None:
    """Append a line to peek.log, trimming the log to its newer half once it grows past LOG_MAX_BYTES."""
    from .engine import data_dir

    path = data_dir() / "peek.log"
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.write_text(path.read_text(encoding="utf-8")[-LOG_MAX_BYTES // 2 :], encoding="utf-8")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


def _session_locked() -> bool:
    """Is the screen locked (the input desktop can't be switched to)?"""
    user32 = ctypes.windll.user32
    hdesk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not hdesk:
        return True
    try:
        return not user32.SwitchDesktop(hdesk)
    finally:
        user32.CloseDesktop(hdesk)


def _screensaver_running() -> bool:
    """Is the screensaver on?"""
    running = ctypes.c_bool(False)
    ctypes.windll.user32.SystemParametersInfoW(0x0072, 0, ctypes.byref(running), 0)
    return running.value


MODES = ("shadow", "in-place", "both", "off")


def shadow_enabled() -> bool:
    """May the background explorer use the hidden desktop (WINSIGHT_SHADOW, on by default)?"""
    return os.environ.get("WINSIGHT_SHADOW", "1") != "0"


def run_once(
    idle_min: float,
    max_windows: int,
    per_window: int,
    stale_days: float,
    budget_sec: float,
    force: bool,
    in_place: bool = False,
    shadow: bool = True,
) -> str:
    """One background pass: learn menus on the hidden desktop, or in place while the person is away."""
    if _session_locked():
        return "skip: session locked"
    t0 = time.time()
    msgs = []
    if not shadow or not shadow_enabled():
        if not in_place:
            return "skip: shadow cloning is off (WINSIGHT_SHADOW=0 or --mode off) and in-place isn't on"
        return _in_place_step(idle_min, max_windows, per_window, stale_days, budget_sec, force, t0)

    # 1. Shadow desktop: clones of the user's apps on a hidden desktop. Never visible,
    #    never sends input, so it runs whether or not the user is active.
    from .engine import Policy, _pid_of, _top_windows, process_path
    from .shadow import Shadow

    policy = Policy()
    shadow = Shadow()
    paths: list[str] = []
    for h in _top_windows():
        p = process_path(_pid_of(h))
        if p and p not in paths and not policy.blocked(os.path.basename(p)):
            paths.append(p)
    due = [
        p
        for p in paths
        if shadow.state.get(p.lower(), {}).get("cloneable") is not False and shadow.due(p, stale_days)
    ]
    from .learn import idle_seconds

    peeks = 0
    for p in due[:max_windows]:
        if time.time() - t0 > budget_sec:
            break
        # Apps that haven't proven they stay on the shadow desktop are only tried while
        # the user is idle (--force tries them anyway, for testing).
        peeks += shadow.explore_app(p, per_window, _log, idle=None if force else idle_seconds())
    if due:
        msgs.append(f"shadow: {peeks} peeks across {min(len(due), max_windows)} apps")

    # 2. Optional in-place peeking of apps that can't be cloned (visible; idle only).
    if in_place:
        msgs.append(_in_place_step(idle_min, max_windows, per_window, stale_days, budget_sec, force, t0))
    if not msgs:
        blocked = [p for p in paths if shadow.state.get(p.lower(), {}).get("cloneable") is False]
        recent = len(paths) - len(blocked) - len(due)
        return (
            f"skip: nothing new to explore ({len(paths)} apps open: {len(blocked)} can't be copied safely "
            f"(e.g. {', '.join(os.path.basename(p) for p in blocked[:3]) or 'none'}), {recent} explored in "
            f"the last {stale_days:g} days). What you do in those apps is still learned as you use them."
        )
    return f"done in {time.time() - t0:.1f}s: " + "; ".join(msgs)


def _in_place_step(idle_min, max_windows, per_window, stale_days, budget_sec, force, t0) -> str:
    """Explore the person's own windows, but only after they have been idle long enough."""
    from .learn import idle_seconds

    idle = idle_seconds()
    if force or idle >= idle_min * 60:
        return _in_place(max_windows, per_window, stale_days, budget_sec - (time.time() - t0), force)
    return f"in-place skipped: user active ({idle:.0f}s idle)"


def _in_place(max_windows: int, per_window: int, stale_days: float, budget_sec: float, force: bool) -> str:
    """Peek at the closed menus of the open windows, within the time budget."""
    from uiautomation import uiautomation as _ua

    _ua._AutomationClient._instance = None  # a UIA client for this (user-desktop) thread

    from .engine import Engine, WinsightError, _proc_of, _top_windows, user32
    from .learn import Explorer, Learner

    engine = Engine()
    learner = Learner()
    engine.learner = learner
    explorer = Explorer(engine, learner)
    t0 = time.time()
    peeked = windows = 0
    for hwnd in _top_windows():
        if windows >= max_windows or time.time() - t0 > budget_sec:
            break
        if user32.IsIconic(hwnd) or engine.policy.blocked(_proc_of(hwnd)):
            continue
        windows += 1
        try:
            out = explorer.explore(
                engine.reg.wid(hwnd), per_window, stale_days=stale_days, require_idle=0 if force else 30
            )
        except WinsightError as e:
            _log(f"  in-place {_proc_of(hwnd)}: {e}")
            continue
        peeked += sum(1 for line in out.splitlines() if line.startswith("peek "))
        if "stopped: the user" in out or "not exploring" in out:
            return f"in-place stopped early (user returned) after {peeked} peeks"
    return f"in-place: {peeked} peeks across {windows} windows"


def _install(every_min: int, mode: str = "shadow") -> str:
    """Register the scheduled task that runs a background pass every few minutes."""
    exe = sys.executable
    pyw = exe.replace("python.exe", "pythonw.exe")
    tr = f'"{pyw}" -m winsight.background --mode {mode}'
    cmd = [
        "schtasks",
        "/Create",
        "/F",
        "/SC",
        "MINUTE",
        "/MO",
        str(every_min),
        "/TN",
        TASK_NAME,
        "/TR",
        tr,
        "/IT",
        "/RL",
        "LIMITED",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return (r.stdout + r.stderr).strip()


def _uninstall() -> str:
    """Remove the scheduled task."""
    r = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
    return (r.stdout + r.stderr).strip()


def main(argv: list[str] | None = None) -> None:
    """Command line for winsight-peek: run once, install, uninstall or show status."""
    ap = argparse.ArgumentParser(
        prog="winsight-peek", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--idle-min", type=float, default=3.0, help="required idle minutes (default 3)")
    ap.add_argument("--max-windows", type=int, default=6)
    ap.add_argument("--per-window", type=int, default=6, help="max menus peeked per window")
    ap.add_argument("--stale-days", type=float, default=7.0, help="re-peek entries older than this")
    ap.add_argument("--budget-sec", type=float, default=60.0, help="stop after this many seconds")
    ap.add_argument("--force", action="store_true", help="ignore the idle checks (testing)")
    ap.add_argument(
        "--mode",
        choices=MODES,
        default=None,
        help="shadow (default): hidden-desktop clones only; in-place: your own windows, "
        "visibly, only when idle; both; off",
    )
    ap.add_argument("--in-place", action="store_true", help="same as --mode both")
    ap.add_argument(
        "--install",
        type=int,
        nargs="?",
        const=10,
        metavar="MINUTES",
        help="register a scheduled task running every MINUTES (default 10)",
    )
    ap.add_argument("--uninstall", action="store_true", help="remove the scheduled task")
    ap.add_argument("--allow", metavar="APP.EXE", help="allow cloning this app onto the shadow desktop")
    ap.add_argument("--status", action="store_true", help="show which apps are cloned or skipped, and why")
    ap.add_argument("--debug", action="store_true", help="trace Python function calls to a local JSONL file")
    ap.add_argument("--debug-log", help="debug log file (with --debug)")
    args = ap.parse_args(argv)
    debug_trace.configure(argv)

    mode = args.mode or ("both" if args.in_place else "shadow")
    if args.install:
        print(_install(args.install, mode))
        return
    if args.uninstall:
        print(_uninstall())
        return
    if args.allow:
        from .shadow import Shadow

        print(Shadow().allow(args.allow))
        return
    if args.status:
        from .shadow import Shadow

        st = Shadow().state
        for k, v in sorted(st.items()):
            if k.startswith("_"):
                if isinstance(v, (list, tuple, set)):
                    print(f"allowed: {', '.join(v)}")
            else:
                mode = "cloned" if v.get("cloneable") else "skipped"
                when = f", last {v['explored']}, {v.get('peeks', 0)} peeks" if v.get("explored") else ""
                print(f"{os.path.basename(k)}: {mode} ({v.get('reason', '')}{when})")
        return

    from .engine import data_dir

    # Held open for the whole run (closed in the finally below): a second run sees the lock and exits.
    lock = open(data_dir() / "peek.run.lock", "a+b")  # noqa: SIM115
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return  # another run is still going
    try:
        if mode == "off":
            result = "skip: --mode off"
        else:
            result = run_once(
                args.idle_min,
                args.max_windows,
                args.per_window,
                args.stale_days,
                args.budget_sec,
                args.force,
                in_place=mode in ("in-place", "both"),
                shadow=mode in ("shadow", "both"),
            )
    except Exception as e:  # never crash silently in the background
        result = f"error: {type(e).__name__}: {e}"
    finally:
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        lock.close()
    # Log every outcome, but a repeated skip only when its reason changes (not 144 lines a day).
    from .engine import data_dir

    last_file = data_dir() / "peek.last"
    try:
        last = last_file.read_text(encoding="utf-8")
    except OSError:
        last = ""
    if not result.startswith("skip") or result != last:
        _log(result)
        try:
            last_file.write_text(result, encoding="utf-8")
        except OSError:
            pass
    if sys.stdout is not None:
        print(result)


if __name__ == "__main__":
    main()
