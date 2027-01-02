"""Native task batches. No foreground fallback, replay, or unverified clicks."""
from __future__ import annotations

import ctypes as C
import time

# Start the last independent probe after a quiet interval. Query time itself
# is not evidence of stability; an earlier read can return stale UIA data.
_SETTLE = .130

from desktop_task import TaskError, View, check, digest, nc, _native_error, _timeout
from desktop_flow import _plan_journal, _cancel_reservation


def _write(win, mode, data, tokens, records, mark, coverage):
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
                try:
                    guard()
                    win._native_gate(coverage)
                except Exception as exc:
                    # Returning 0 here vetoes phase 1. After returning 1 the
                    # adapter may send, even if the call later reports failure.
                    fault = exc if isinstance(exc, TaskError) else TaskError(_native_error(exc), "gate failed")
                    _cancel_reservation(mark, token, task, fault)
                    return 0
                pending = token
                writes += 1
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
            win._dispatch_identity()
            guard()
            # Native plans acquire their coverage before the writer lock. The
            # user may already have returned focus by the first guard sample.
            check(win._cached_coverage() is coverage, "input changed before native batch", "input_conflict",
                  conflict_reason="coverage_changed", stage="native_preflight")
            guard("native_batch")
            task.counts["native_batches"] += 1
            with task.timed("native_batch"):
                result = task.backend.series(win.scope, mode, data, event)
            guard()
            check(fault is None and pending is None and len(completed) == len(tokens)
                  and result.get("writes") == writes, "incomplete native receipt")
            if mode == 2:
                check(result.get("observations") == 2 and type(result.get("field_reads")) is int
                      and type(result.get("receipt_reads")) is int
                      and 0 <= result["receipt_reads"] <= writes
                      and result["field_reads"] >= 3*writes - result["receipt_reads"], "missing field verification")
                task.counts["native_field_queries"] += result["field_queries"]
                task.counts["native_receipt_reads"] += result["receipt_reads"]
                task.counts["native_field_reads"] += result["field_reads"]
                for stage in ("preflight","dispatch","verify"):
                    task.spans.setdefault("native_"+stage,[]).append(result[stage+"_us"]/1000)
                task.counts["native_snapshots"] += result["observations"]
            task.counts["background_verified"] += writes
            return result
    except Exception as exc:
        cause = fault if fault is not None else exc
        code = cause.code if isinstance(cause, TaskError) else _native_error(cause)
        if writes or code in {"window_changed","input_conflict","permission"}:
            task.paused = True
        state = "unknown" if pending is not None else "verification_failed" if writes else code
        if pending is not None:
            task.paused = task._unconfirmed_dispatch = True
        task.failures[state] += 1
        extra = {}
        if isinstance(cause, TaskError):
            for key in ("checkpoint_error","conflict_reason","stage"):
                if key in cause.info:
                    extra[key] = cause.info[key]
        raise TaskError(state, "inspect the journal and application before continuing", cause=code,
                        verified=len(completed), attempted=writes,
                        recheck_before_retry=bool(writes or "checkpoint_error" in extra), **extra,
                        delivery="unknown" if pending else "acknowledged" if writes else "not_sent") from cause
    finally:
        task.counts["background"] += writes
        # Full snapshots seen by native code supersede the Python anchor.
        task._observations.pop(win.hwnd, None)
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
        check(len(row["id"].encode()) <= 512, "automation ID too long")
        check(old != new and all(type(s) is str and "\0" not in s and "\ufffc" not in s
                                 and len(s.encode()) <= 65535 for s in (old,new)), "explicit plain changes only")
        rows.append(dict(row, old=old, new=new))
    return rows


