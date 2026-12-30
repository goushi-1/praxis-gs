"""Native task batches. No foreground fallback, replay, or unverified clicks."""
from __future__ import annotations

import ctypes as C

from desktop_task import TaskError, View, check, digest, nc, _native_error, _timeout
from desktop_flow import _journal


def _write(win, mode, data, tokens, records, mark):
    task = win.task
    task.ready()
    check(task.write and not task.paused, "task paused or read-only", "permission")
    completed = []
    pending = None
    fault = None
    writes = 0

    def event(i, phase):
        # Runs synchronously on the adapter owner. Do not call into the adapter
        # while Rust has borrowed it. verify() only checks USER32 / kernel32.
        nonlocal pending, fault, writes
        try:
            if fault is not None:
                return 0
            check(i == len(completed) and i < len(tokens), "unexpected step")
            token = tokens[i]
            guard()
            if phase == 1:
                check(pending is None and not records.get(token), "step already attempted")
                mark(token, "pending")
                pending = token
                writes += 1
                guard()
            elif phase == 2:
                check(pending == token or (mode == 1 and pending is None), "unexpected verification")
                mark(token, "done")
                completed.append(token)
                pending = None
            else:
                check(phase == 0 and pending is None, "unexpected checkpoint phase")
            return 1
        except BaseException as err:
            fault = err
            return 0

    try:
        with win._guard(False) as guard:
            guard()
            task.counts["native_batches"] += 1
            with task.timed("native_batch"):
                result = task.backend.series(win.scope, mode, data, event)
            guard()
            check(fault is None and pending is None and len(completed) == len(tokens)
                  and result.get("writes") == writes, "incomplete native receipt")
            if mode == 2:
                check(result.get("observations") == writes+1, "missing observations")
                task.counts["native_snapshots"] += result["observations"]
            task.counts["background_verified"] += writes
            return result
    except Exception as exc:
        cause = fault if fault is not None else exc
        code = cause.code if isinstance(cause, TaskError) else _native_error(cause)
        if writes or code in {"window_changed","input_conflict","permission"}:
            task.paused = True
        state = "unknown" if pending is not None else "verification_failed" if writes else code
        task.failures[state] += 1
        raise TaskError(state, "inspect the journal and application before continuing", cause=code,
                        verified=len(completed), attempted=writes, recheck_before_retry=bool(writes),
                        delivery="unknown" if pending else "acknowledged" if writes else "not_sent") from cause
    finally:
        task.counts["background"] += writes
        # Full snapshots seen by native code supersede the Python anchor.
        win.latest = None
        win._subroots.clear()


def _field_selector(where, seen):
    View._validate(where)
    within = where.get("within")
    check(set(where) <= {"id","name","role","within"} and where.get("id") and "name" in where
          and where.get("role","textfield") == "textfield" and where["id"] not in seen
          and (within is None or set(within) == {"name"}), "unique ID, name and optional ancestor required")
    seen.add(where["id"])
    return dict(id=where["id"], name=where["name"], within=within and within["name"])


def _text_rows(entries):
    check(type(entries) in (tuple,list) and 1 <= len(entries) <= 32, "expected 1..32 independent edits")
    seen = set()
    rows = []
    for where, old, new in entries:
        row = _field_selector(where, seen)
        check(old != new and all(type(s) is str and "\0" not in s and "\ufffc" not in s
                                 and len(s.encode()) <= 65535 for s in (old,new)), "explicit plain changes only")
        rows.append(dict(row, old=old, new=new))
    return rows


def _text_value(view, row):
    q = dict(id=row["id"], role="textfield", name=row["name"])
    if row["within"] is not None:
        q["within"] = {"name":row["within"]}
    p = view._one({"id": row["id"]}, full=True)
    node = view._values(p)
    check(view._match(p,q) and node["id_kind"] == "automation_id" and node["visible"]
          and node["editable"] and "SetValue" in node["actions"] and not view._nodes[p].get("children")
          and isinstance(node["value"], str) and "\ufffc" not in node["value"],
          "expected independent editable leaf", "unsupported")
    return node["value"]


