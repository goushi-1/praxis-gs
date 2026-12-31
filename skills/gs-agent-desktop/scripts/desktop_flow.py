"""Resumable per-window workflows, structured edits and observable canvas geometry."""
from __future__ import annotations

import json
import math
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from desktop_task import TaskError, View, _box, _native_error, _protected, _timeout, check, digest


@contextmanager
def _journal(path, plan_id):
    """Hold a per-journal lock across observation, dispatch and checkpoint."""
    path = Path(path)
    check(path.parent.is_dir() and not path.is_symlink(), "choose a local checkpoint in an existing directory")
    lock = path.with_name(path.name + ".lock")
    check(not lock.is_symlink(), "redirected checkpoint lock")
    with lock.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = (json.loads(path.read_text("utf8")) if path.exists()
                else {"version": 1, "plan": plan_id, "steps": {}})
        check(isinstance(data,dict) and data.get("version")==1 and type(data.get("plan")) is str
              and data["plan"] and isinstance(data.get("steps"),dict)
              and all(s in ("pending","done") for s in data["steps"].values()),
              "invalid checkpoint", "window_changed")
        prepared = set()

        def mark(key, state):
            # Never retract an inherited pending token or an earlier completed step.
            steps = data["steps"].copy()
            if state is None:
                check(key in prepared and steps.get(key) == "pending", "not this attempt's reservation")
                del steps[key]
            else:
                check(state == "done" or (state == "pending" and key not in steps), "already attempted")
                steps[key] = state
            updated = dict(data, steps=steps)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".gs-checkpoint-")
            try:
                with os.fdopen(fd, "w", encoding="utf8") as f:
                    json.dump(updated, f, sort_keys=True)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.replace(tmp, path)
                except BaseException:
                    # An interrupted replace may already have consumed the temp
                    # file. Never treat that as a successfully armed callback.
                    if state == "pending" and not os.path.exists(tmp):
                        data["steps"][key] = "pending"
                    raise
                if state is None:
                    del data["steps"][key]
                else:
                    data["steps"][key] = state
                if state == "pending":
                    prepared.add(key)
                else:
                    prepared.discard(key)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        yield data["plan"], data["steps"], mark


@contextmanager
def _plan_journal(window, path, plan, *, steps=None):
    """A restored pending dispatch blocks the whole task, including unrelated plans."""
    task = window.task
    task.ready()
    location = Path(path).resolve()
    blocked = task._pending_recovery
    check(task.write and (not task.paused or blocked and blocked[0] == (location, plan)),
          "read-only or paused task", "permission", **task._pending_info())
    with _journal(path, plan) as (stored, records, mark):
        def hold(tokens):
            task._pending_recovery = ((location, stored), frozenset(tokens))
            task.paused = task._unconfirmed_dispatch = True
            if steps and stored == plan:
                task._pending_steps = {key:records[t] for key,t in steps.items() if t in records}

        pending = {token for token, state in records.items() if state == "pending"}
        # Bind uncertainty to the plan actually read, before validating the
        # requested plan. Never let another file or changed plan replace it.
        if pending and not blocked and stored != plan:
            hold(pending)
        check(stored == plan, "checkpoint does not match the exact plan, process and window",
              "window_changed", **task._pending_info())
        if blocked:
            # A deleted or externally edited checkpoint is not result evidence.
            check(blocked[1] <= records.keys(), "pending checkpoint disappeared", "unknown",
                  delivery="unknown", recheck_before_retry=True)
            pending.update(blocked[1])
        if pending:
            hold(pending)

        def confirm(observed):
            # All three callers compare fresh application state before allowing
            # even an earlier, unattempted step to run. Persist before unlocking.
            if pending:
                check(pending <= observed and pending <= records.keys(),
                      "inspect unresolved dispatches", "unknown", delivery="unknown",
                      recheck_before_retry=True)
                for token in pending:
                    if records[token] != "done":
                        mark(token, "done")
                task._pending_recovery = None
                task._pending_steps = None
                task.paused = task._unconfirmed_dispatch = False

        try:
            yield records, mark, pending, confirm
        except Exception as exc:
            if not task._pending_recovery:
                raise
            raise TaskError("unknown", "could not verify prior dispatch", delivery="unknown",
                            cause=_issue(exc, "checkpoint inspection failed")["code"],
                            recheck_before_retry=True) from exc
        finally:
            # Also latch new timeouts, interrupted attempts and failed journal
            # updates. A plain resume must not bypass a still-durable reservation.
            remaining = {t for t,state in records.items() if state == "pending"}
            if remaining:
                hold(remaining | (pending if task._pending_recovery else set()))