def _text_value(view, row):
    view._require_global()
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
    rows = _text_rows(entries)
    _timeout(timeout_ms)
    check(not apply or timeout_ms > 130, "timeout too short to verify a plain edit", "timeout")
    check(type(apply) is bool, "explicit apply required")
    if not apply:
        view = win.inspect(timeout_ms=timeout_ms)
        return dict(status="planned", matches=[_text_value(view,r) == r["old"] for r in rows], writes=0)
    plan = digest(["text-v1", win.scope, win.title, win.depth, rows])
    with _plan_journal(win, checkpoint, plan) as (records, mark, pending, confirm):
        resuming = bool(records)
        initial_reads = win.task.counts["full_snapshots"]
        current = win._write_view(timeout_ms, refresh=resuming)
        todo, tokens, observed = [], [], set()
        for row in rows:
            token = digest(row["id"])
            if records.get(token):
                check(_text_value(current,row) == row["new"], "previous step diverged, never replay", "unknown",
                      delivery="unknown", recheck_before_retry=True)
                observed.add(token)
            else:
                check(_text_value(current,row) == row["old"], "text changed before update", "window_changed")
                todo.append(row)
                tokens.append(token)
        confirm(observed)
        receipt = dict(observations=0,field_reads=0)
        if todo:
            data = dict(rows=todo, depth=win.depth, title=win.title, timeout=timeout_ms)
            receipt = _write(win, 2, data, tokens, records, mark, current)
        if resuming and todo:
            try:
                final = win.inspect(timeout_ms=timeout_ms)
                check(all(_text_value(final,r) == r["new"] for r in rows), "resumed plan changed")
            except Exception as e:
                win.task.paused = True
                raise TaskError("verification_failed", "check resumed plan", delivery="acknowledged",
                                recheck_before_retry=True) from e
        return dict(status="complete", writes=len(todo), verified=len(rows),
                    observations=receipt["observations"] + win.task.counts["full_snapshots"] - initial_reads,
                    field_reads=receipt["field_reads"])


def _fingerprint(tickets):
    return digest([{k:v for k,v in item.items() if k not in {"checked", "active", "focus"}} for item in tickets])


def _field_probe(where):
    View._validate(where)
    if "id" in where:
        row = _field_selector(where,set())
        check(len(row["id"].encode()) <= 512, "automation ID too long")
        return row
    within = where.get("within")
    check(set(where) - {"within"} == {"role","name"} and where["role"] == "textfield"
          and 0 < len(where["name"].encode()) <= 512
          and (within is None or set(within)=={"name"} and within["name"]),
          "exact ID or globally unique ID-less field name required")
    return dict(id=None,name=where["name"],within=within and within["name"])


def _title(win):
    titles = [i.get("title") for i in win.task.windows(win.scope[1])
              if i["window_id"] == win.scope[0] and i["pid"] == win.scope[2]]
    check(titles == [win.title], "document changed", "window_changed")


def _local(win, mode, rows, *, before_read=None, dispatch_view=None):
    win.verify()
    if win.title is not None:
        _title(win)
    with win.task.timed("local_fields" if mode == 3 else "checkbox_discovery"):
        if before_read is not None:
            before_read()
        try:
            reply = win.backend.series(win.scope,mode,dict(rows=rows))
        except (ValueError,OSError) as e:
            raise TaskError(_native_error(e), "local query refused, inspect the full window") from e
    win.verify()
    if dispatch_view is not None:
        # The full list was checked before reading the final old value.
        # Close on this HWND only. A fresh bulk scan here could outlive
        # the evidence it was meant to protect.
        win._native_gate(dispatch_view)
    elif win.title is not None:
        _title(win)
    return reply


def _fields(win, rows, *, before_read=None, dispatch_view=None):
    reply = _local(win,3,rows,before_read=before_read,dispatch_view=dispatch_view)
    items = reply.get("fields") if type(reply) is dict else None
    check(type(items) is list and len(items)==len(rows) and all(
        type(t) is dict and "id" in t and type(t.get("value")) is str
        and type(t.get("proof")) is str and t["proof"].strip() for t in items),
        "incomplete field evidence", "unavailable")
    check(all(t["id"] == row["id"] and not any(c in t["value"] for c in ("\0","\ufffc"))
              for t,row in zip(items,rows)), "field mismatch", "window_changed")
    # Publish only after the owner and the entire response have been checked,
    # before a caller drops the proofs or compares them with its own baseline.
    win.task._note_fields(win.scope, items)
    win.task.counts["field_reads"] += 1
    return items


