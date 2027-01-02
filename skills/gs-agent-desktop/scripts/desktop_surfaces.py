"""Read-only attribution. A process, title, or a UIA kind alone does not prove ownership."""
import ctypes as C
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

from desktop_inventory import _Win32, _function, _note_owner, _observe_facts, _provider, _read_owner
from desktop_lifecycle import _Watch
from desktop_task import TaskError, _native_error, check


_walks = ContextVar("desktop_surface_walks", default=())


def _note_child(task, wid):
    """Reparenting invalidates a top-level anchor, not its process identity."""
    if wid in task.instances:
        task._invalidate_observations(int(wid[2:]))
    for owner, _, children in _walks.get():
        if owner is task:
            children.add(wid)


@contextmanager
def _track_children(task, enabled):
    """Keep child evidence private to the active request and its nested readers."""
    first, changed, origins = {}, set(), {}
    children = set()

    def observe(root, rows):
        if not enabled:
            return
        if rows is None:
            # A nested caller may handle an interrupted walk. Its incomplete
            # parent evidence still cannot validate the outer hierarchy.
            changed.add(root)
            return
        signature = frozenset((r["window_id"], r["parent_id"], r["pid"], r["thread_id"],
                               r["class_name"], r["visible"], r["enabled"]) for r in rows)
        if first.setdefault(root, signature) != signature:
            changed.add(root)
        for child, *_ in signature:
            previous = origins.setdefault(child, root)
            if previous != root:
                changed.update((root, previous))

    def verify(family, related):
        # A nested reader can see one of our top-level frames under an
        # unrelated root, even when the outer request omitted descendants.
        docked = {key for key in children.intersection(family) if family[key]["relation"] != "child"}
        if docked or changed.intersection(family):
            related.update(int(key[2:]) for key in docked)
            related.update(int(key[2:]) for key, root in origins.items() if root in family)
            raise TaskError("window_changed", "child membership or parent chain changed")

    token = _walks.set((*_walks.get(), (task, observe, children)))
    try:
        yield verify
    finally:
        _walks.reset(token)


def _walk(task, source, root, pid, remaining, limit):
    rows = None
    try:
        rows = _children(task, source, int(root[2:]), pid, remaining, limit)
        return rows
    finally:
        # Report before the caller filters, hits a limit or releases this walk.
        # Never retain mutable dictionaries from a subsequent provider call.
        for owner, observe, _ in _walks.get():
            if owner is task:
                observe(root, rows)


def _children(task, source, root, pid, remaining, limit):
    if not isinstance(source, _Win32):
        rows = source.descendants(root, pid, remaining, limit)
        for row in rows:
            _note_child(task, row["window_id"])
        return rows
    user = C.WinDLL("user32", winmode=0x800, use_last_error=True)
    parent = _function(user, "GetAncestor", C.c_void_p, C.c_void_p, C.c_uint32)
    enum = _function(user, "EnumChildWindows", C.c_int, C.c_void_p, source.callback, C.c_ssize_t)
    result, errors = [], []

    @source.callback
    def visit(hwnd, _):
        try:
            # EnumChildWindows has already identified this HWND as a
            # descendant. No later property read or cancellation may undo it.
            _note_child(task, f"w-{hwnd}")
            remaining()
            check(len(result) < limit, "too many child windows", "unavailable")
            (owner, thread), _ = _read_owner(task, source, hwnd)
            check(owner == pid, "cross-process child", "unavailable")
            direct = parent(hwnd, 1)  # GA_PARENT, never GW_OWNER
            name = C.create_unicode_buffer(256)
            length = source.class_name(hwnd, name, len(name))
            if not (0 < length < len(name)-1 and name.value):
                task._invalidate_observations(hwnd)
                raise TaskError("unavailable", "cannot verify child class")
            check(not _note_owner(task, hwnd, (owner, thread), name.value),
                  "bound window replaced by a child", "window_changed")
            check(direct, "cannot verify child parent", "unavailable")
            result.append(dict(window_id=f"w-{hwnd}", parent_id=f"w-{direct}", pid=owner,
                               thread_id=thread, class_name=name.value, visible=bool(source.visible(hwnd)),
                               enabled=bool(source.enabled(hwnd))))
            check(_read_owner(task, source, hwnd)[0] == (owner, thread) and parent(hwnd, 1) == direct,
                  "child changed during walk", "window_changed")
            return True
        except BaseException as exc:
            errors.append(exc)
            return False

    # EnumChildWindows includes descendants. It defines no success return value.
    enum(root, visit, 0)
    if errors:
        raise errors[0]
    return result


def _belongs(start, root, nodes, link):
    """Resolve the named edge only. Never marry an owner to a missing parent."""
    seen = set()
    while start != root:
        if not start or start not in nodes:
            return False
        check(start not in seen, "invalid ownership cycle", "unavailable")
        seen.add(start)
        start = nodes[start].get(link)
    return True


def _row(raw, pid, relation):
    check(raw["pid"] == pid and raw["class_name"] and raw["thread_id"],
          "missing window owner evidence", "unavailable")
    return dict(window_id=raw["window_id"], thread_id=raw["thread_id"], relation=relation,
                parent_id=raw.get("parent_id"), owner_id=raw.get("owner_id"),
                class_name=raw["class_name"], visible=raw["visible"], enabled=raw["enabled"])