def native_renames(win, entries, checkpoint, *, apply=False, timeout_ms=5000):
    """For independent, already confirmed plain text leaves, never opaque rich text."""
    win.verify()
    rows = _text_rows(entries)
    _timeout(timeout_ms)
    check(type(apply) is bool, "explicit apply required")
    if not apply:
        view = win.inspect(timeout_ms=timeout_ms)
        return dict(status="planned", matches=[_text_value(view,r) == r["old"] for r in rows], writes=0)
    check(win.task.write and not win.task.paused, "task paused or read-only", "permission")
    plan = digest(["text-v1", win.scope, win.title, win.depth, rows])
    with _journal(checkpoint, plan) as (records, mark):
        current = win.inspect(timeout_ms=timeout_ms) if records else None
        todo, tokens = [], []
        for row in rows:
            token = digest(row["id"])
            if records.get(token):
                check(_text_value(current,row) == row["new"], "previous step diverged, never replay", "unknown",
                      delivery="unknown", recheck_before_retry=True)
                if records[token] != "done":
                    mark(token, "done")
            else:
                todo.append(row)
                tokens.append(token)
        if todo:
            data = dict(rows=todo, depth=win.depth, title=win.title, timeout=timeout_ms)
            _write(win, 2, data, tokens, records, mark)
        if current is not None and todo:
            try:
                final = win.inspect(timeout_ms=timeout_ms)
                check(all(_text_value(final,r) == r["new"] for r in rows), "resumed plan changed")
            except Exception as e:
                win.task.paused = True
                raise TaskError("verification_failed", "check resumed plan", delivery="acknowledged",
                                recheck_before_retry=True) from e
        return dict(status="complete", writes=len(todo), verified=len(rows),
                    observations=(len(todo)+1 if todo else 0)+int(current is not None)*(1+int(bool(todo))))


def _fingerprint(tickets):
    return digest([{k:v for k,v in item.items() if k not in {"checked", "active", "focus"}} for item in tickets])


class FieldPanel:
    """Narrow read-only UIA values for repeatedly sampled fields. No write references."""
    def __init__(self, win, selectors):
        check(type(selectors) in (list,tuple) and 1 <= len(selectors) <= 16, "provide 1..16 fields")
        self.win = win
        self._rows = []
        self._proof = None
        view = win.inspect()
        expected = {}
        seen = set()
        for q in selectors:
            row = _field_selector(q,seen)
            check(len(row["id"].encode()) <= 512, "automation ID too long")
            expected[row["id"]] = _text_value(view, row)
            self._rows.append(row)
        check(self.read() == expected, "local field differs from observation", "window_changed")

    def read(self):
        w = self.win
        w.verify()
        if w.title is not None:
            titles = [i.get("title") for i in w.task.windows(w.scope[1])
                      if i["window_id"] == w.scope[0] and i["pid"] == w.scope[2]]
            check(titles == [w.title], "document changed", "window_changed")
        with w.task.timed("local_fields"):
            try:
                reply = w.backend.series(w.scope,3,dict(rows=self._rows))
            except (ValueError,OSError) as e:
                raise TaskError(_native_error(e), "local fields unavailable, inspect before rediscovery") from e
        w.verify()
        items = reply["fields"]
        check([t["id"] for t in items] == [r["id"] for r in self._rows] and all(
              type(t["value"]) is str and t.get("proof") for t in items), "field mismatch","window_changed")
        proof = tuple(t["proof"] for t in items)
        check(self._proof is None or proof == self._proof, "field was replaced","window_changed")
        self._proof = proof
        w.task.counts["field_reads"] += 1
        return {t["id"]:t["value"] for t in items}


