"""Plan or apply independent semantic actions in one known, stable Windows window."""
import ctypes as C
from functools import cache
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))


CONTROLS = {"click": ("button", "Click"), "check": ("checkbox", "Toggle"),
            "uncheck": ("checkbox", "Toggle")}


def require(condition, message):
    if not condition:
        raise ValueError(message)


class _GuiThreadInfo(C.Structure):
    _fields_ = [("size", C.c_uint32), ("flags", C.c_uint32),
                ("active", C.c_void_p), ("focus", C.c_void_p), ("capture", C.c_void_p),
                ("menu", C.c_void_p), ("move", C.c_void_p), ("caret", C.c_void_p),
                ("rect", C.c_int32 * 4)]


@cache
def _window_queries():
    user = C.WinDLL("user32", winmode=0x800)
    thread = user.GetWindowThreadProcessId
    thread.argtypes = (C.c_void_p, C.POINTER(C.c_uint32))
    thread.restype = C.c_uint32
    child = user.GetWindow
    child.argtypes = (C.c_void_p, C.c_uint32)
    child.restype = C.c_void_p
    info = user.GetGUIThreadInfo
    info.argtypes = (C.c_uint32, C.POINTER(_GuiThreadInfo))
    info.restype = C.c_int32
    return thread, child, info


def check_background_window(window):
    # A native child press can activate an inactive top-level window even
    # through a semantic action. Ask the target thread, never move focus.
    hwnd = int(window[2:])
    require(0 < hwnd <= 0xffffffff, "invalid window handle")
    thread, child, info = _window_queries()
    tid = thread(hwnd, None)
    require(tid, "window closed before action")
    if child(hwnd, 5):  # GW_CHILD. Windowless providers keep the normal policy.
        state = _GuiThreadInfo(C.sizeof(_GuiThreadInfo))
        require(info(tid, C.byref(state)), "cannot check target thread activity")
        require(state.active == hwnd, "inactive native window may take focus")


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def omitted_children(node):
    """A complete walk can still stop presenting descendants at its depth limit."""
    if node.get("subtree_truncated"):
        return True
    if "children_count" not in node:
        return False
    count = node["children_count"]
    return type(count) is not int or count != len(node.get("children", ()))


def scoped_nodes(snap, window, app):
    """Consume the whole iterator before trusting any match or count."""
    owner = snap.get("window")
    require(isinstance(owner, dict) and owner.get("id") == window, "snapshot window mismatch")
    require(snap.get("app") == app, "snapshot app mismatch")
    require(not snap.get("identity_unproven"), "incomplete snapshot (identity unproven)")
    require(not snap.get("truncated"), "incomplete snapshot (truncated)")
    require(snap.get("complete") is True, "incomplete snapshot")
    for node in walk(snap["tree"]):
        require(not omitted_children(node), "incomplete snapshot (unexpanded subtree)")
        yield node


def is_virtualized(record):
    return (record.get("virtualized") is True or record.get("visible_only") is True
            or not {"virtualized","virtualizing"}.isdisjoint(record.get("states") or ()))


def background_risk(role, name, states, actions, verb):
    """Known foreground effects only. Never infer OS permissions from UIA."""
    role = role.lower().replace("_", "")
    # Windows disclosure.rs (1.4.1): only tree items expand inline.
    # Collapse is not an expand. A named native combo selection can avoid
    # opening the list, but the snapshot cannot prove that implementation.
    if verb == "right_click" or (role in {"menu", "menubar", "menuitem"} and
                                verb in {"click", "check", "uncheck", "expand", "select"}):
        return "shows_menu"
    if verb == "expand" and (role != "treeitem" or "haspopup" in states):
        return "opens_popup"
    if verb == "select" and "collapsed" in states and "haspopup" in states:
        return "opens_popup"
    # Also guard the popup and dialog indications used by upstream's newer
    # foreground_effect.rs. They are positive vetoes, not proof of safety.
    if verb == "click" and ("haspopup" in states or role in {"combobox", "menubutton", "splitbutton"}
                            or (role != "treeitem" and "Expand" in actions)):
        return "opens_popup"
    if verb in {"click", "check", "uncheck", "mixed"} and name.rstrip().endswith(("...", "…")):
        return "opens_dialog"