def _cancel_reservation(mark, token, task, error):
    """Only called on a definite pre-dispatch veto, while the journal lock is held."""
    try:
        mark(token, None)
    except Exception as exc:
        task.paused = task._unconfirmed_dispatch = True
        error.info.update(checkpoint_error=_issue(exc, "could not cancel reservation")["code"],
                          recheck_before_retry=True)


def renames(entries):
    """An ordered list of (stable selector, old name, new name)."""
    return [dict(id=str(i+1),verb="set_value",where=q,old=old,value=new,plain=True)
            for i,(q,old,new) in enumerate(entries)]


def _goal(step):
    if step["verb"]=="set_value":
        return step["where"], {"value":step["value"]}
    return step["observe"], step["expect"]


def _matches(node, fields):
    return all(node[k]==v for k,v in fields.items())


def _satisfied(view, step):
    check(not view.partial, "cannot validate a partial snapshot", "unavailable")
    view._require_global()
    where, fields = _goal(step)
    try:
        return _matches(view.one(where), fields)
    except TaskError as exc:
        if exc.code=="missing":
            return False
        raise


class _BatchResult(dict):
    """Distinguish an applied built-in plan from arbitrary callback dictionaries."""


def _issue(exc, reason):
    if isinstance(exc, TaskError):
        return dict(exc.info)
    return TaskError(_native_error(exc), reason).info


def _accept_batch(window, steps, completed):
    """Keep final read failures separate from the outcomes of individual steps."""
    persistent = [s for s in steps if s["id"] in completed and s.get("persistent", True)]
    try:
        final = window.inspect()
        check(not final.partial, "incomplete final snapshot", "unavailable")
    except Exception as exc:
        return [s["id"] for s in persistent], _issue(exc, "final snapshot failed")

    invalid, error = [], None
    for step in persistent:
        try:
            if _satisfied(final, step):
                continue
        except Exception as exc:
            if error is None:
                error = dict(_issue(exc, "final comparison failed"), step=step["id"])
        invalid.append(step["id"])
    return invalid, error


