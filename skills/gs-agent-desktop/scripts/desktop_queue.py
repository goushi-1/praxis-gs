"""Cooperative desktop waits. All adapter calls stay on the task's owner thread."""
from __future__ import annotations

from collections import deque
import time

from desktop_task import TaskError, _timeout, check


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
        check(not self.started and not task.paused and not getattr(task,"_running",False),
              "queue already used, nested or paused", "permission")
        self.started = task._running = True
        results = {}
        completed = []
        try:
            while any(self.lanes.values()):
                now = time.monotonic()
                active = [lane for lane in self.lanes.values() if lane]
                ready = [lane for lane in active if lane[0].get("next",0) <= now]
                if not ready:
                    task.counts["queue_sleeps"] += 1
                    time.sleep(max(0, min(lane[0]["next"] for lane in active)-time.monotonic()))
                    continue
                # Service due confirmations before starting another non-preemptible call.
                # Keep FIFO within each HWND and stable round-robin order for equal deadlines.
                def deadline(lane):
                    job = lane[0]
                    edit = job.get("edit")
                    if edit is not None and edit.start_wait is not None:
                        return edit.end
                    return job.get("end",float("inf"))

                for lane in sorted(ready,key=deadline):
                    job = lane[0]
                    w, key = job["window"], job["name"]
                    task.ready()
                    check(not task.paused, "inspect conflicting task", "input_conflict")
                    # A queued job is never allowed to switch to a replacement process.
                    if "edit" in job:
                        edit = job["edit"]
                        if edit.started is None:
                            edit.dispatch()
                        result = edit.poll()
                        if result is None:
                            job["next"] = edit.next_poll
                            task.counts["yielded_waits"] += 1
                            continue
                        results[key] = result
                    elif "operation" in job:
                        w.verify()
                        results[key] = job["operation"](w)
                        check(not task.paused, "check the last delivery", "input_conflict")
                    else:
                        w.verify()
                        now = time.monotonic()
                        if "end" not in job:
                            job["end"] = now + job["timeout"]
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
                        check(now <= job["end"], "queued observation deadline", "timeout")
                        if not ready:
                            due = job["editor"].due if "editor" in job else 0
                            job["next"] = min(job["end"], due or now+job["delay"])
                            job["delay"] = min(.25, job["delay"]*1.7)
                            task.counts["yielded_waits"] += 1
                            continue
                        if "editor" in job:
                            job["editor"].finish()
                        results[key] = dict(status="ready" if "editor" in job else "observed",
                                            polls=job["polls"])
                    lane.popleft()
                    completed.append(key)
                    # A long operation can exhaust a pending save's deadline.
                    # Check that lane before any more unrelated work is dispatched.
                    if any(q and "edit" in q[0] and q[0]["edit"].start_wait is not None
                           and q[0]["next"] <= time.monotonic() for q in active):
                        break
            return results
        except BaseException as err:
            # An unrelated lane may have failed after dispatch but before confirmation.
            pending = [j["name"] for lane in self.lanes.values() for j in lane
                       if "edit" in j and j["edit"].start_wait is not None]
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
