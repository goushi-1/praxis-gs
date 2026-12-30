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

    def wait_panel(self, name, panel, predicate, *, timeout_ms=5000):
        """Use live projected values from a registered panel on each turn."""
        from desktop_series import CheckboxPanel, FieldPanel
        check(isinstance(panel, (CheckboxPanel, FieldPanel)) and callable(predicate),
              "expected a local panel and predicate")
        return self._add(name, panel.win, panel=panel, test=predicate,
                         timeout=_timeout(timeout_ms)/1000, delay=.012, next=0, polls=0)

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
                progressed = False
                for lane in self.lanes.values():
                    if not lane:
                        continue
                    job = lane[0]
                    w, key = job["window"], job["name"]
                    task.ready()
                    check(not task.paused, "inspect conflicting task", "input_conflict")
                    # A queued job is never allowed to switch to a replacement process.
                    w.verify()
                    if "operation" in job:
                        results[key] = job["operation"](w)
                        check(not task.paused, "check the last delivery", "input_conflict")
                    else:
                        now = time.monotonic()
                        if job["next"] > now:
                            continue
                        if "end" not in job:
                            job["end"] = now + job["timeout"]
                        ms = int((job["end"] - now)*1000)
                        check(ms>0, "queued observation deadline", "timeout")
                        job["polls"] += 1
                        task.counts["async_polls"] += 1
                        try:
                            if "panel" in job:
                                ready = job["test"](job["panel"].read()) is True
                            else:
                                v = (w.refresh(job["subtree"],depth=job["depth"],timeout_ms=ms)
                                     if job["subtree"] is not None else w.inspect(timeout_ms=ms))
                                node = v.one(job["where"])
                                ready = not v.partial and job["test"](node) is True
                        except TaskError as err:
                            if err.code not in ("missing","unavailable"):
                                raise
                            ready = False
                        now = time.monotonic()
                        check(now <= job["end"], "queued observation deadline", "timeout")
                        if not ready:
                            job["next"] = min(job["end"], now+job["delay"])
                            job["delay"] = min(.25, job["delay"]*1.7)
                            task.counts["yielded_waits"] += 1
                            progressed = True
                            continue
                        results[key] = dict(status="observed",polls=job["polls"])
                    lane.popleft()
                    completed.append(key)
                    progressed = True
                if not progressed:
                    due = min(q[0]["next"] for q in self.lanes.values() if q)
                    time.sleep(max(0, due-time.monotonic()))
            return results
        except TaskError as err:
            err.info.update(step=key, completed=completed)
            if err.code in {"input_conflict","window_changed","unknown","verification_failed"}:
                task.paused = True
            raise
        finally:
            task._running = False