def batch(window, steps, checkpoint, *, apply=False, on_failure="pause", limit=None):
    """No replay. A pending step may transition to done only by observing its postcondition."""
    from desktop_task import KINDS, EXPECT_FIELDS
    check(type(apply) is bool and on_failure in ("pause","skip") and type(steps) is list and steps
          and (limit is None or type(limit) is int and limit>0), "invalid plan")
    seen = set()
    for step in steps:
        check(type(step) is dict and set(step)<={
            "id","where","needs","mode","verb","old","value","plain","timeout_ms",
            "observe","expect","persistent"} and {"id","where","verb"}<=step.keys(),
            "unknown or missing plan field")
        key = step["id"]
        check(type(key) is str and key and key not in seen and type(step.get("needs",[])) is list
              and set(step.get("needs",[]))<=seen, "unique step ID and earlier dependencies required")
        seen.add(key)
        check(step["where"] and step.get("mode","background") in ("background","foreground")
              and step["verb"] in (*KINDS,"wait") and type(step.get("persistent",True)) is bool,
              "invalid step mode, selector or verb")
        View._validate(step["where"])
        _timeout(step.get("timeout_ms",3000))
        if step["verb"]=="set_value":
            check(step.get("plain") is True and type(step.get("old")) is str and type(step.get("value")) is str
                  and "value" not in step["where"] and not {"observe","expect"}.intersection(step),
                  "expected a plain field and explicit old and new values")
        else:
            check(step.get("observe") and type(step.get("expect")) is dict and step["expect"]
                  and set(step["expect"])<=EXPECT_FIELDS, "stable observable outcome required")
            View._validate(step["observe"])
    if not apply:
        view = window.inspect()
        return dict(status="planned", items=[dict(id=s["id"], matches=view.query(s["where"],limit=2))
                                             for s in steps])
    tokens = {s["id"]: digest(s["id"]) for s in steps}
    report, errors, completed = [], {}, set()
    writes = 0
    plan = digest([window.scope,window.title,steps])
    with _plan_journal(window, checkpoint, plan, steps=tokens) as (records, mark, unresolved_tokens, confirm):
        def record(token, state):
            try:
                mark(token, state)
            except Exception:
                # A failed journal cannot safely authorize another write, even in skip mode.
                window.task.paused = True
                raise

        # One initial read covers every already-completed row. A successful
        # action leaves its own verified observation for the next precondition.
        # perform() still obtains a fresh qualified ref before every write.
        pending = [key for key, token in tokens.items() if token in unresolved_tokens]
        try:
            current = window.inspect()
            confirm({tokens[s["id"]] for s in steps if s["id"] in pending and _satisfied(current,s)})
        except Exception as exc:
            if not pending:
                raise
            # A failed resume read cannot establish non-delivery of an earlier write.
            window.task.paused = True
            for key in pending:
                errors[key] = dict(_issue(exc, "checkpoint inspection failed"),
                                   delivery="unknown", recheck_before_retry=True)
        initial_failed = bool(errors)
        for step in steps:
            if initial_failed or (limit is not None and writes >= limit):
                break
            key = step["id"]
            token = tokens[key]
            sent = False
            try:
                check(set(step.get("needs",[]))<=completed, "dependency not completed", "unavailable")
                past = records.get(token)
                if past=="done" and step.get("persistent",True) is False:
                    status = "recorded"
                elif _satisfied(current,step):
                    status = "observed"
                    if past!="done":
                        record(token,"done")
                elif past:
                    raise TaskError("unknown" if past=="pending" else "verification_failed",
                                    "recorded step diverged, inspect instead of replaying",
                                    delivery="unknown" if past=="pending" else "acknowledged")
                else:
                    where, goal = _goal(step)
                    timeout = step.get("timeout_ms",3000)
                    if step["verb"]=="wait":
                        window.wait(where,lambda node: _matches(node,goal),timeout_ms=timeout,_global=True)
                    else:
                        armed = False

                        def prepare():
                            nonlocal armed
                            record(token, "pending")
                            armed = True

                        try:
                            receipt = window.perform(
                                step["where"], step["verb"], value=step.get("value"),
                                expected=step.get("old"), plain=step.get("plain", False),
                                mode=step.get("mode", "background"), timeout_ms=timeout,
                                observe=where, verify=lambda node: _matches(node, goal),
                                before_send=prepare)
                        except TaskError as exc:
                            if armed and exc.info.get("dispatch_started") is False:
                                _cancel_reservation(mark, token, window.task, exc)
                            # Only this call can add an uncertain dispatch. Reading a
                            # pending checkpoint from an earlier run must not count again.
                            writes += int(exc.info["delivery"] != "not_sent")
                            raise
                        sent = receipt["delivery"] != "not_sent"
                        writes += int(sent)
                        if not sent and window.task.paused:
                            # The DLL skipped a racing state change. The goal was
                            # read back, but no dependent step may assume a write.
                            record(token, "done")
                            raise TaskError("not_sent", "inspect the externally satisfied step",
                                            receipt=window.task.last_receipt(), recheck_before_retry=True)
                    current = window.latest
                    record(token,"done")
                    status = "verified"
                completed.add(key)
                report.append(dict(id=key,status=status))
            except Exception as exc:
                issue = errors[key] = _issue(exc, "batch step failed")
                if sent:  # A confirmed write followed by a failed checkpoint.
                    issue.update(delivery="acknowledged", recheck_before_retry=True)
                    window.task.paused = True
                elif not isinstance(exc, TaskError):
                    window.task.paused = True
                if (on_failure=="pause" or window.task.paused or records.get(token) or
                        issue["code"] in {"permission","policy_denied","input_conflict","window_changed","unknown","verification_failed"}):
                    break
        invalid, final_error = ([], None) if initial_failed else _accept_batch(window, steps, completed)
        failed_final = bool(invalid or final_error)
        if failed_final:
            window.task.paused = True
        complete = not failed_final and len(completed) == len(steps)
        deliveries = {item["delivery"] for item in errors.values()}
        unresolved = window.task._pending_recovery is not None
        delivery = ("unknown" if unresolved or "unknown" in deliveries else
                    "acknowledged" if "acknowledged" in deliveries or (failed_final and writes) else
                    "confirmed" if writes else "not_sent")
        if window.task.paused and delivery == "unknown":
            window.task._unconfirmed_dispatch = True
        checkpoints = {key: records[token] for key, token in tokens.items() if token in records}
        result = _BatchResult(status="complete" if complete else "paused",
                              items=report, failures=errors, invalid=invalid, writes=writes,
                              checkpoints=checkpoints, delivery=delivery)
        if final_error:
            # A read error's default delivery describes that read, not the writes.
            final_error.pop("delivery", None)
            result["final_error"] = final_error
        if not complete:
            result["pause_reason"] = "failure" if errors else "invalid" if failed_final else "limit"
            result["recheck_before_retry"] = result["pause_reason"] != "limit"
        return result


