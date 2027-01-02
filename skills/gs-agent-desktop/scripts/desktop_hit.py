"""Read-only physical pixel and same-element UI Automation checks."""
from contextlib import ExitStack
import ctypes as C
from uuid import UUID

from desktop_identity import _function, _INT, _PTR, _read, _release, _runtime, runtime_chain
from desktop_inventory import _Win32, _provider, _require_main
from desktop_lifecycle import _Watch
from desktop_placement import _displays, _frame, _physical, _rect
from desktop_points import _Point, _client, _contains, _fixed_frame, _hit, _sample
from desktop_task import BLOCKED, TaskError, _ancestors, _native_error, check


def _element_at(pid, screen, remaining):
    """Only PID, enabled/protected flags and runtime ID. No element text."""
    remaining()
    com = C.WinDLL("ole32", winmode=0x800)
    ole = C.WinDLL("oleaut32", winmode=0x800)
    with ExitStack() as release:
        hr = _function(com, "CoInitializeEx", _INT, _PTR, _INT)(None, 0)
        if hr >= 0:
            release.callback(_function(com, "CoUninitialize", None))
        else:
            check(hr == -2147417850, "cannot initialize UI Automation", "unavailable")
        client = _PTR()
        create = _function(com, "CoCreateInstance", _INT, _PTR, _PTR, _INT, _PTR, C.POINTER(_PTR))
        cls = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
        iid = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
        check(create(cls, None, 1, iid, C.byref(client)) >= 0 and client,
              "cannot create UI Automation client", "unavailable")
        release.callback(_release, client)
        remaining()
        # IUIAutomation::ElementFromPoint takes a POINT by value, in physical screen pixels.
        obj = _read(client, 7, _PTR, (_Point(*screen),))
        check(obj, "no element at the physical point", "unavailable")
        release.callback(_release, obj)
        check(_read(obj, 20, _INT) == pid, "point has a different owner", "unavailable")
        check(_read(obj, 28, _INT) and not _read(obj, 35, _INT),
              "point is disabled or protected", "unavailable")
        remaining()
        return _runtime(ole, obj)


def _proof(source, w, item, screen, remaining):
    if not isinstance(source, _Win32):
        return source.element_hit(w.scope, item, screen, remaining)
    chain = runtime_chain(w.hwnd, w.scope[2], item["automation_id"], item["name"], remaining)
    return chain, _element_at(w.scope[2], screen, remaining)


def _recheck_point(w, source, result, watch):
    """UIA can block. Keep the original point and veto a changed projection or hit."""
    watch.remaining()
    position, owner, screens, area, client, normal = result[0]
    with _require_main(w.task, w.hwnd):
        w._dispatch_identity()
        check(_displays(w) == screens, "display changed during element lookup", "window_changed")
        frame, restored = _frame(source, w.hwnd)
        check(_rect(frame) == area and restored == normal and _client(source, w.hwnd) == client,
              "frame changed during element lookup", "window_changed")
        check(_hit(source, w, position) == (position["hit"], owner),
              "point no longer reaches the same window", "window_changed")
        w.verify()
        check(_displays(w) == screens, "display changed during point recheck", "window_changed")
    watch.remaining()


def _read_hit(w, source, where, point, space, watch):
    view = w.inspect(timeout_ms=watch.remaining())
    view._require_global()
    matches = view._find(where)
    check(not view.partial, "incomplete observation", "unavailable")
    check(len(matches) == 1, "require one target", "ambiguous" if matches else "missing")
    path, = matches
    item = view._values(path, ("automation_id","role","name","visible","states","bounds","ref_id"))
    key = item["automation_id"]
    selector = {"id":key} if key else {"name":item["name"]}
    check((key or item["name"]) and view._find(selector) == (path,),
          "require an independent unique control key", "unavailable")
    check(item["ref_id"] and item["visible"] and not BLOCKED.intersection(item["states"])
          and path not in view._redacted, "target is not a visible unprotected element", "unavailable")
    check(not any(BLOCKED.intersection(parent.get("states", ())) for parent in _ancestors(view._nodes, path)),
          "control has an inactive ancestor", "unavailable")
    view._ref(path)
    rect = _rect(item["bounds"])
    left, top, width, height = rect
    x, y = (left + width//2, top + height//2) if point is None else point
    projected = _sample(w, source, watch, space, x, y)
    position, owner = projected[:2]
    screen = position["screen"]
    check(position["client"] is not None and _contains(rect, *screen),
          "point outside client control", "policy_denied")
    check(position["hit"] == "inside_window" and owner, "physical window hit not proven", "unavailable",
          evidence=position["hit"])
    chain, observed = _proof(source, w, item, screen, watch.remaining)
    check(type(chain) is tuple and 2 <= len(chain) <= 65 and
          all(type(r) is tuple and 1 <= len(r) <= 128 and all(type(i) is int for i in r) for r in chain)
          and len(set(chain)) == len(chain) and chain[-1] == observed,
          "physical control hit not proven", "unavailable", evidence="physical_hit_unverified")
    check(view._current(), "control observation expired", "window_changed")
    watch.remaining()
    return projected, path, item["role"], item["automation_id"], item["name"], rect, chain


def _arguments(w, where, point, space):
    check(w._exact and w.title and w.hwnd in w.task._inventory_classes,
          "bind an exact inventory window first", "unavailable")
    check(type(where) is dict and where, "need a stable selector")
    check(type(space) is str and space in ("screen","window","client"), "unknown coordinate space")
    check((point is None and space == "screen") or
          (type(point) in (list,tuple) and len(point) == 2
           and all(type(v) is int and -(2**31) <= v < 2**31 for v in point)),
          "provide a physical point or use the screen-space center")


def hit_test(w, where, point, space, timeout_ms):
    """Check a selector against a pixel twice. Never create a transferable dispatch grant."""
    watch = _Watch(w.task, timeout_ms)
    _arguments(w, where, point, space)
    source = _provider(w.task)
    try:
        with watch, w.task.timed("control_hit"), _physical(source), _fixed_frame(w) as require:
            first = _read_hit(w, source, where, point, space, watch)
            require(first[0][3])
            second = _read_hit(w, source, where, point, space, watch)
            check(first == second, "control or hit changed between samples", "window_changed")
            _recheck_point(w, source, second, watch)
        return dict(second[0][0], hit="same_control", samples=2)
    except (OSError, ValueError, C.ArgumentError) as exc:
        w.task._invalidate_observations(w.hwnd)
        if isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "physical hit check failed") from None