def _family(w, watch, children, limit, related):
    w._dispatch_identity()
    root, app, pid = w.scope[:3]
    info = w.task.inventory(app, pid=pid, timeout_ms=watch.remaining())
    check(info["complete"], "incomplete process inventory", "unavailable")
    top = {r["window_id"]:r for r in info["windows"]}
    check(len(top) == len(info["windows"]), "duplicate top-level HWND", "ambiguous")
    check(root in top and top[root]["pid"] == pid and top[root]["thread_id"] == w.scope[-1]
          and top[root]["class_name"] == w.task._inventory_classes[w.hwnd]
          and top[root].get("title") == w.title, "document changed", "window_changed")
    check(top[root]["status"] in ("candidate", "disabled"),
          "main window not observable", "unavailable")
    source = _provider(w.task)
    items = {}
    for wid, row in top.items():
        watch.remaining()
        if not _belongs(wid, root, top, "owner_id"):
            continue
        related.add(int(wid[2:]))
        items[wid] = _row(row,pid,"root" if wid == root else "owned")
        check(len(items) <= limit, "too many related windows", "unavailable")
        if children:
            rows = _walk(w.task, source, wid, pid, watch.remaining, limit-len(items))
            # Even a failed walk must retain positive replacement evidence for
            # a former top-level window. Never infer identity from parentage.
            for r in rows:
                child = r["window_id"]
                if child in w.task.instances:
                    check(not _note_owner(w.task, int(child[2:]), (r["pid"], r["thread_id"]),
                                          r["class_name"]), "child ownership changed", "window_changed")
            descendants = {r["window_id"]:r for r in rows}
            check(len(descendants) == len(rows), "duplicate child HWND", "ambiguous")
            for key,node in descendants.items():
                watch.remaining()
                check(key not in items and key not in top and _belongs(key,wid,descendants,"parent_id"),
                      "child parent chain missing or changed", "window_changed")
                related.add(int(key[2:]))
                items[key] = _row(node,pid,"child")
                check(len(items) <= limit, "too many child windows", "unavailable")

    return items


def _sample(w, watch, children, limit, classify, related):
    root, _, pid = w.scope[:3]
    items = _family(w, watch, children, limit, related)
    labels = defaultdict(set)
    missing = defaultdict(set)
    unattributed = 0
    # Native semantic classification can query every UIA provider or
    # menu in this process. Ownership alone needs no such IPC. Never turn a
    # failed semantic query into a topology-only success.
    surfaces = w.process_surfaces()["items"] if classify else ()
    for surface in surfaces:
        watch.remaining()
        check(surface["pid"] == pid, "incompatible surface scope", "unavailable")
        key = surface["surface_id"]
        if key not in items:
            unattributed += 1
            continue
        labels[key].add(surface["kind"])
        missing[key].update(surface["unclassified"])
    w._dispatch_identity()
    watch.remaining()
    # No titles, text, action refs or inferred modal state in this projection.
    report = dict(window_id=root, pid=pid, delivery="not_sent", classified=classify,
                  unattributed=unattributed if classify else None,
                  items=[dict(items[k], kinds=sorted(labels[k]), unclassified=sorted(missing[k]))
                         for k in sorted(items)])
    return items, report


def owned_surfaces(w, children, limit, timeout_ms, *, classify=True):
    watch = _Watch(w.task, timeout_ms)
    check(type(children) is bool and type(classify) is bool and type(limit) is int and 1 <= limit <= 1024,
          "expected children and classify as booleans and limit in 1..1024")
    check(w._exact and w.title and w.hwnd in w.task._inventory_classes,
          "attach an exact inventory candidate first", "unavailable")
    history = {}
    related = {w.hwnd}

    def remember(hwnd, pair, facts):
        if pair[0] == w.scope[2]:
            # Include measurements made during the final identity checks.
            # Record only the returned ownership facts, never window contents.
            fact = (pair[1], facts["owner_id"], facts["class_name"], facts["visible"], facts["enabled"])
            history.setdefault(f"w-{hwnd}", set()).add(fact)

    try:
        with (watch, _observe_facts(w.task, remember),
              _track_children(w.task, children) as verify_children):
            family, first = _sample(w, watch, children, limit, classify, related)
            current, second = _sample(w, watch, children, limit, classify, related)
            check(family == current and first == second, "surface membership changed", "window_changed")
            # Classification and child enumeration can outlive the inventory.
            # Rebuild the full graph after both, without a third semantic call.
            final = _family(w, watch, children, limit, related)
            check(final == family, "surface hierarchy changed", "window_changed")
            w._dispatch_identity()
            for wid, evidence in history.items():
                if wid not in family and any(f[1] in family for f in evidence):
                    related.add(int(wid[2:]))
                    raise TaskError("window_changed", "transient family member")
            for wid, row in family.items():
                if row["relation"] != "child":
                    expected = (row["thread_id"], row["owner_id"], row["class_name"],
                                row["visible"], row["enabled"])
                    check(history.get(wid) == {expected}, "ownership changed", "window_changed")
            verify_children(family, related)
            watch.remaining()
        return second
    except BaseException as exc:
        # Even a caller that catches cancellation must reacquire an anchor.
        # No further native probes. Preserve the exact original exception.
        for hwnd in related:
            w.task._invalidate_observations(hwnd)
        if isinstance(exc, TaskError) or not isinstance(exc, (OSError, ValueError, C.ArgumentError)):
            raise
        raise TaskError(_native_error(exc), "cannot verify surface ownership") from exc