def edit_segment(window, container, field, old, new, *, mode="read", timeout_ms=3000):
    """Edit only a distinct plain leaf. Preserve the ordered structure and sibling references."""
    target = dict(field,within=container)
    check("within" not in field and field and container, "supply a container and its editable leaf")

    def structure(view):
        parent = view._one(container,full=True)
        leaf = view._one(target,full=True)
        check(leaf[:len(parent)]==parent and len(leaf)>len(parent), "wrong text owner")
        items = []
        for path in view._paths[view._start[parent]:view._end[parent]]:
            node = view._values(path)
            if path==leaf:
                check(not view._nodes[path].get("children") and node["editable"], "no plain segment", "unsupported")
            elif (not node["id"] and not node["name"] and not view._nodes[path].get("children")
                  or any(_protected(view._nodes[path[:i]]) for i in range(len(parent),len(path)+1))):
                raise TaskError("unsupported", "opaque embedded reference")
            items.append((path[len(parent):],node["role"],node["id"],node["name"],
                          None if path==leaf else node["value"]))
        return digest(items)

    from desktop_series import _SETTLE
    import time
    check(mode == "read" or _timeout(timeout_ms) > _SETTLE*1000,
          "timeout too short for a second attachment check", "timeout")
    original = structure(window.inspect(timeout_ms=timeout_ms))

    def protect():
        check(structure(window.latest)==original,"embedded items changed","window_changed")

    # A delayed render can restore old content or replace an attachment after SetValue.
    # Take a fresh second observation even when the first sample already agrees.
    matched = False

    def intact(node):
        nonlocal matched
        check(structure(window.latest)==original, "embedded items changed","window_changed")
        if not matched:
            if node["value"] == old:
                return False
            check(node["value"] == new, "unexpected text","verification_failed")
            matched = True
            time.sleep(_SETTLE)
            return False
        check(node["value"] == new, "text reverted","verification_failed")
        return True

    return window.replace_text(target,old,new,mode=mode,timeout_ms=timeout_ms,
                               before_send=protect,verify=intact)