def read_plain(win, where):
    """One fresh read of a confirmed ordinary background editor, without a write reference."""
    return _fields(win,[_field_probe(where)])[0]["value"]


def _remember_editor(win, row, proof, value):
    # At most one short-lived observation per Window. No text, refs or COM objects.
    win._editor_sample = (digest([row, value]), proof, time.monotonic())


def _same_editor(item, proof, value):
    check(item["proof"] == proof and item.get("direct") is True,
          "editor identity changed", "window_changed", editor_state="replaced")
    check(item["value"] == value, "editor value changed", "window_changed", editor_state="changed")


class _EditorReady:
    """Only a missing field on a complete read-only snapshot may wait for mounting."""
    def __init__(self, win, where, expected):
        from copy import deepcopy
        self.win, self.where = win, deepcopy(where)
        self.row = _field_probe(self.where)
        check(getattr(win.backend, "direct_fields", False) and type(expected) is str
              and not any(c in expected for c in ("\0", "\ufffc")), "plain editor required", "unsupported")
        self.expected = expected
        self.proof = None
        self.due = 0.

    def poll(self, ms):
        win, row = self.win, self.row
        if self.proof is None:
            win._editor_sample = None
            view = win.inspect(timeout_ms=ms)
            check(not view.partial, "incomplete editor observation", "unavailable")
            key = {"id": row["id"]} if row["id"] else {"name": row["name"]}
            paths = view._find(key)
            if not paths:
                win.task.counts["editor_mount_waits"] += 1
                return False
            check(len(paths) == 1, "multiple editor candidates", "ambiguous")
            path, = paths
            node = view._project(path)
            check(view._match(path, self.where) and node["role"] == "textfield"
                  and node["editable"] and node["visible"] and not view._nodes[path].get("children"),
                  "expected one visible plain editor", "unsupported")
            check(node["value"] == self.expected, "unexpected initial text", "window_changed")
            first = _fields(win, [row])[0]
            _same_editor(first, first["proof"], self.expected)
            self.proof = first["proof"]
            self.due = time.monotonic() + _SETTLE
            return False
        check(time.monotonic() >= self.due, "early readiness probe", "timeout")
        _same_editor(_fields(win, [row])[0], self.proof, self.expected)
        return True

    def finish(self):
        _remember_editor(self.win, self.row, self.proof, self.expected)
        self.win.task.counts["editor_ready"] += 1


def _first_edit(win, row, before, old, warm, guard, end):
    """A fresh preflight always precedes this check. A warm sample saves only the extra read."""
    if warm:
        win.task.counts["editor_warm"] += 1
        return
    with win.task.timed("editor_settle"):
        due = time.monotonic() + _SETTLE
        check(due < end, "allow time to observe editor readiness", "timeout")
        while True:
            guard()
            remaining = due-time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.020, remaining))
        check(time.monotonic() < end, "editor readiness deadline", "timeout")
        _same_editor(_fields(win, [row])[0], before["proof"], old)
        guard()
        check(time.monotonic() < end, "editor readiness deadline", "timeout")
        win.task.counts["editor_ready"] += 1


