"""Evidence for one Window.perform call. This module never sends or activates."""
from __future__ import annotations

from copy import deepcopy
import math
import time


_STABLE_SECONDS = .130


def _valid_post(post):
    return (type(post) is dict and type(post.get("role")) is str and bool(post["role"])
            and type(post.get("enabled")) is bool and type(post.get("offscreen")) is bool
            and type(post.get("states", [])) is list
            and all(type(s) is str for s in post.get("states", [])))


def _post_matches(verb, value, post):
    """Only positive, action-specific evidence can establish a native no-op."""
    if not post or not post["enabled"] or post["offscreen"]:
        return False
    states = post.get("states", [])
    if verb in ("check", "uncheck"):
        return (post.get("role") in ("checkbox", "switch")
                and not {"mixed", "indeterminate"}.intersection(states)
                and ("checked" in states) == (verb == "check"))
    if verb == "set_value":
        return type(value) is str and post.get("value") == value
    if verb in ("expand", "collapse"):
        return ("expanded" in states) == (verb == "expand") and ("collapsed" in states) == (verb == "collapse")
    if verb == "select":
        return post.get("value") == value and "selected" in states
    return verb == "focus" and "focused" in states


def _step(step):
    return (type(step) is dict and type(step.get("label")) is str and bool(step["label"].strip())
            and step.get("outcome") in ("succeeded", "attempted", "skipped")
            and ("verified" not in step or type(step["verified"]) is bool)
            and ("mechanism" not in step or step["mechanism"] in ("semantic_api", "physical_synthetic")))