@dataclass(frozen=True)
class Transform:
    """Uniform zoom and screen-space origin, calibrated from independent observations."""
    zoom: float
    origin: tuple

    def __post_init__(self):
        check(type(self.zoom) in (float,int) and self.zoom>0 and math.isfinite(self.zoom)
              and len(self.origin)==2 and all(math.isfinite(v) for v in self.origin), "bad canvas transform")

    @classmethod
    def measure(cls, anchors, *, tolerance=1.0):
        check(len(anchors)>=2 and 0<=tolerance<=3, "need distinct canvas/screen anchors")
        (u,v),(x,y) = anchors[0]
        (p,q),(a,b) = max(anchors[1:],key=lambda t:math.dist((u,v),t[0]))
        d2 = (p-u)**2+(q-v)**2
        check(d2>0 and math.hypot(a-x,b-y)>=16, "not enough separation")
        scale = ((p-u)*(a-x)+(q-v)*(b-y))/d2
        result = cls(scale,(x-u*scale,y-v*scale))
        check(all(math.dist(result.screen(pos),actual)<=tolerance for pos,actual in anchors),
              "unverified pan, zoom, rotation or layout", "unavailable")
        return result

    def screen(self, xy):
        x,y=xy
        return (x*self.zoom+self.origin[0],y*self.zoom+self.origin[1])

    def canvas(self, xy):
        x,y=xy
        return ((x-self.origin[0])/self.zoom,(y-self.origin[1])/self.zoom)


def canvas_index(view, nodes, *, transform=None, groups=None, markers=None, links=(), edge_labels=None):
    """Read-only semantic index. Never infer a link, group or asset kind from proximity."""
    check(not view.partial, "incomplete canvas", "unavailable")
    markers = markers or {}
    check(set(markers)<={"main","history","input","asset","prompt","name"}, "unknown marker")
    entries = {}
    paths = view._find(nodes)
    owners = set(paths)
    for path in paths:
        row = view._values(path)
        uid = row["id"]
        check(uid and uid not in entries and _box(row["bounds"]), "need unique IDs and bounds","ambiguous")
        group = row["group"]
        if groups:
            View._validate(groups)
            group = next((view._values(path[:i])["id"] or view._values(path[:i])["name"]
                          for i in reversed(range(len(path))) if view._match(path[:i],groups)),None)
        rect = row["bounds"]
        if transform:
            x,y = transform.canvas(rect[:2])
            rect = (x,y,rect[2]/transform.zoom,rect[3]/transform.zoom)
        entry = dict(name=row["name"],group=group,bounds=rect,selected=row["selected"],markers={})
        for kind,q in markers.items():
            View._validate(q)
            result = []
            for child in view._paths[view._start[path]+1:view._end[path]]:
                if any(child[:i] in owners for i in range(len(path)+1,len(child)+1)):
                    continue  # nested node markers belong to their nearest owner
                if view._match(child,q):
                    item = view._values(child)
                    result.append(dict(id=item["id"],name=item["name"],role=item["role"]))
            entry["markers"][kind]=result
        entries[uid]=entry
    edges = []
    observed = list(links)
    if edge_labels is not None:
        # Labels can corroborate a binding supplied by the application, never create one.
        for p in view._find(edge_labels):
            check(view._project(p)["role"] != "switch", "switch labels are unverified hints", "unsupported")
            label = view._values(p)["name"]
            ends = [v.strip() for v in label.split("→")]
            check(len(ends)==2 and all(ends), "need an explicit source → destination", "unsupported")
            check(tuple(ends) in map(tuple, observed), "edge label lacks document evidence", "unavailable")
    for left,right in observed:
        check(left in entries and right in entries, "unresolved edge", "missing")
        edges.append([left,right])
    source = digest([view.scope,view.sid,view.generation,transform.zoom,transform.origin]) if transform else None
    return dict(coordinates="canvas" if transform else "screen",source=source,nodes=entries,links=edges)



