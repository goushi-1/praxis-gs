"""Cooperative desktop waits. All adapter calls stay on the task's owner thread."""
from __future__ import annotations

from collections import OrderedDict, deque
import time

from desktop_task import TaskError, _timeout, check
from desktop_flow import _BatchResult


def _pending(job):
    return "edit" in job and job["edit"].start_wait is not None


def _start_head(job, now):
    # Exactly once per wait, including heads that have not had a turn yet.
    if "timeout" in job:
        job["end"] = now + job["timeout"]


def _priority(lane, now):
    job = lane[0]
    if _pending(job):
        return (0, job["edit"].end)
    # Keep the first turn in FIFO order with calls and new edits. Starting
    # a clock must not move every fresh wait ahead of an earlier dispatch.
    if "end" in job and (job["polls"] or job["end"] <= now):
        return (1, job["end"])
    return (2, 0)


def _check_batch(task, result):
    if not isinstance(result, _BatchResult) or result["status"] == "complete":
        return
    limited = result["pause_reason"] == "limit"
    if not limited:
        task.paused = True
        if result["delivery"] == "unknown":
            task._unconfirmed_dispatch = True
    raise TaskError("batch_limit" if limited else "batch_paused",
                    "batch reached its write limit" if limited else "batch did not complete",
                    batch=result, delivery=result["delivery"], recheck_before_retry=result["recheck_before_retry"])