def resolve_targets(snap, window, app, actions, *, native_tristate=False):
    """Validate the whole observation before preparing any action."""
    sid = snap["snapshot_id"]
    require(re.fullmatch(r"s[a-z0-9]+", sid), "invalid snapshot id")
    kinds = {**CONTROLS, "mixed": ("checkbox", "Toggle")} if native_tristate else CONTROLS
    targets = {(kinds[cmd][0], name): [] for cmd, name in actions}
    require(not is_virtualized(snap), "virtualized snapshot cannot prove a unique name")
    for node in scoped_nodes(snap, window, app):
        require(not is_virtualized(node), "virtualized rows cannot prove a unique name")
        key = (node.get("role"), node.get("name"))
        if key in targets:
            targets[key].append(node)
    seen, jobs, results = set(), [], []
    for i, (cmd, name) in enumerate(actions):
        role, capability = kinds[cmd]
        matches = targets[role, name]
        require(len(matches) == 1, f"target {i}: missing or ambiguous")
        node = matches[0]
        ref = node.get("ref_id", "")
        require(re.fullmatch(rf"@{sid}:e[0-9]+", ref) and ref not in seen,
                f"target {i}: missing, stale or repeated ref")
        seen.add(ref)
        states = node.get("states", [])
        available = node.get("available_actions", [])
        require(isinstance(available, list) and capability in available and isinstance(states, list)
                and not {"disabled", "offscreen", "hidden"}.intersection(states)
                and (not {"mixed", "indeterminate"}.intersection(states)
                     or (native_tristate and role == "checkbox" and "checked" not in states)),
                f"target {i}: unavailable or indeterminate")
        risk = background_risk(role, name, states, available, cmd)
        require(not risk, f"target {i}: policy_denied ({risk})")
        # An absent state list alone does not prove that a checkbox is clear.
        if cmd == "check" and "checked" in states:
            results.append("observed_checked")
        else:
            jobs.append((i, cmd, ref))
            results.append("planned")
    return jobs, results


def outcome(cmd, data):
    require(data["action"] == ("toggle" if cmd == "mixed" else cmd), "wrong action")
    delivery = data["disposition"]["delivery"]
    if cmd == "click":
        require(delivery in ("delivered_verified", "delivered_unverified"), "uncertain click")
        return "verify_effect"
    post = data["post_state"]
    states = post.get("states", [])
    already = delivery == "not_delivered" and any(
        step.get("label") == "AlreadyInState" and step.get("outcome") == "skipped"
        and step.get("verified") is True for step in data.get("steps", []))
    require((delivery == "delivered_verified" or already) and post["role"] == "checkbox"
            and post["enabled"] is True and post["offscreen"] is False and isinstance(states, list)
            and bool({"mixed", "indeterminate"}.intersection(states)) == (cmd == "mixed")
            and ("checked" in states) == (cmd == "check"), "unconfirmed checkbox state")
    if cmd == "mixed" and not already and any(
            step.get("label") == "Win32.ManualMixedControlOnly" for step in data.get("steps", [])):
        return "control_state_only"
    return "already_in_state" if already else "state_verified"


def perform(pid, window, app, actions, *, apply=False, independent=False):
    """Use the bundled adapter for one preflighted group. Never resolve a new target mid-group."""
    from desktop_task import DesktopTask

    report = {"apply": apply is True, "results": []}
    dispatch = False
    try:
        require(type(apply) is bool and type(independent) is bool, "flags must be booleans")
        require(type(pid) is int and 0 < pid <= 0xffffffff, "expected a process ID")
        require(isinstance(actions, (tuple, list)) and 1 <= len(actions) <= 8
                and all(isinstance(pair, (tuple, list)) and len(pair) == 2 for pair in actions),
                "expected 1 to 8 action pairs")
        actions = tuple((cmd, name) for cmd, name in actions)
        require(len(actions) == 1 or independent, "confirm independent actions with --independent")
        require(all(cmd in CONTROLS and isinstance(name, str) and name.strip() for cmd, name in actions),
                "invalid action or name")
        with DesktopTask(write=apply) as task:
            w = task.window(window, app, pid)
            api = task.backend.native
            snap = api._read("snapshot", api._observe_window, w.hwnd)
            w.verify()
            jobs, results = resolve_targets(snap, window, app, actions)
            report["results"] = results
            if apply and jobs:
                with w._guard(False) as guard:
                    for i, cmd, ref in jobs:
                        check_background_window(window)
                        guard()
                        results[i] = "unknown"
                        dispatch = True
                        results[i] = outcome(cmd, api._send_control(cmd, ref, w.hwnd, pid))
                        guard()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, C.ArgumentError) as exc:
        report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        report["recheck_before_retry"] = dispatch
    return report


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--window-id", required=True)
    parser.add_argument("--app", required=True, help="Exact app field in the window snapshot")
    parser.add_argument("--action", action="append", nargs=2, required=True,
                        metavar=("click|check|uncheck", "EXACT_NAME"))
    parser.add_argument("--independent", action="store_true", help="No step depends on earlier effects")
    parser.add_argument("--apply", action="store_true", help="Send actions (default: only inspect)")
    args = parser.parse_args()
    report = perform(args.pid, args.window_id, args.app, args.action,
                     apply=args.apply, independent=args.independent)
    print(json.dumps(report))
    return 2 if "error" in report else 0


if __name__ == "__main__":
    raise SystemExit(main())