def layout_moves(view, index, desired, transform):
    """Plan screen-pixel deltas from a verified transform. No input or reference is sent."""
    check(not view.partial and index["coordinates"]=="canvas" and
          index.get("source")==digest([view.scope,view.sid,view.generation,transform.zoom,transform.origin]),
          "refresh geometry for this view","window_changed")
    moves = []
    for key, point in desired.items():
        check(key in index["nodes"] and len(point)==2 and all(math.isfinite(x) for x in point),
              "unknown node or point","missing")
        x,y,w,h = index["nodes"][key]["bounds"]
        delta = tuple(round((v-o)*transform.zoom) for v,o in zip(point,(x,y)))
        if max(map(abs,delta))==0:
            continue
        check(8<=max(map(abs,delta))<=512, "delta outside safe raster range")
        screen = view.one({"id":key})["bounds"]
        moves.append(dict(id=key,delta=delta,bounds=(x,y,w,h),goal=tuple(point),screen=screen))
    return moves


def move_motif(window, canvas, sample, move, *, target=None, background_safe=False, apply=False):
    """A layout plan never authorizes a gesture. Re-match and verify the specific screen region."""
    window.verify()
    check(type(apply) is bool and (not apply or (window.task.write and not window.task.paused)),
          "read-only or paused task", "permission")
    wid, app, pid = window.scope[:3]
    args = (wid,app,canvas,sample)
    opts = dict(expected_pid=pid,drag_by=move["delta"])
    api = window.task.backend.native
    with window.task.timed("locate"):
        hit = api.raster_find(*args,**opts)
    import ctypes as C
    from ctypes import wintypes
    pt = wintypes.POINT(*hit["point"])
    convert = C.WinDLL("user32",winmode=0x800).ClientToScreen
    convert.argtypes = [C.c_void_p,C.POINTER(wintypes.POINT)]
    check(convert(canvas,C.byref(pt)), "cannot translate client point","window_changed")
    view = window.inspect()
    node = view.one({"id":move["id"]})
    check(not view.partial and node["visible"] and _box(node["bounds"]) and
          tuple(node["bounds"])==tuple(move["screen"]), "layout changed","window_changed")
    x,y,w,h=node["bounds"]
    check(x<=pt.x<x+w and y<=pt.y<y+h, "motif outside node","window_changed")
    if not apply:
        return hit
    check(target==hit["target"] and background_safe is True,"review the position and handler","permission")
    result = None

    def uncertain(cause=None):
        window.task.paused = window.task._unconfirmed_dispatch = True
        native = result.get("native_delivery") if isinstance(result, dict) else None
        if native not in ("not_delivered", "delivery_uncertain", "delivered_unverified"):
            native = "unknown"
        details = {}
        if isinstance(cause, TaskError):
            details["cause"] = cause.code
            for key in ("conflict_reason", "stage"):
                if key in cause.info:
                    details[key] = cause.info[key]
        return TaskError("unknown", "inspect the object", delivery="unknown", native_delivery=native,
                         recheck_before_retry=True, **details)

    sent = False
    try:
        with window._guard(False) as guard, window.task.timed("action"):
            window._dispatch_identity()
            guard("dispatch")
            sent = True
            result = api.raster_gesture(*args,target,**opts,background_safe=True,apply=True)
    except Exception as exc:
        if sent:
            raise uncertain(exc) from exc
        raise
    if "error" in result:
        if result.get("recheck_before_retry"):
            raise uncertain()
        raise TaskError("not_sent","new observation needed")
    try:
        dx,dy = move["delta"]
        window.wait({"id":move["id"]},lambda n:n["bounds"]==(x+dx,y+dy,w,h))
    except Exception as exc:
        window.task.paused = True
        raise TaskError("verification_failed","inspect layout",delivery="acknowledged") from exc
    return result