class Receipt:
    """Keep selectors and comparison values private to the live task, never in reports."""
    def __init__(self, window, mode, verb):
        self.began = time.perf_counter()
        from desktop_task import KINDS, digest
        task = window.task
        task._action_number += 1
        self.window = window
        self.mode = mode if mode in ("foreground","background") else None
        self.verb = verb if type(verb) is str and verb in KINDS else None
        self.identity = (window.scope, window.title, window.depth)
        self.sequence = task._action_number
        self.action_id = f"{task._receipt_scope}/{self.sequence}"
        self.instance = digest([task._receipt_scope, window.scope[2:]])
        self.order = []
        self.front = None
        self.goal = None
        self.anchor = None
        self._field_proof = None
        self._scroll_chain = None
        self.toggle = None
        self.samples = 0
        self._snapshots = set()
        self.effect = "unverified"
        self.review_error = None
        self.review_conflict = None
        self.review_mode = None
        self.signal = None
        self.started = False
        self.delivery = "not_sent"
        self.code = self.cause = None
        self.retired = False

    def report(self, *, continued=False):
        """No raw input, label, field contents, callback or live target reference."""
        task = self.window.task
        scope = self.identity[0]
        reason, stage = self.signal or (None, None)
        if reason not in ("input_changed","foreground_changed","target_thread_changed","monitor_failed",
                          "writer_busy","foreground_mismatch"):
            reason = None
        if stage not in ("entry","preflight","before_send","dispatch","verify"):
            stage = None
        if self.retired:
            next_step = "inspect_original_document"
        elif task._pending_recovery or task.counts["save_pending"]:
            next_step = "inspect_checkpoint_or_save"
        elif self.started and self.delivery=="unknown":
            next_step = "inspect_without_replay"
        elif self.started and self.delivery=="not_sent":
            next_step = "inspect_without_replay"
        elif self.started and self.goal and task.paused:
            next_step = "inspect_and_confirm_handback"
        elif task.paused:
            next_step = "inspect_before_resume"
        else:
            next_step = "none" if continued else "check_preconditions"
        return dict(action_id=self.action_id, sequence=self.sequence, window_id=scope[0], pid=scope[2],
                    instance=self.instance, order=list(self.order),
                    thread_id=scope[-1], mode=self.mode, verb=self.verb,
                    code=self.code, cause=self.cause, dispatch_started=self.started,
                    delivery=self.delivery, effect=self.effect, samples=self.samples,
                    review=self.review_mode, review_error=self.review_error, review_conflict=self.review_conflict,
                    retired=self.retired, next_step=next_step, interaction_conflict=bool(self.signal),
                    conflict_reason=reason, stage=stage,
                    input_source="unknown" if reason=="input_changed" else "not_established",
                    business="not_checked", persistence="not_checked",
                    retry_safe=False, requires_inspection=bool(task.paused or task._unconfirmed_dispatch
                                                              or task.counts["save_pending"]),
                    can_continue=bool(continued and not task.paused and not task._unconfirmed_dispatch
                                      and not task._pending_recovery and not task.counts["save_pending"]))

    def plan(self, where, observe, expect, value, timeout_ms):
        """Only exact, positive predicates. No callbacks, mutable selectors or transient refs."""
        from desktop_task import View, check, _timeout
        self.ms = _timeout(timeout_ms)
        self.end = self.began + self.ms / 1000
        target = where if observe is None else observe
        View._validate(target)
        for selector in (where,target):
            check(self.window.title and set(selector) in ({"id","role"}, {"id","role","name"})
                  and selector["id"] and selector["role"], "bind the document title, control ID and role")
        check(type(expect) is dict and expect, "declare an observable effect")
        View._validate(expect)
        for key, item in expect.items():
            check((key in ("selected","focused","expanded","visible") and item is True)
                  or key=="value" and type(item) is str or key=="states" and item==["checked"],
                  "expected a positive state or exact value")
        if self.verb == "scroll_to":
            check(self.window._revealable(where) and self.mode == "background"
                  and observe is None and expect == {"visible": True}, "confirm the original list item")
        elif self.verb not in ("key","click"):
            required = {"expand":("expanded",True), "focus":("focused",True),
                        "check":("states",["checked"]), "set_value":("value",value)}
            check(self.verb in required and target == where, "confirm the original target")
            key, desired = required[self.verb]
            check(expect.get(key)==desired, "cannot substitute for the action's own effect")
        self.goal = deepcopy((target,expect))
        self.order.append("plan")
        self.remaining()

    def plan_toggle(self, where, expected, timeout_ms):
        from desktop_task import _timeout
        from desktop_series import _Toggle
        self.ms = _timeout(timeout_ms)
        self.end = self.began + self.ms / 1000
        self.goal = (deepcopy(where), {})
        self.toggle = _Toggle(expected)
        self.order.append("plan")
        self.remaining()

    def native_delivery(self, result, value):
        """Validate the inner ActionResult independently of the outer FFI success."""
        action = "press" if self.verb == "key" else self.verb.replace("_", "-")
        if (type(result) is not dict or result.get("action") != action
                or type(result.get("disposition")) is not dict
                or type(result.get("steps")) is not list or not result["steps"]
                or not all(map(_step, result["steps"]))):
            return "unknown"
        disposition = result["disposition"]
        delivery = disposition.get("delivery")
        steps = result["steps"]
        post = result.get("post_state")
        if (any(k in result and result[k] is not True for k in ("ok", "success"))
                or result.get("error") is not None
                or ("delivery" in result and result["delivery"] != delivery)
                or ("status" in result and result["status"] not in ("returned","ok","success","verified","confirmed"))
                or ("post_state" in result and not _valid_post(post))
                or ("details" in result and type(result["details"]) is not dict)):
            return "unknown"
        scope = result.get("details", {}).get("verification_scope")
        if delivery == "not_delivered":
            if (disposition.get("retry") == "safe" and len(steps) == 1 and scope != "unavailable"
                    and result.get("status") not in ("confirmed","verified")
                    and steps[0]["label"] == "AlreadyInState" and steps[0]["outcome"] == "skipped"
                    and steps[0].get("verified") is True and _post_matches(self.verb, value, post)):
                return "not_sent"
            return "unknown"
        if (delivery not in ("delivered_verified", "delivered_unverified")
                or disposition.get("retry") != "unsafe" or steps[-1]["outcome"] != "succeeded"
                or any(s["label"] == "AlreadyInState" for s in steps)):
            return "unknown"
        # Delivery and verification are independent. The adapter can verify
        # a previously unverified mechanism with a subsequent element read.
        if delivery == "delivered_verified":
            matches = _post_matches(self.verb, value, post)
            if (scope == "unavailable"
                    or (self.verb in ("check","uncheck","set_value") and not matches)
                    or (post and self.verb in ("expand","collapse","focus") and not matches)
                    or (steps[-1].get("verified") is not True and not (
                        scope in ("element_state","element_value") and matches))):
                return "unknown"
        return "acknowledged"

    def remaining(self, *, for_dispatch=False):
        from desktop_task import check
        seconds = self.end - time.perf_counter()
        check(seconds > (_STABLE_SECONDS if for_dispatch else 0), "action observation deadline", "timeout")
        return min(self.ms, math.ceil(seconds*1000))

    def _require_identity(self, same, message):
        from desktop_task import TaskError
        if not same:
            self.retire()
            raise TaskError("window_changed", message)

    @property
    def clearing(self):
        return self.verb == "set_value" and self.goal is not None and self.goal[1].get("value") == ""

    def field_replaced(self, scope, fields):
        """Compare a validated local read only against the proof bound before dispatch."""
        if self.retired or self._field_proof is None or scope != self.identity[0]:
            return False
        # The native reader requires a unique AutomationId in the entire
        # window. Depth and extra ancestor filters do not change that key.
        target = self.goal[0]["id"]
        return any(item["id"] == target and item["proof"] != self._field_proof for item in fields)

    def _plain_value(self, view, node, guard, *, final_read=False):
        """Join an exact, read-only UIA sample to this observation, never to the cached tree."""
        from desktop_task import TaskError, check
        whole = node["value"]
        check(whole is None or type(whole) is str and "\ufffc" not in whole and "\0" not in whole,
              "invalid text evidence", "unavailable")
        # Empty strings are omitted by the snapshot projection. Only the preflight
        # may bind a second reader. A new reader cannot identify an old edit.
        local = getattr(self.window.backend, "local_fields", False)
        bind = (not self.started and self.clearing and self.mode == "background" and local
                and node["role"] == "textfield" and node["id_kind"] == "automation_id")
        if not bind and self._field_proof is None:
            check(type(whole) is str, "missing value evidence", "unavailable")
            return whole

        from desktop_series import _field_probe, _fields
        check(local and (self.started or type(whole) is str), "missing editor evidence", "unavailable")
        self._require_identity(node["automation_id"] == node["id"], "inconsistent editor ID")
        row = _field_probe(dict(id=node["id"], role=node["role"], name=node["name"]))

        def checkpoint():
            guard()
            check(view._current(), "superseded editor observation", "unavailable")
            self.remaining()

        checkpoint()
        try:
            item = _fields(self.window, [row], before_read=checkpoint,
                           dispatch_view=view if final_read else None)[0]
        except TaskError as exc:
            if exc.code == "input_conflict":
                raise
            # The provider's exception can contain private text.
            raise TaskError(exc.code, "could not confirm the original plain editor") from None
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError):
            raise TaskError("unavailable", "could not read the original plain editor") from None
        # Once bound, a second pre-send read is a comparison, not a
        # replacement binding, even on an adapter without task callbacks.
        if self.started or self._field_proof is not None:
            self._require_identity(self._field_proof == item["proof"], "editor replaced")
        checkpoint()
        # An omitted value never proves a match. The independent sample must
        # supply the exact value, and any explicit whole-view text must agree.
        expected = self.goal[1]["value"] if whole is None else whole
        check(item["value"] == expected, "conflicting text readings",
              "verification_failed" if self.started else "window_changed")
        if self._field_proof is None:
            self._field_proof = item["proof"]
        return item["value"]

    def confirm_old_text(self, view, path, ref, where, expected, guard):
        """Finish the document check before taking independent old-value evidence."""
        from desktop_task import EXPECT_FIELDS, _require_route, check
        guard()
        self.remaining(for_dispatch=True)
        if self._field_proof is not None:
            value = self._plain_value(view, view._values(path), guard, final_read=True)
            check(value == expected, "text changed before clear", "window_changed")
            return view, ref

        # Without a bound exact reader, use a fresh whole observation and
        # its own qualified reference. Never switch readers mid-request.
        fresh = self.window.inspect(timeout_ms=self.remaining(for_dispatch=True))
        new_path, node, new_ref = self.window._resolve(
            fresh, where, "set_value", "", expected, True, clearing=True)
        _require_route(node, "set_value", self.mode, "")
        check(new_path == path and all(
            view._values(path[:i], EXPECT_FIELDS) == fresh._values(path[:i], EXPECT_FIELDS)
            for i in range(len(path)+1)), "clear target changed", "window_changed")
        self.before(fresh, where, guard)
        check(self._field_proof is None, "editor evidence changed", "window_changed")
        return fresh, new_ref

    def _matches(self, view, guard):
        from desktop_task import BLOCKED, check, digest
        target, expected = self.goal
        check(view._current() and not view.partial and view.root is None,
              "need a complete live observation", "unavailable")
        view._require_global()
        check(view.sid and view.sid not in self._snapshots, "snapshot reused", "unavailable")
        self._snapshots.add(view.sid)
        paths = view._find({"id":target["id"]})
        if not paths:
            return False
        check(len(paths)==1, "ambiguous effect target", "ambiguous")
        path, = paths
        check(path not in view._redacted, "protected effect target", "permission")
        self._require_identity(view._match(path,target), "effect target changed")
        node = view._values(path)
        check(node["id_kind"], "missing ID kind", "unavailable")
        identity = digest([(n["role"],n["id_kind"],n["id"],n["name"])
                           for n in (view._values(path[:i]) for i in range(len(path)+1))])
        if self.anchor is None:
            self.anchor = identity
        self._require_identity(identity == self.anchor, "effect ownership changed")
        if self.toggle is not None:
            return self.toggle.sample(self, view, path, node, guard)
        if self.verb == "scroll_to":
            from desktop_task import _list_viewport
            visible = _list_viewport(view, path, node)
            proof = self.window._callback_identity(view, path, self.remaining, list_item=True)
            if self._scroll_chain is None:
                self._scroll_chain = proof
            self._require_identity(proof == self._scroll_chain, "list item or ancestor replaced")
            guard()
            self.remaining()
            return visible
        if not node["visible"]:
            return False
        if self.verb == "set_value":
            check(not view._nodes[path].get("children") and node["editable"]
                  and "SetValue" in node["actions"] and not any(
                      BLOCKED.intersection(view._nodes[path[:i]].get("states", ()))
                      for i in range(len(path)+1)), "unreadable text leaf", "unavailable")
            text = self._plain_value(view, node, guard)
            return text == expected["value"] and view._match(
                path, {k:v for k,v in expected.items() if k != "value"})
        if "value" in expected:
            check(type(node["value"]) is str, "missing value evidence", "unavailable")
        if self.verb == "check":
            check(node["role"] in ("checkbox","switch") and "Toggle" in node["actions"]
                  and not {"mixed","indeterminate"}.intersection(node["states"]),
                  "unconfirmed checkbox state", "unavailable")
        return view._match(path,expected)

    def before(self, view, where, guard, *, unchanged=False):
        from desktop_task import check
        source = view._one({"id":where["id"]}, full=True)
        check(view._values(source)["id_kind"], "missing action ID kind", "unavailable")
        present = self._matches(view, guard)
        if unchanged:
            check(present, "unchanged target cannot satisfy the remaining conditions", "unavailable")
            self._current()
            return
        # Secondary conditions must not authorize another toggle or key just
        # because e.g. an already-open menu does not yet have focus.
        target, expected = self.goal
        if self.anchor is not None:
            node = view._values(view._one(target))
            present |= ("expanded" in expected and node["expanded"]
                        or "states" in expected and "checked" in node["states"]
                        or self.verb=="focus" and node["focused"])
            if self.verb in ("key","click") and target != where and "visible" in expected:
                present |= node["visible"]
        check(not present, "effect already present before dispatch",
              "unavailable", evidence="already_present")
        self.remaining(for_dispatch=True)

    def _current(self):
        from desktop_task import check
        w = self.window
        self._require_identity(not self.retired and (w.scope,w.title,w.depth) == self.identity,
                               "original action window changed")
        w._dispatch_identity()
        check(not self.retired, "action window retired", "window_changed")
        if self.mode=="foreground":
            w._approved(self.verb)
        self.remaining()

    def observe(self, guard):
        """Only immutable conditions, a fresh whole view and one absolute deadline."""
        from desktop_task import check
        self.effect = "unverified"
        self.review_error = None
        if self.review_mode is None:
            self.order.append("observe")
        first = None
        delay = .012
        while True:
            guard()
            self._current()
            began = time.perf_counter()
            view = self.window.inspect(timeout_ms=self.remaining())
            self.samples += 1
            self.remaining()
            guard()
            match = self._matches(view, guard)
            self._current()
            guard()
            self.remaining()
            if match:
                if first is None:
                    first = time.perf_counter()
                elif began >= first+_STABLE_SECONDS:
                    self.effect = "already" if self.delivery == "not_sent" else "verified"
                    return
            else:
                check(first is None, "effect rolled back", "verification_failed")
            now = time.perf_counter()
            if first is None:
                wait = delay
                delay = min(.065,delay*1.6)
            else:
                wait = min(.065, max(0, first+_STABLE_SECONDS-now))
            time.sleep(min(wait, max(0, self.end-now)))

    def retire(self):
        self.retired = True
        self.effect = "unverified"

    def note_conflict(self, signal, *, reviewing, thread_changed=False):
        """Keep the original dispatch evidence and the latest review independent."""
        if self.signal is None:
            self.signal = signal
        if reviewing:
            self.review_conflict = signal[0]
        if thread_changed or signal[0]=="target_thread_changed":
            self.retire()

    def review(self, *, automatic=False):
        """Never promote an observation to a native acknowledgement or clear a pause."""
        from desktop_task import TaskError, _native_error, _conflict
        w = self.window
        self.review_mode = "automatic" if automatic else "explicit"
        self.review_conflict = None
        self.effect = "unverified"
        try:
            self.remaining()
            with w._guard(self.mode=="foreground", self, reviewing=True) as guard:
                if automatic and w.backend.front()!=self.front:
                    raise _conflict("foreground_changed","verify")
                self.observe(guard)
            self.remaining()
        except Exception as exc:
            self.effect = "unverified"
            self.review_error = _native_error(exc)
            if isinstance(exc,TaskError) and exc.code=="input_conflict" and not self.review_conflict:
                # Entry rejection can happen before the watcher starts.
                self.note_conflict((exc.info.get("conflict_reason"),exc.info.get("stage")),reviewing=True)
        finally:
            # Even a successful read during an interruption is not reusable write coverage.
            w.task._invalidate_observations()

    def interrupted(self, info):
        self.code, self.cause = info["code"], info.get("cause")
        self.delivery, self.started = info["delivery"], info["dispatch_started"]
        if not self.signal and self.code=="input_conflict":
            self.note_conflict((info.get("conflict_reason"),info.get("stage")),reviewing=False)
        if not self.started or self.goal is None:
            return
        task = self.window.task
        self.effect = "unverified"
        if self.cause in ("timeout","verification_failed","unavailable","ambiguous","permission","window_changed"):
            self.review_error = self.cause
        # The identity check retires the particular HWND that failed. A
        # window_changed from another row must not retire this action.
        # A single passive review may consume only the original time left.
        if (not self.retired and not task.counts["save_pending"] and not task._pending_recovery
                and not self.samples and self.cause in ("input_conflict","timeout","unknown","unavailable")
                and self.signal in (None, ("input_changed","dispatch"))):
            self.order.append("review")
            self.review(automatic=True)

    def reconcile(self, timeout_ms, resume):
        from desktop_task import check, _timeout
        task = self.window.task
        check(self.started and self.goal and task.paused and task._interruption is self
              and not self.retired and not task._pending_recovery and not task.counts["save_pending"]
              and not getattr(task,"_running",False), "not a reconcilable action", "permission")
        if resume:
            check(self.delivery=="acknowledged" and not task._unconfirmed_dispatch and task.write
                  and self.cause in {"timeout","input_conflict","verification_failed","unavailable"},
                  "need an acknowledged action and independent inspection", "permission")
        self.ms = _timeout(timeout_ms)
        self.end = time.perf_counter() + self.ms/1000
        self.review()
        if resume:
            check(self.effect=="verified" and not self.review_error and not self.retired
                  and task._interruption is self
                  and task.paused and task.write and not task.counts["save_pending"]
                  and not task._unconfirmed_dispatch and not task._pending_recovery,
                  "original effect not reconfirmed", "verification_failed", receipt=self.report())
            self.remaining()
            task._interruption = None
            task.paused = False
        return self.report(continued=resume)
