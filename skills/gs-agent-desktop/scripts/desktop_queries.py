"""One-shot, read-only commands on top of the existing task and observation boundaries."""
from __future__ import annotations

import math
import re
import time

from desktop_task import DEFAULT_FIELDS, EXPECT_FIELDS, TaskError, View, _creation_stamp, _timeout, check


PROPERTIES = ("role", "title", "value", "text", "states", "bounds")
STATES = ("checked", "enabled", "expanded", "focused", "selected", "visible")


def _flag(node, row, name):
    # No binary answer from an indeterminate checkbox or absent evidence.
    states = node.get("states")
    if not isinstance(states, list) or not all(type(k) is str for k in states):
        return None
    if name == "visible":
        # Bounds may remain after an element is hidden. A positive
        # visibility label cannot override offscreen/hidden ancestry.
        positive = "visible" in states or node.get("visible") is True
        negative = not row["visible"] or node.get("visible") is False
        if negative:
            return None if positive else False
        return True if row["bounds"] is not None else None
    if name == "checked" and {"mixed", "indeterminate", "partially_checked"}.intersection(states):
        return None
    opposite = {"enabled":"disabled", "checked":"unchecked", "expanded":"collapsed",
                "focused":"unfocused", "selected":"unselected"}[name]
    facts = set()
    if name in states:
        facts.add(True)
    if opposite in states:
        facts.add(False)
    if type(node.get(name)) is bool:
        facts.add(node[name])
    if len(facts) == 1:
        return facts.pop()
    if not facts and name in ("focused", "selected"):
        return False
    return None


def _property(view, where, key, predicate):
    view._require_global()
    check(not view.partial, "incomplete observation", "unavailable")
    matches = view._find(where)
    check(len(matches) == 1, "need one target", "ambiguous" if matches else "missing")
    path, = matches
    check(path not in view._redacted, "protected target", "permission")
    node, row = view._nodes[path], view._values(path)
    if predicate:
        answer = _flag(node, row, key)
        return dict(property=key, result=answer, applicable=answer is not None, source="snapshot")
    if key == "text":
        order = ("value", "name") if row["role"] in ("textfield", "textbox", "combobox", "textarea") else ("name", "value")
        value = next((node[k] for k in order if type(node.get(k)) is str and node[k].strip()), None)
    elif key == "title":
        value = node.get("name")
    elif key == "states":
        value = row[key] if isinstance(node.get("states"), list) else None
    else:
        value = row[key]
    check(value is not None, "property unavailable", "unavailable")
    if key in ("role", "title", "value", "text"):
        check(type(value) is str, "not a text property", "unavailable")
    if key == "states":
        check(all(type(v) is str for v in value), "invalid state", "unavailable")
    result = dict(property=key, value=value, source="snapshot")
    if key == "bounds":
        result["live"] = False
    return result


def _exact_record(target):
    check(type(target) is dict and all(type(target.get(k)) is str and target[k]
                                      for k in ("app", "title", "inventory_class", "window_id", "process_instance"))
          and all(type(target.get(k)) is int and 0 < target[k] <= 0xffffffff for k in ("pid","thread_id")),
          "require an exact inventory record")
    check(re.fullmatch(r"w-[1-9][0-9]{0,9}", target["window_id"])
          and int(target["window_id"][2:]) <= 0xffffffff
          and re.fullmatch(r'[^/\\:*?"<>|\x00-\x1f]+\.exe', target["app"], re.I)
          and _creation_stamp(target["process_instance"]) is not None
          and not any("\0" in target[k] for k in ("inventory_class", "title")),
          "invalid inventory identity")