def _direct_edit(win, where, old, new, guard, timeout_ms, saving, delivery):
    """A unique virtual editor only. Returning None is possible only before any dispatch."""
    if saving is not None and saving.save.kind != "local_file":
        return None
    check(_timeout(timeout_ms) > 130, "timeout too short to verify a plain edit", "timeout")
    check(type(old) is str and "\ufffc" not in new, "expected plain values","unsupported")
    row = _field_probe(where)
    task = win.task
    start = time.monotonic()
    sample, win._editor_sample = win._editor_sample, None
    with task.timed("edit_preflight"):
        before = _fields(win, [row])[0]
        check(before["value"] == old, "text changed before dispatch", "window_changed")
        warm = False
        if sample and sample[0] == digest([row, old]):
            _same_editor(before, sample[1], old)
            warm = time.monotonic()-sample[2] <= 5
        if before.get("direct") is not True:
            return None
        left = int(timeout_ms - (time.monotonic()-start)*1000)
        check(left > 0, "field preflight deadline", "timeout")
        coverage = win._write_view(left)
        check(_text_value(coverage,row) == old, "window and field disagree", "window_changed")
        if old == new:
            return dict(status="already", delivery="not_sent")
        _first_edit(win, row, before, old, warm, guard, start+timeout_ms/1000)
        if saving is not None:
            saving.arm(None)
            saving.proof = before["proof"]
        guard()
    fault = None
    phases = []

    def gate(index, phase):
        # No adapter re-entry inside the native lease. Veto on any guard error.
        nonlocal fault
        try:
            check(fault is None and index == 0 and phase == len(phases) and phase in (0, 1),
                  "invalid native edit phase")
            guard()
            check((time.monotonic()-start)*1000 < timeout_ms, "field preflight deadline", "timeout")
            win._native_gate()
            phases.append(phase)
            if phase == 1:
                task.spans.setdefault("to_edit_gate", []).append(round((time.monotonic()-start)*1000,3))
                task.counts["background"] += 1
                delivery["sent"] = True
            return 1
        except BaseException as exc:
            fault = exc
            return 0

    payload = dict(rows=[dict(row, old=old, new=new, proof=before["proof"])])
    win._dispatch_identity()
    guard("dispatch")
    check(coverage._current() and not task.paused, "field observation superseded", "window_changed")
    task._observations.pop(win.hwnd, None)
    win.latest = None
    win._subroots.clear()
    with task.timed("action"):
        try:
            result = win.backend.series(win.scope, 5, payload, gate)
        except Exception as exc:
            if fault is not None:
                raise fault from exc
            if not delivery.get("sent") and isinstance(exc,(ValueError,OSError)):
                raise TaskError("window_changed", "native preflight refused the editor") from exc
            raise
        check(fault is None and phases == [0,1] and result.get("writes") == 1
              and type(result.get("element_matches")) is bool, "invalid native edit receipt", "unknown")
        delivery["ack"] = True
    guard("verify")
    with task.timed("verify"):
        _confirm(win,row,before,new,guard,timeout_ms,{}, native_match=result["element_matches"],
                 saving=saving)
        guard()
    if saving is None:
        _remember_editor(win, row, before["proof"], new)
    else:
        saving.direct = True
    task.counts["direct_edits"] += 1
    return dict(status="verified", delivery="confirmed", mode="background")


def _confirm(win, row, before, wanted, guard, timeout_ms, receipt, *, native_match=False, saving=None):
    # An explicit canonical element-value readback can serve as sample one.
    # An acknowledgement alone cannot. Always take another live, scoped sample.
    end = time.monotonic() + _timeout(timeout_ms)/1000
    first = None
    if native_match:
        first = time.monotonic()
        win.task.counts["direct_readbacks"] += 1
    elif ((receipt.get("disposition") or {}).get("delivery") == "delivered_verified"
            and (receipt.get("details") or {}).get("verification_scope") == "element_value"):
        check((receipt.get("post_state") or {}).get("value") == wanted, "unexpected verified value",
              "verification_failed")
        first = time.monotonic()
        win.task.counts["receipt_reads"] += 1
    while True:
        guard()
        if first is not None:
            left = first + _SETTLE - time.monotonic()
            if left > 0:
                check(first + _SETTLE < end, "text did not settle", "timeout")
                time.sleep(min(left, .020))
                continue
        check(time.monotonic() < end, "text did not settle", "timeout")
        item = _fields(win,[row])[0]
        guard()
        now = time.monotonic()
        check(now <= end, "field observation deadline", "timeout")
        check(item["proof"] == before["proof"] and (saving is None or item.get("direct") is True),
              "editor replaced", "window_changed",
              editor_state="replaced")
        if item["value"] == wanted:
            if first is None:
                first = now
            else:
                return
        else:
            check(item["value"] == before["value"], "unexpected third value", "verification_failed",
                  editor_state="diverged")
            if first is not None:
                check(saving is not None, "field reverted", "verification_failed", editor_state="old")
                saving.recheck_old(guard, end)
                return
        if first is None:
            time.sleep(min(.008,end-now))


