"""Read the range of a uniquely identified, visible Win32 plain EDIT. No input."""
import ctypes as C
import re

from desktop_hit import _read_hit, _recheck_point
from desktop_inventory import _Win32, _function, _provider, _read_owner
from desktop_lifecycle import _Watch
from desktop_placement import _physical
from desktop_points import _fixed_frame
from desktop_series import _fields
from desktop_task import TaskError, _native_error, check


def _indices(text, packed):
    """EM_GETSEL packs UTF-16 offsets. Neither orientation nor focus can be inferred."""
    check(type(packed) is int and 0 <= packed < 0xffffffff, "selection unavailable", "unavailable")
    start, end = packed & 0xffff, packed >> 16
    units = text.encode("utf-16-le")
    check(start <= end <= len(units)//2, "selection outside the expected field", "window_changed")

    def convert(pos):
        try:
            offset = len(units[:pos*2].decode("utf-16-le"))
        except UnicodeError:
            raise TaskError("unavailable", "selection splits a surrogate pair") from None
        check(not 0 < offset < len(text) or text[offset-1:offset+1] != "\r\n",
              "selection splits a line break", "unavailable")
        return offset

    return dict(start=convert(start), end=convert(end), start_utf16=start, end_utf16=end,
                collapsed=start == end)


def _range(source, win, child, number, remaining):
    if not isinstance(source, _Win32):
        return source.edit_selection(win.scope, child, number, remaining)
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    hwnd, u32 = C.c_void_p, C.c_uint32
    title = _function(user, "GetClassNameW", C.c_int, hwnd, C.c_wchar_p, C.c_int)
    wide = _function(user, "IsWindowUnicode", C.c_int, hwnd)
    style = _function(user, "GetWindowLongPtrW", C.c_ssize_t, hwnd, C.c_int)
    parent = _function(user, "GetAncestor", hwnd, hwnd, u32)
    control = _function(user, "GetDlgCtrlID", C.c_int, hwnd)
    send = _function(user, "SendMessageTimeoutW", C.c_ssize_t, hwnd, u32, C.c_size_t, C.c_ssize_t,
                     u32, u32, C.POINTER(C.c_size_t))

    def validate():
        remaining()
        pair, _ = _read_owner(win.task, source, child)
        name = C.create_unicode_buffer(32)
        check(pair == (win.scope[2], win.scope[4]) and parent(child, 2) == win.hwnd
              and control(child) == number, "field owner changed", "window_changed")
        check(title(child, name, len(name)) == 4 and name.value.lower() == "edit" and wide(child)
              and source.enabled(child) and source.visible(child),
              "ordinary Unicode EDIT required", "unavailable")
        flags = style(child, -16)
        check(flags & 0x40000000 and not flags & 0x820,  # WS_CHILD, ES_READONLY, ES_PASSWORD
              "protected or read-only editor", "permission")

    def read(message):
        result = C.c_size_t()
        validate()
        # Neither message carries a pointer into another process. Bound the call and
        # require successful transport even when the message result itself is zero.
        budget = remaining()
        C.set_last_error(0)
        ok = send(child, message, 0, 0, 0x23, budget, C.byref(result))
        error = C.get_last_error()
        remaining()
        check(ok, "selection query failed", {5: "permission", 1460: "timeout"}.get(error, "unavailable"))
        return result.value

    check(read(0x00D2) == 0, "masked editor", "permission")  # EM_GETPASSWORDCHAR
    selection = read(0x00B0)  # EM_GETSEL
    check(read(0x00D2) == 0, "editor became masked", "permission")
    validate()
    return selection


def selection(win, where, expected, plain, timeout_ms):
    """Return offsets only. No persistent proof, grant, text, or action reference."""
    task = win.task
    watch = _Watch(task, timeout_ms)
    check(win._exact and win.title and win.hwnd in task._inventory_classes,
          "bind an exact inventory window first", "unavailable")
    check(plain is True and type(where) is dict and set(where) == {"role", "id"} and where["role"] == "textfield"
          and type(where["id"]) is str and re.fullmatch(r"[1-9][0-9]{0,9}", where["id"])
          and int(where["id"]) <= 0x7fffffff, "require a plain EDIT with a numeric ID", "unsupported")
    check(type(expected) is str and len(expected) <= 65534 and "\0" not in expected
          and "\ufffc" not in expected and not re.search(r"[\ud800-\udfff]", expected)
          and len(expected.encode("utf-16-le")) <= 2*65534, "require exact plain text")
    where = dict(where)
    source = _provider(task)

    def sample():
        hit = _read_hit(win, source, where, None, "screen", watch)
        frame, path = hit[:2]
        require(frame[3])
        child, pair = frame[1]
        check(type(child) is int and 0 < child < 1 << 64 and child not in (win.hwnd, 0xffff)
              and pair == (win.scope[2], win.scope[4]), "wrong editor owner", "window_changed")
        view = win.latest
        check(view and view._current(), "expired control", "window_changed")
        row = view._values(path)
        check(row["editable"] and row["automation_id"] == where["id"]
              and row["id_kind"] == "automation_id" and "SetValue" in row["actions"]
              and not view._nodes[path].get("children") and not row["truncated"],
              "plain text field required", "unavailable")
        check(row["value"] == expected or row["value"] is None and not expected,
              "field content changed", "window_changed")
        field, = _fields(win, [dict(id=where["id"], name=row["name"], within=None)],
                         before_read=watch.remaining)
        check(field["value"] == expected, "local field content changed", "window_changed")
        offsets = _indices(expected, _range(source, win, child, int(where["id"]), watch.remaining))
        _recheck_point(win, source, hit, watch)
        check(view._current(), "editor observation changed", "window_changed")
        return hit, field["proof"], offsets

    try:
        with watch, task.timed("selection"), _physical(source), _fixed_frame(win) as require:
            first = sample()
            second = sample()
            check(first == second, "editor or selection changed", "window_changed")
            watch.remaining()
        return dict(second[-1], status="observed", delivery="not_sent", samples=2)
    except BaseException as exc:
        task._invalidate_observations(None if watch.signal else win.hwnd)
        if not isinstance(exc, Exception) or isinstance(exc, TaskError):
            raise
        raise TaskError(_native_error(exc), "cannot verify plain editor selection") from None