def observe(task, command, target, *, where=None, key=None, fields=DEFAULT_FIELDS,
            limit=50, depth=16, timeout_ms=3000):
    """Use an exact inventory record, never a reference from a different process."""
    end = time.perf_counter() + _timeout(timeout_ms)/1000

    def budget():
        remaining = end - time.perf_counter()
        check(remaining > 0, "query deadline", "timeout")
        return math.ceil(remaining*1000)

    check(command in ("snapshot", "find", "get", "is"), "unknown query", "unsupported")
    _exact_record(target)
    check(type(depth) is int and 1 <= depth <= 64 and type(limit) is int and 1 <= limit <= 200,
          "invalid depth or limit")
    query = {} if where is None else where
    View._validate(query)
    check(command == "snapshot" or query, "provide an exact selector")
    check(type(fields) in (tuple,list) and fields and len(fields) <= len(EXPECT_FIELDS)
          and all(type(k) is str and k in EXPECT_FIELDS for k in fields)
          and len(set(fields)) == len(fields), "invalid projection")
    if command == "get":
        check(key in PROPERTIES, "invalid property")
    elif command == "is":
        check(key in STATES, "invalid predicate")
    else:
        check(key is None, "property not supported")
    budget()
    window = task.attach_exact(target, depth=depth)
    view = window.inspect(timeout_ms=budget())
    if command in ("get","is"):
        result = _property(view, query, key, command == "is")
    else:
        result = view.query(query, fields=fields, limit=limit)
        result.update(virtualized=view.virtualized, complete=view.complete, scope="one_observation")
    window._dispatch_identity()
    context = window._interaction_context()
    if context is None or context != task._observation_contexts.get(window.hwnd):
        task._invalidate_observations()
        raise TaskError("input_conflict", "interaction changed during observation")
    check(view._current(), "observation expired", "window_changed")
    budget()
    return result


def _surface_rows(window, report, titles):
    """Keep independent classifications on one HWND and keep unread kinds explicit."""
    pid = window.scope[2]
    check(type(report) is dict and report.get("scope") == "process"
          and type(report.get("pid")) is int and report["pid"] == pid
          and report.get("owner_window") is None
          and type(report.get("items")) is list, "invalid surface scope", "unavailable")
    rows = []
    seen = set()
    for raw in report["items"]:
        check(type(raw) is dict and type(raw.get("pid")) is int and raw["pid"] == pid,
              "surface process changed", "window_changed")
        key, kind = raw.get("surface_id"), raw.get("kind")
        check(type(key) is str and re.fullmatch(r"w-[1-9][0-9]{0,19}", key)
              and int(key[2:]) < 1 << 64 and type(kind) is str
              and kind in ("window", "sheet", "focused", "popover", "menu"),
              "invalid surface metadata", "unavailable")
        check((key,kind) not in seen, "duplicate surface classification", "ambiguous")
        seen.add((key,kind))
        title, count, unread = raw.get("title"), raw.get("item_count"), raw.get("unclassified")
        check((title is None or (type(title) is str and "\0" not in title))
              and (count is None or type(count) is int and count >= 0)
              and type(unread) is list and all(k in ("menu","sheet") for k in unread),
              "unreadable surface metadata", "unavailable")
        if key == window.scope[0] and kind == "window" and title is not None:
            check(title == window.title, "surface document changed", "window_changed")
        row = {"id": key, "type": kind}
        if count is not None:
            row["item_count"] = count
        if unread:
            row["unclassified"] = list(unread)
        if titles and title is not None:
            row["title"] = title
        rows.append(row)
    return dict(scope="process", pid=pid, surfaces=rows)


def list_surfaces(task, target, *, titles=False, timeout_ms=3000):
    """One exact anchor selects a process. Listing a surface never grants an action."""
    from desktop_lifecycle import _Watch
    watch = _Watch(task, timeout_ms)
    _exact_record(target)
    check(type(titles) is bool, "explicit title projection required")
    window = None
    try:
        with watch:
            watch.remaining()
            window = task.attach_exact(target)
            watch.remaining()
            data = _surface_rows(window, window.process_surfaces(), titles)
            watch.remaining()
            window._dispatch_identity()
            watch.remaining()
        return data
    except BaseException:
        if watch.signal:
            task._invalidate_observations()
        elif window is not None:
            task._invalidate_observations(window.hwnd)
        raise