class FieldPanel:
    """Narrow read-only UIA values for repeatedly sampled fields. No write references."""
    def __init__(self, win, selectors, *, record_identity=None):
        check(type(selectors) in (list,tuple) and 1 <= len(selectors) <= 16, "provide 1..16 fields")
        self.win = win
        check(record_identity is None or callable(record_identity), "expected a read-only record lookup")
        self._identity_reader = record_identity
        self._record = self._read_record() if record_identity is not None else None
        self._rows = []
        self._proof = None
        seen = set()
        for q in selectors:
            row = _field_selector(q,seen)
            check(len(row["id"].encode()) <= 512, "automation ID too long")
            self._rows.append(row)
        self.initial = self.read()

    def read(self):
        items = _fields(self.win,self._rows)
        proof = tuple(t["proof"] for t in items)
        check(self._proof is None or proof == self._proof, "field was replaced","window_changed")
        self._check_record()
        self._proof = proof
        return {t["id"]:t["value"] for t in items}

    def _read_record(self):
        # The caller supplies independent application evidence. A UIA runtime
        # ID identifies an editor slot, which may outlive the record it shows.
        identity = self._identity_reader()
        check(type(identity) is tuple and len(identity) == 2
              and all(type(part) is str and part.strip() for part in identity),
              "need document and record IDs", "unavailable", evidence="record_identity")
        return identity

    def _check_record(self, *, required=False):
        if self._record is not None:
            check(self._read_record() == self._record, "business record changed", "window_changed")
        elif required:
            raise TaskError("unavailable", "no independent business identity", evidence="record_identity")

    def _confirm_field(self, row, expected):
        """Bind an explicit ID to the independently sampled control and ancestor runtime IDs."""
        check(row in self._rows, "target not in the pinned panel", "unavailable")
        item = _fields(self.win, [row])[0]
        check(item["proof"] == self._proof[self._rows.index(row)] and item["value"] == expected,
              "editor identity or value changed", "window_changed")
        return item