class CheckboxPanel:
    """An explicit list of auto-checkboxes on one verified window. Reads do not mutate."""
    def __init__(self, win, handles):
        check(type(handles) in (list,tuple) and 1 <= len(handles) <= 32
              and all(type(h) is int and 0 < h <= 0xffffffff for h in handles)
              and len(set(handles)) == len(handles), "provide distinct child handles")
        self.win, self.handles = win, tuple(handles)
        self._identity = None
        self._tickets = self._read()
        self._identity = _fingerprint(self._tickets)

    @classmethod
    def locate(cls, win, selectors):
        """Resolve once from a complete observation, then use exact native child identities."""
        check(type(selectors) in (list,tuple) and 1 <= len(selectors) <= 32, "expected 1..32 selectors")
        view = win.inspect()
        nodes = [view._values(view._one(q,full=True)) for q in selectors]
        check(all(v["role"] == "checkbox" and v["id"] and v["bounds"] and v["visible"]
                  and v["id_kind"] == "automation_id" for v in nodes), "native checkboxes required", "unsupported")
        ids = {v["id"] for v in nodes}
        candidates = nc._candidate_handles(win.hwnd,win.scope[2],ids,manual_only=True)
        u = C.WinDLL("user32",winmode=0x800)
        u.GetDlgCtrlID.argtypes = [C.c_void_p]
        u.GetWindowRect.argtypes = [C.c_void_p,C.POINTER(C.c_int)]
        pairs = []
        for h in candidates:
            box = (C.c_int * 4)()
            if u.GetWindowRect(h,box):
                x,y,r,b = box
                pairs.append((h,str(u.GetDlgCtrlID(h)),(x,y,r-x,b-y)))
        handles = []
        for node in nodes:
            found = [h for h,k,b in pairs if k == node["id"] and b == node["bounds"]]
            check(len(found) == 1,"native window and UIA bounds must agree","ambiguous" if found else "missing")
            handles.append(found[0])
        panel = cls(win,handles)
        for t,v in zip(panel._tickets,nodes):
            check(str(t["id"]) == v["id"] and t["name"] == v["name"]
                  and t["rect"] == [v["bounds"][0],v["bounds"][1],v["bounds"][0]+v["bounds"][2],
                                     v["bounds"][1]+v["bounds"][3]], "refresh moved controls","window_changed")
        return panel

    def _read(self):
        w = self.win
        w.verify()
        if w.title is not None:
            titles = [i.get("title") for i in w.task.windows(w.scope[1])
                      if i["window_id"] == w.scope[0] and i["pid"] == w.scope[2]]
            check(titles == [w.title], "document changed", "window_changed")
        with w.task.timed("local_panel"):
            try:
                data = w.backend.series(w.scope,0,dict(rows=[dict(hwnd=h) for h in self.handles]))
            except (ValueError,OSError) as e:
                raise TaskError(_native_error(e), "no consistent local checkbox view") from e
        w.verify()
        tickets = data["targets"]
        check(tuple(t["hwnd"] for t in tickets) == self.handles and all(
              t["pid"] == w.scope[2] and t["window"] == w.hwnd and t["kind"] == "checkbox"
              and type(t["checked"]) is bool for t in tickets), "native target mismatch","window_changed")
        if self._identity is not None:
            check(_fingerprint(tickets) == self._identity, "rediscover panel", "window_changed")
        w.task.counts["panel_reads"] += 1
        return tickets

    def read(self):
        self._tickets = self._read()
        return self.values

    @property
    def values(self):
        return tuple(t["checked"] for t in self._tickets)

    def describe(self):
        return [dict(hwnd=t["hwnd"], id=t["id"], name=t["name"], rect=tuple(t["rect"]),
                     checked=t["checked"]) for t in self._tickets]

    def set(self, desired, checkpoint, *, apply=False):
        w = self.win
        w.verify()
        check(type(desired) in (tuple,list) and len(desired) == len(self.handles)
              and all(type(v) is bool for v in desired) and type(apply) is bool, "one boolean per target")
        wants = tuple(desired)
        if not apply:
            return dict(status="planned", before=self.read(), desired=wants, writes=0)
        check(w.task.write and not w.task.paused, "task paused or read-only", "permission")
        plan = digest(["checks-v1",w.scope,w.title,self._identity,wants])
        with _journal(checkpoint,plan) as (records,mark):
            before = self.values
            # Refresh transient thread focus before a new command. The DLL compares the
            # full fresh ticket (including focus) under lease and after each write.
            self.read()
            rows, tokens = [], []
            for i,(h,t,want) in enumerate(zip(self.handles,self._tickets,wants)):
                token = digest(h)
                if records.get(token):
                    check(t["checked"] == want, "previous checkbox diverged", "unknown",
                          delivery="unknown", recheck_before_retry=True)
                    if records[token] != "done":
                        mark(token,"done")
                else:
                    check(t["checked"] == before[i], "checkbox changed before update","window_changed")
                rows.append(dict(hwnd=h,target=t,want=want))
                tokens.append(token)
            if self.values == wants:
                for token in tokens:
                    if records.get(token) != "done":
                        mark(token, "done")
                return dict(status="complete",writes=0,verified=len(tokens))
            old = self.values
            receipt = _write(w,1,dict(rows=rows),tokens,records,mark)
            try:
                # A second, independent local read comes after the foreground settle.
                check(_fingerprint(receipt["targets"]) == self._identity and self.read() == wants
                      and self._tickets == receipt["targets"] and receipt["writes"] == sum(a!=b for a,b in zip(old,wants)),
                      "panel state changed")
            except Exception as exc:
                w.task.paused = True
                raise TaskError("verification_failed","inspect final panel", delivery="acknowledged",
                                recheck_before_retry=True) from exc
            return dict(status="complete",writes=receipt["writes"],verified=len(tokens))