class Queue:
    """FIFO per HWND. One bounded observation or one synchronous action per turn."""
    def __init__(self, task):
        self.task = task
        self.lanes = {}
        self.names = set()
        self.started = False

    def _add(self, name, window, **step):
        self.task.ready()
        check(not self.started and window.task is self.task and isinstance(name,str)
              and name and name not in self.names, "new task-local window step required")
        window.verify()
        self.names.add(name)
        self.lanes.setdefault(window.hwnd,deque()).append(dict(name=name, window=window, **step))
        return self

    def wait(self, name, window, where, predicate, *, timeout_ms=5000, subtree=None, depth=4):
        """Fresh read-only observations. Predicate sees a projected node, not mutable UI."""
        from desktop_task import View
        View._validate(where)
        check(where and callable(predicate), "a unique wait target and condition are required")
        if subtree is not None:
            View._validate(subtree)
        return self._add(name, window, where=where, test=predicate, subtree=subtree, depth=depth,
                         timeout=_timeout(timeout_ms)/1000, delay=.012, next=0, polls=0)

    def wait_editor(self, name, window, where, expected, *, timeout_ms=5000):
        """Observe delayed startup before any local edit. Yield between readiness samples."""
        from desktop_series import _EditorReady
        probe = _EditorReady(window, where, expected)
        return self._add(name, window, editor=probe, timeout=_timeout(timeout_ms)/1000,
                         delay=.012, next=0, polls=0)

    def wait_panel(self, name, panel, predicate, *, timeout_ms=5000):
        """Use live projected values from a registered panel on each turn."""
        from desktop_series import CheckboxPanel, FieldPanel
        check(isinstance(panel, (CheckboxPanel, FieldPanel)) and callable(predicate),
              "expected a local panel and predicate")
        return self._add(name, panel.win, panel=panel, test=predicate,
                         timeout=_timeout(timeout_ms)/1000, delay=.012, next=0, polls=0)

    def edit_saved(self, name, window, where, old, new, save, *, timeout_ms=5000):
        """One serial background edit. Other windows may proceed while its save is pending."""
        from desktop_save import SavedEdit
        check(self.task.write, "write task required", "permission")
        edit = SavedEdit(window, where, old, new, save, timeout_ms)
        return self._add(name, window, edit=edit, next=0)

    def call(self, name, window, operation):
        """One trusted synchronous function using the supplied Window's guarded APIs."""
        check(callable(operation), "pass a synchronous window function")
        return self._add(name,window,operation=operation)

    def run(self):
        """Run once. A failed or uncertain step cancels the remaining queue."""
        task = self.task
        task.ready()
        if task._pending_recovery is not None:
            # Report the blocking journal, without invoking any queued callback.
            details = task._pending_info()
            if task._pending_steps is not None:
                details["batch"] = dict(status="paused", delivery="unknown", writes=0,
                                        checkpoints=dict(task._pending_steps), source="blocking_checkpoint")
            raise TaskError("permission", "reconcile the original checkpoint outside the queue",
                            delivery="unknown", **details)
        check(not self.started and not task.paused and not getattr(task,"_running",False),
              "queue already used, nested or paused", "permission")
        self.started = task._running = True
        results = {}
        completed = []
        try:
            start = time.monotonic()
            lanes = OrderedDict(self.lanes)
            for lane in lanes.values():
                _start_head(lane[0], start)
            while lanes:
                # Exactly one turn per selection, including unfinished waits and polls.
                # Rotate after each turn to preserve FIFO and fairness between equal deadlines.
                now = time.monotonic()
                due = (lane for lane in lanes.values() if lane[0].get("next",0) <= now)
                lane = min(due, key=lambda q: _priority(q, now), default=None)
                if lane is None:
                    task.counts["queue_sleeps"] += 1
                    wake = min(q[0]["next"] for q in lanes.values())
                    time.sleep(max(0, wake-time.monotonic()))
                    continue
                job = lane[0]
                w, key = job["window"], job["name"]
                lanes.move_to_end(w.hwnd)
                task.ready()
                check(not task.paused, "inspect conflicting task", "input_conflict")
                if "edit" not in job:
                    if "end" in job:
                        check(now < job["end"], "queued observation deadline", "timeout")
                    # Verifying a window can itself be slow. Re-select before handing
                    # control to a callback if a save is due or a wait has expired.
                    w.verify()
                    now = time.monotonic()
                    if any((_pending(q[0]) and q[0]["next"] <= now) or
                           ("end" in q[0] and q[0]["end"] <= now) for q in lanes.values()):
                        continue
                if "edit" in job:
                    edit = job["edit"]
                    if edit.started is None:
                        edit.dispatch()
                        # Dispatch can take longer than another window's save deadline.
                        # Its first poll is already due. Re-select from all window heads.
                        continue
                    result = edit.poll()
                    if result is None:
                        job["next"] = edit.next_poll
                        task.counts["yielded_waits"] += 1
                        continue
                    results[key] = result
                elif "operation" in job:
                    results[key] = job["operation"](w)
                    _check_batch(task, results[key])
                    check(not task.paused, "check the last delivery", "input_conflict")
                else:
                    ms = int((job["end"] - now)*1000)
                    check(ms>0, "queued observation deadline", "timeout")
                    job["polls"] += 1
                    task.counts["async_polls"] += 1
                    try:
                        if "editor" in job:
                            ready = job["editor"].poll(ms)
                        elif "panel" in job:
                            ready = job["test"](job["panel"].read()) is True
                        else:
                            v = (w.refresh(job["subtree"],depth=job["depth"],timeout_ms=ms)
                                 if job["subtree"] is not None else w.inspect(timeout_ms=ms))
                            node = v.one(job["where"])
                            ready = not v.partial and job["test"](node) is True
                    except TaskError as err:
                        if "editor" in job or err.code not in ("missing","unavailable"):
                            raise
                        ready = False
                    now = time.monotonic()
                    if now > job["end"]:
                        # Discard the late observation. Re-select so an overdue save
                        # wins the tie. The expired head fails before another verify.
                        continue
                    if not ready:
                        next_probe = job["editor"].due if "editor" in job else 0
                        job["next"] = min(job["end"], next_probe or now+job["delay"])
                        job["delay"] = min(.25, job["delay"]*1.7)
                        task.counts["yielded_waits"] += 1
                        continue
                    if "editor" in job:
                        job["editor"].finish()
                    results[key] = dict(status="ready" if "editor" in job else "observed",
                                        polls=job["polls"])
                lane.popleft()
                if lane:
                    _start_head(lane[0], time.monotonic())
                else:
                    del lanes[w.hwnd]
                completed.append(key)
            return results
        except BaseException as err:
            # An unrelated lane may have failed after dispatch but before confirmation.
            pending = [j["name"] for lane in self.lanes.values() for j in lane
                       if _pending(j)]
            if pending:
                task.paused = True
            if isinstance(err, TaskError):
                err.info.update(step=key, completed=completed)
                if pending:
                    err.info.update(unconfirmed_saves=pending, recheck_before_retry=True)
                if err.code in {"input_conflict","window_changed","unknown","verification_failed"}:
                    task.paused = True
            raise
        finally:
            task._running = False