class _Toggle:
    """One binary inversion under the ABI 7 panel lease. No generic Toggle or mixed action."""
    def __init__(self, expected):
        self.expected = expected
        self.ticket = None

    @staticmethod
    def wire(expected):
        return "uncheck" if expected is True else "check"

    @staticmethod
    def request(win, where, mode, value, expected, plain, panel):
        View._validate(where)
        check(mode in ("read", "background") and value is None and plain is False and panel is None,
              "toggle requires an independent background checkbox", "policy_denied", evidence="toggle_route")
        check(win.title and set(where) == {"id", "role", "name"} and where["role"] == "checkbox"
              and where["name"] and where["id"].isascii() and where["id"].isdigit()
              and 0 < len(where["id"]) <= 10 and str(int(where["id"])) == where["id"]
              and 0 < int(where["id"]) <= 0x7fffffff and type(expected) is bool,
              "bind the title, exact checkbox and expected boolean", "unavailable", evidence="toggle_target")
        check(callable(getattr(win.backend, "series", None)) and callable(getattr(win.backend, "window_title", None)),
              "bound panel reader required", "unsupported")

    @staticmethod
    def projected(view, path, node):
        from desktop_task import BLOCKED
        check(node["id_kind"] == "automation_id" and node["id"] == node["automation_id"]
              and view._one({"id":node["id"]}, full=True) == path
              and node["role"] == "checkbox" and node["visible"] and node["bounds"]
              and "Toggle" in node["actions"] and not view._nodes[path].get("children")
              and not any(BLOCKED.intersection(view._nodes[path[:i]].get("states", ()))
                          for i in range(len(path)+1))
              and not {"mixed", "indeterminate", "partially_checked"}.intersection(node["states"])
              and not {"checked", "unchecked"}.issubset(node["states"]),
              "binary checkbox evidence required", "unavailable", evidence="toggle_state")
        # Absence of checked alone is never used for a dispatch or an effect.
        return "checked" in node["states"]

    def sample(self, receipt, view, path, node, guard):
        win = receipt.window
        projected = self.projected(view, path, node)
        def current():
            guard()
            receipt.remaining()
            check(view._current(), "superseded checkbox observation", "window_changed")

        current()
        query = dict(id=node["id"], role="checkbox", name=node["name"])
        data = _local(win, 4, [query], before_read=current)
        targets = data.get("targets") if type(data) is dict else None
        check(type(targets) is list and len(targets) == 1 and type(targets[0]) is dict,
              "missing native checkbox", "unavailable")
        target, = targets
        _note_checks(win, targets)
        x, y, width, height = node["bounds"]
        seconds, ticks = divmod(win.scope[3], 10_000_000)
        chain = target.get("ancestors")
        check(all(type(target.get(k)) is int and target[k] > 0 for k in
                  ("window","pid","thread","hwnd","parent","id"))
              and type(chain) is list and len(chain) <= 8
              and all(type(h) is int and h > 0 for h in chain)
              and target["parent"] == (chain[0] if chain else win.hwnd)
              and target.get("instance") == f"windows-proc-v1:{seconds}:{ticks}"
              and target["window"] == win.hwnd and target["pid"] == win.scope[2]
              and target["thread"] == win.scope[-1] and target.get("app") == win.scope[1]
              and target.get("kind") == "checkbox" and str(target.get("class")).casefold() == "button"
              and type(target.get("style")) is int and target["style"] & 15 == 3
              and type(target.get("title")) is str and target["title"]
              and str(target["id"]) == node["id"] and target.get("name") == node["name"]
              and target.get("rect") == [x,y,x+width,y+height]
              and type(target.get("checked")) is bool, "incomplete binary checkbox proof", "unavailable")
        if self.ticket is not None:
            receipt._require_identity(_fingerprint([target]) == _fingerprint([self.ticket]),
                                      "checkbox changed")
        current()
        check(target["checked"] is projected, "conflicting checkbox readings",
              "verification_failed" if receipt.started else "window_changed")
        if self.ticket is None:
            check(not receipt.started, "missing checkbox precondition", "unavailable")
            self.ticket = target.copy()
        return target["checked"] is not self.expected

    def send(self, receipt, view, guard):
        # ABI 7 compares the *whole* ticket again after phase 1 and notifies
        # once only for an actual transition. No reentrant adapter calls here.
        win = receipt.window
        task = win.task
        want = not self.expected
        ticket = self.ticket
        check(ticket and ticket["checked"] is self.expected, "stale checkbox", "window_changed")
        phase = 0
        fault = None

        def event(index, step):
            nonlocal phase, fault
            if fault is not None:
                return 0
            try:
                check(index == 0 and step == phase and step in (0,1,2), "unexpected toggle phase", "unknown")
                guard()
                if step == 1:
                    win._native_gate(view)
                    guard("dispatch")
                    check(task.write and not task.counts["save_pending"] and not task._unconfirmed_dispatch
                          and not task._pending_recovery, "toggle authorization changed", "permission")
                    receipt.remaining(for_dispatch=True)
                    task._observations.pop(win.hwnd, None)
                    task.counts["background"] += 1
                    receipt.order.append("dispatch")
                    receipt.started = True
                phase += 1
                return 1
            except BaseException as exc:
                fault = exc
                return 0

        row = dict(hwnd=ticket["hwnd"], target=ticket, want=want)
        try:
            reply = win.backend.series(win.scope, 1, dict(rows=[row]), event)
        finally:
            if fault is not None:
                raise fault
        check(phase == 3 and type(reply) is dict and type(reply.get("writes")) is int
              and reply["writes"] == 1 and reply.get("targets") == [dict(ticket, checked=want)]
              and reply["targets"][0]["checked"] is want, "incomplete native toggle result", "unknown")
        receipt.delivery = "acknowledged"


def _note_checks(win, targets):
    # A different panel read may have seen the replacement before recovery.
    for action in (win.task._guarded, win.task._interruption):
        flip = getattr(action, "toggle", None)
        if flip is None or flip.ticket is None or action.identity[0] != win.scope:
            continue
        original = flip.ticket
        for item in targets:
            if (type(item) is dict and item.get("instance") == original["instance"]
                    and item.get("pid") == win.scope[2] and item.get("window") == win.hwnd
                    and item.get("kind") == "checkbox" and type(item.get("hwnd")) is int
                    and item["hwnd"] > 0 and type(item.get("id")) is int
                    and ((item["id"] == original["id"] and item["hwnd"] != original["hwnd"])
                         or (item["hwnd"] == original["hwnd"] and item["id"] != original["id"]))):
                action.retire()
                win.task._invalidate_observations(win.hwnd)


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
        """Resolve exact native IDs directly, or use a complete observation for compound selectors."""
        check(type(selectors) in (list,tuple) and 1 <= len(selectors) <= 32, "expected 1..32 selectors")
        for q in selectors:
            View._validate(q)
        if all(set(q)=={"id","name","role"} and q["role"] == "checkbox" and q["id"].isascii()
               and q["id"].isdigit() and len(q["id"]) <= 10 for q in selectors):
            check(len({q["id"] for q in selectors}) == len(selectors), "duplicate checkbox IDs")
            tickets = _local(win,4,selectors)["targets"]
            check(len(tickets)==len(selectors) and all(
                str(t["id"])==q["id"] and t["name"]==q["name"] for t,q in zip(tickets,selectors)),
                "checkbox mismatch","window_changed")
            _note_checks(win, tickets)
            panel = cls(win,[t["hwnd"] for t in tickets])
            check(panel._tickets == tickets,"panel changed during discovery","window_changed")
            return panel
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
            _title(w)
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
        _note_checks(w, tickets)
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
        check(type(desired) in (tuple,list) and len(desired) == len(self.handles)
              and all(type(v) is bool for v in desired) and type(apply) is bool, "one boolean per target")
        wants = tuple(desired)
        if not apply:
            return dict(status="planned", before=self.read(), desired=wants, writes=0)
        plan = digest(["checks-v1",w.scope,w.title,self._identity,wants])
        with _plan_journal(w, checkpoint, plan) as (records, mark, pending, confirm):
            coverage = w._write_view(3000, refresh=bool(pending))
            before = self.values
            # Refresh transient thread focus before a new command. The DLL compares the
            # full fresh ticket (including focus) under lease and after each write.
            self.read()
            rows, tokens, observed = [], [], set()
            for i,(h,t,want) in enumerate(zip(self.handles,self._tickets,wants)):
                token = digest(h)
                if records.get(token):
                    check(t["checked"] == want, "previous checkbox diverged", "unknown",
                          delivery="unknown", recheck_before_retry=True)
                    observed.add(token)
                else:
                    check(t["checked"] == before[i], "checkbox changed before update","window_changed")
                rows.append(dict(hwnd=h,target=t,want=want))
                tokens.append(token)
            confirm(observed)
            if self.values == wants:
                for token in tokens:
                    if records.get(token) != "done":
                        mark(token, "done")
                return dict(status="complete",writes=0,verified=len(tokens))
            old = self.values
            receipt = _write(w,1,dict(rows=rows),tokens,records,mark,coverage)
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
