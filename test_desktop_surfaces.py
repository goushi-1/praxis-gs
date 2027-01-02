"""A surface label is not a window ownership edge."""
import ctypes as C
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import test_desktop_inventory as fixtures
from test_desktop_inventory import Catalog, d

with patch.object(sys,"path",[str(Path(d.__file__).parent), *sys.path]):
    import desktop_surfaces


def surfaces(hwnd, label="window", missing=()):
    return dict(pid=100, surface_id=f"w-{hwnd}", kind=label,
                title="must not disclose", unclassified=list(missing))


class Ownership(unittest.TestCase):
    def setUp(self):
        self.b = Catalog()
        for hwnd, owner in ((10,"w-9"), (11,"w-10"), (12,None), (13,"w-12")):
            self.b.states[hwnd] = dict(self.b.states[9], owner_id=owner)
            self.b.hosts[hwnd] = (100,8)
            self.b.names[hwnd] = "fixture"
            self.b.dll[hwnd] = dict(self.b.dll[9],window_id=f"w-{hwnd}")
        self.labels = [surfaces(9,missing=["menu"]), surfaces(10,"sheet"),surfaces(11,"menu"),
                       surfaces(13,"menu"),surfaces(77,"popover")]
        # The root really is the attached window. Keep private decoy labels
        # on the other surfaces; a changed root caption is a different test.
        self.labels[0]["title"] = self.b.names[9]
        self.b._surfaces = Mock(return_value=self.labels)
        self.b.descendants = Mock(return_value=[])
        self.task = self.enterContext(d.DesktopTask(backend=self.b))
        row = next(x for x in self.task.inventory("demo.exe")["windows"] if x["window_id"]=="w-9")
        self.w = self.task.attach_exact(row["exact"])
        self.old = self.w.inspect()

    def tearDown(self):
        self.b.activate.assert_not_called()
        self.assertFalse(self.b.log or self.task.grants)

    def reject(self,code,**kw):
        with self.assertRaises(d.TaskError) as e:
            self.w.owned_surfaces(**kw)
        self.assertEqual((e.exception.code,e.exception.info["delivery"]), (code,"not_sent"))
        self.assertNotIn("items", e.exception.info)

    def _late_change(self, mutate, *, children=False):
        def labels(pid):
            if self.b._surfaces.call_count == 2:
                mutate()
            return self.labels
        self.b._surfaces.side_effect = labels
        self.reject("window_changed", children=children)
        self.assertEqual(self.b._surfaces.call_count, 2)
        self.assertFalse(self.old._current())
        self.assertNotIn("w-9", self.task._retired)

    def test_owned_root_moves_to_sibling_in_second_classification(self):
        self._late_change(lambda: self.b.states[10].update(owner_id="w-12"))

    def test_nested_popup_changes_direct_owner_within_family(self):
        self._late_change(lambda: self.b.states[11].update(owner_id="w-9"))

    def test_new_member_in_second_classification(self):
        self._late_change(lambda: self.b.states[13].update(owner_id="w-10"))

    def test_child_parent_changes_in_second_classification(self):
        chain = [dict(window_id="w-21", parent_id="w-9", pid=100, thread_id=8,
                      class_name="Edit", enabled=True, visible=True),
                 dict(window_id="w-22", parent_id="w-21", pid=100, thread_id=8,
                      class_name="Edit", enabled=True, visible=True)]
        self.b.descendants.side_effect = lambda h, *_: chain if h == 9 else []
        self._late_change(lambda: chain[1].update(parent_id="w-9"), children=True)

    def test_root_temporarily_owned_during_second_classification(self):
        def labels(_):
            if self.b._surfaces.call_count == 2:
                with patch.dict(self.b.states[9], owner_id="w-12"):
                    self.w.verify()
            return self.labels
        self.b._surfaces.side_effect = labels
        self.reject("window_changed")
        self.assertFalse(self.old._current())
        self.assertNotIn("w-9", self.task._retired)
        self.assertEqual(len(self.w.owned_surfaces()["items"]), 3)

    def test_observed_popup_owner_change_then_return(self):
        def probe():
            with patch.dict(self.b.states[10], owner_id="w-12"):
                nested = self.task.inventory("demo.exe")
                self.assertEqual(next(r for r in nested["windows"]
                                      if r["window_id"] == "w-10")["owner_id"], "w-12")
        self._late_change(probe)

    def test_second_walk_reparents_popup_without_labels(self):
        roots = []
        def change(hwnd, *_):
            if hwnd == 9:
                roots.append(hwnd)
                if len(roots) == 2:
                    self.b.states[10]["owner_id"] = "w-12"
            return []
        self.b.descendants.side_effect = change
        self.reject("window_changed", children=True, classify=False)
        self.b._surfaces.assert_not_called()
        self.assertFalse(self.old._current())

    def test_sibling_popup_seen_joining_temporarily(self):
        def probe():
            with patch.dict(self.b.states[13], owner_id="w-10"):
                self.task.inventory("demo.exe")
        self._late_change(probe)

    def test_unrelated_tree_drift_keeps_its_own_scope(self):
        def labels(_):
            self.b.states[13]["enabled"] = not self.b.states[13]["enabled"]
            return self.labels
        self.b._surfaces.side_effect = labels
        self.assertEqual(len(self.w.owned_surfaces()["items"]), 3)
        self.assertEqual(self.b._surfaces.call_count, 2)
        self.assertTrue(self.old._current())

    def test_exact_chains_only(self):
        report = self.w.owned_surfaces()
        rows = {i["window_id"]:i for i in report["items"]}
        self.assertEqual(set(rows),{"w-9","w-10","w-11"})
        self.assertEqual(rows["w-9"]["unclassified"],["menu"])
        self.assertEqual(rows["w-10"]["kinds"],["sheet"])
        self.assertEqual(rows["w-11"]["kinds"],["menu"])
        self.assertEqual(rows["w-11"]["owner_id"],"w-10")
        self.assertEqual(report["unattributed"],2)
        self.assertNotIn("must not disclose",str(report))
        self.assertNotIn("fixture",str(report))
        self.assertTrue(self.old._current())
        self.b.descendants.assert_not_called()

    def test_owner_disabled_alone_does_not_prove_modal(self):
        self.b.states[9]["enabled"] = False
        self.labels.clear()
        report = self.w.owned_surfaces()
        self.assertTrue(all(not r["kinds"] for r in report["items"]))

    def test_subtree_query_after_owner_swap(self):
        def swap(_):
            self.b.states[10]["owner_id"]="w-12"
            return self.labels
        self.b._surfaces.side_effect = swap
        self.reject("window_changed")
        self.assertFalse(self.old._current())

    def test_no_inferred_links_with_missing_owner(self):
        self.b.states[10]["owner_id"]="w-88"
        result = self.w.owned_surfaces()
        self.assertEqual([r["window_id"] for r in result["items"]],["w-9"])

    def test_cycle_cannot_yield_partial_results(self):
        self.b.states[10]["owner_id"]="w-11"
        self.reject("unavailable")

    def test_limit_and_deadline(self):
        self.reject("unavailable",limit=2)
        self.b._surfaces.side_effect=TimeoutError()
        self.reject("timeout")

    def _nested_walk(self, change, *, during=2, other_root=False, aborted=False):
        records = self.task.inventory("demo.exe")["windows"]
        wid = "w-12" if other_root else "w-9"
        alias = self.task.attach_exact(next(r for r in records if r["window_id"] == wid)["exact"], depth=8)
        nested = False
        def children(hwnd, pid, *unused):
            if hwnd != (12 if other_root else 9):
                return []
            parent = 9 if not other_root else 12
            edges = [(20, parent), (21, 20)]
            if nested and change == "reparent":
                edges[-1] = (21, parent)
            if nested and change == "missing":
                edges.pop()
            if nested and change == "added":
                edges.append((22, 21))
            return [dict(window_id=f"w-{child}", parent_id=f"w-{direct}", pid=pid,
                         class_name="Edit", thread_id=8, visible=True,
                         enabled=not (change == "disabled" and nested and child == 21))
                    for child, direct in edges]

        def classify(pid):
            nonlocal nested
            if self.b._surfaces.call_count == during:
                nested = True
                try:
                    if aborted:
                        with self.assertRaises(d.TaskError):
                            alias.owned_surfaces(children=True, limit=2, classify=False)
                    else:
                        view = alias.owned_surfaces(children=True, classify=False)
                        actual = {r["window_id"]:r["parent_id"] for r in view["items"]}
                        if change == "reparent":
                            self.assertEqual(actual["w-21"], wid)
                finally:
                    nested = False
            return self.labels

        self.b.descendants.side_effect = children
        self.b._surfaces.side_effect = classify
        if other_root or change == "stable":
            result = self.w.owned_surfaces(children=True)
            self.assertEqual(len(result["items"]), 3 if other_root else 5)
            self.assertTrue(self.old._current())
        else:
            self.reject("window_changed", children=True)
            self.assertFalse(self.old._current())
            self.assertFalse(self.task._retired)
            self.assertEqual(len(self.w.owned_surfaces(children=True)["items"]), 5)

    def _cancel_nested(self, *, labels=True, fail=KeyboardInterrupt, during=2):
        rows = self.task.inventory("demo.exe")["windows"]
        def attach(index):
            entry = next(r["exact"] for r in rows if r["window_id"] == f"w-{index}")
            return self.task.attach_exact(entry, depth=7)

        alias, other = attach(9), attach(12)
        peer = other.inspect()
        alias.inspect()
        old = alias.inspect(subtree={"id":"g0"})
        cursor = old.page({}, limit=1)["next_cursor"]
        iterator = old.iter_query({})
        self.assertTrue(cursor and old._current() and alias._subroots)
        next(iterator)
        parent = 20
        calls = []
        observed = []
        cancel = fail("stop")
        def children(hwnd, pid, *args):
            if hwnd != 9:
                return []
            return [dict(window_id=f"w-{key}", parent_id=f"w-{owner}", pid=pid, thread_id=8,
                         class_name="Edit", visible=True, enabled=True) for key,owner in [(20,9),(21,parent)]]

        def interrupt():
            nonlocal parent
            calls.append(1)
            if len(calls) != during:
                return
            parent = 9
            try:
                result = self.w.owned_surfaces(children=True, classify=False)
                observed.append(next(r["parent_id"] for r in result["items"] if r["window_id"] == "w-21"))
            finally:
                parent = 20
            raise cancel

        def classify(pid):
            interrupt()
            return self.labels

        original = desktop_surfaces._children
        def walk(task, source, hwnd, *args):
            answer = original(task, source, hwnd, *args)
            if hwnd == 9:
                interrupt()
            return answer

        self.b.descendants.side_effect = children
        hook = (patch.object(self.b, "_surfaces", side_effect=classify) if labels else
                patch.object(desktop_surfaces, "_children", side_effect=walk))
        with hook, self.assertRaises(fail) as caught:
            self.w.owned_surfaces(children=True, classify=labels)
        self.assertIs(caught.exception, cancel)
        self.assertEqual(observed, ["w-9"])
        self.assertFalse(old._current() or alias._subroots or self.task._retired)
        self.assertIsNone(alias.latest)
        self.assertIsNone(old.one({"id":"field0"})["ref_id"])
        self.assertFalse(desktop_surfaces._walks.get())
        self.assertTrue(peer._current())
        with self.assertRaises(d.TaskError):
            old.page({}, limit=1, cursor=cursor)
        with self.assertRaises(d.TaskError):
            next(iterator)
        with self.assertRaises(d.TaskError):
            alias.inspect(subtree={"id":"g0"})
        self.assertTrue(self.w.owned_surfaces(children=True, classify=False)["items"])
        alias.inspect()
        self.assertTrue(alias.inspect(subtree={"id":"g0"})._current())

    def test_child_cancel_in_second_classification(self):
        self._cancel_nested()

    def test_child_cancel_in_second_hierarchy_walk(self):
        self._cancel_nested(labels=False)

    def test_child_cancel_in_first_hierarchy_walk(self):
        self._cancel_nested(labels=False, during=1)

    def test_child_exit_in_first_classification(self):
        self._cancel_nested(fail=SystemExit, during=1)

    def test_child_provider_abort_invalidates_own_alias(self):
        self._cancel_nested(fail=RuntimeError)

    def test_nested_child_parent_changes_only_in_first_classification(self):
        self._nested_walk("reparent", during=1)

    def test_nested_child_parent_changes_only_in_last_classification(self):
        self._nested_walk("reparent")

    def test_nested_child_seen_in_aborted_walk(self):
        self._nested_walk("reparent", aborted=True)

    def test_nested_child_temporarily_missing(self):
        self._nested_walk("missing")

    def test_nested_child_temporarily_present(self):
        self._nested_walk("added")

    def test_nested_child_becomes_disabled(self):
        self._nested_walk("disabled")

    def test_nested_other_root_child_changes(self):
        self._nested_walk("reparent", other_root=True)

    def test_nested_child_unchanged(self):
        self._nested_walk("stable")

    def test_reparent_in_nested_topology_only_walk(self):
        parent = [9]
        def children(hwnd, *unused):
            if hwnd != 9:
                return []
            return [dict(window_id=f"w-{n}", parent_id=f"w-{p}", pid=100, thread_id=8,
                         class_name="Edit", enabled=True, visible=True)
                    for n, p in ((20, 9), (21, parent[0]))]
        self.b.descendants.side_effect = children
        original = desktop_surfaces._children
        probes = []
        def nested(task, source, hwnd, *args):
            rows = original(task, source, hwnd, *args)
            if hwnd == 9:
                probes.append(parent[0])
                if len(probes) == 2:
                    parent[0] = 20
                    try:
                        report = self.w.owned_surfaces(children=True, classify=False)
                        observed = {r["window_id"]:r["parent_id"] for r in report["items"]}
                        self.assertEqual(observed["w-21"], "w-20")
                    finally:
                        parent[0] = 9
            return rows
        with patch.object(desktop_surfaces, "_children", side_effect=nested):
            self.reject("window_changed", children=True, classify=False)
        self.assertFalse(self.old._current())
        self.b._surfaces.assert_not_called()

    def test_other_task_with_same_hwnd_has_no_child_lease(self):
        backend = Catalog()
        backend.descendants = Mock(return_value=[
            dict(window_id="w-20", parent_id="w-9", pid=100, thread_id=8,
                 class_name="Button", enabled=True, visible=True)])
        with d.DesktopTask(backend=backend) as task:
            other = task.attach_exact(task.inventory("demo.exe")["windows"][0]["exact"])
            def labels(pid):
                self.assertEqual(len(other.owned_surfaces(children=True, classify=False)["items"]), 2)
                return self.labels
            self.b._surfaces.side_effect = labels
            self.assertEqual(len(self.w.owned_surfaces(children=True)["items"]), 3)
        self.assertTrue(self.old._current())

    def test_children_have_independent_parent_edges(self):
        def child(hwnd,pid,*args):
            if hwnd!=10:
                return []
            return [dict(pid=pid,thread_id=8,class_name="STATIC",enabled=True,visible=True,
                         window_id=f"w-{n}",parent_id=f"w-{p}") for n,p in [(20,10),(21,20)]]
        self.b.descendants.side_effect = child
        result = self.w.owned_surfaces(children=True)
        rows = {i["window_id"]:i for i in result["items"]}
        self.assertEqual((rows["w-21"]["relation"],rows["w-21"]["parent_id"]),("child","w-20"))
        self.assertEqual(len(rows),5)
        self.reject("unavailable",limit=4,children=True)

    def test_reject_foreign_child_and_orphan(self):
        row = dict(pid=123, thread_id=8,class_name="Edit",enabled=True,visible=True,
                   window_id="w-20",parent_id="w-9")
        self.b.descendants.side_effect=lambda hwnd,*_: [row] if hwnd==9 else []
        self.reject("unavailable",children=True)
        row.update(pid=100,parent_id="w-88")
        self.reject("window_changed",children=True)

    def test_known_top_level_reused_in_child_listing(self):
        row = dict(pid=100, thread_id=91, class_name="Fixture", enabled=True, visible=True,
                   window_id="w-12", parent_id="w-9")
        self.b.descendants.side_effect = lambda hwnd,*_: [row] if hwnd==9 else []
        self.reject("window_changed", children=True)
        self.assertIn("w-12",self.task._retired)
        self.assertNotIn("w-9",self.task._retired)
        self.w.verify()

    def _dock(self, *, during=1, classify=True, cancel=False):
        # B and C are distinct top-level windows. The owner tokens of B
        # stay unchanged even when it becomes a child of A.
        b = self.b
        b.hosts[14] = b.hosts[12]
        b.states[14] = b.states[12].copy()
        b.dll[14] = dict(b.dll[12], window_id="w-14")
        b.names[14] = b.names[12]
        rows = self.task.inventory("demo.exe")["windows"]

        def attach(hwnd, depth):
            row = next(r for r in rows if r["window_id"] == f"w-{hwnd}")
            return self.task.attach_exact(row["exact"], depth=depth)

        other = attach(14, 8).inspect()
        alias, peer = attach(12, 7), attach(12, 16)
        alias.inspect()
        alias.inspect(subtree={"id":"g0"})
        peer.inspect()
        old = peer.inspect(subtree={"id":"g0"})
        page = old.page({}, limit=1)["next_cursor"]
        it = old.iter_query({})
        next(it)
        self.assertTrue(page and old._current() and old.one({"id":"field0"})["ref_id"])
        self.assertTrue(peer._subroots)
        interrupt = KeyboardInterrupt("stop after observing B")
        visits = []

        def walk(hwnd, pid, *args):
            if hwnd != 9:
                return []
            visits.append(hwnd)
            if len(visits) != during:
                return []
            if not cancel:
                return [dict(window_id="w-12", parent_id="w-9", pid=pid, thread_id=8,
                             class_name="Fixture", visible=True, enabled=True)]
            # Exercise the real visit callback. GetAncestor succeeds before
            # the next property read is interrupted, so no row is returned.
            provider = object.__new__(desktop_surfaces._Win32)
            provider.owner_thread = Mock(return_value=b.hosts[12])
            provider.callback = lambda fn: fn
            provider.class_name = Mock(side_effect=interrupt)
            parent = Mock(return_value=9)
            enum = lambda root, fn, data: fn(12, data)
            with patch.object(desktop_surfaces.C, "WinDLL", create=True), \
                    patch.object(desktop_surfaces, "_function", side_effect=[parent, enum]):
                try:
                    return desktop_surfaces._children(self.task, provider, hwnd, pid, *args)
                finally:
                    parent.assert_called_once_with(12, 1)
                    provider.owner_thread.assert_called_once_with(12)

        b.descendants.side_effect = walk
        if cancel:
            with self.assertRaises(KeyboardInterrupt) as err:
                self.w.owned_surfaces(children=True, classify=classify)
            self.assertIs(err.exception, interrupt)
        else:
            self.reject("window_changed", children=True, classify=classify)
        self.assertEqual(visits, [9]*during)
        self.assertFalse(old._current())
        self.assertIsNone(old.one({"id":"field0"})["ref_id"])
        for win in (alias, peer):
            self.assertFalse(win._subroots)
            self.assertIsNone(win.latest)
            with self.assertRaises(d.TaskError):
                win.inspect(subtree={"id":"g0"})
        with self.assertRaises(d.TaskError):
            old.page({}, limit=1, cursor=page)
        with self.assertRaises(d.TaskError):
            next(it)
        self.assertTrue(other._current())
        self.assertFalse(self.task._retired or desktop_surfaces._walks.get())
        peer.inspect()
        self.assertTrue(peer.inspect(subtree={"id":"g0"})._current())

    def test_docked_frame_loses_all_aliases(self):
        self._dock()

    def test_docked_frame_without_classification(self):
        self._dock(classify=False, during=2)

    def test_docked_frame_during_final_walk(self):
        self._dock(during=3)

    def test_docked_frame_before_first_callback_cancellation(self):
        self._dock(cancel=True)

    def test_docked_frame_before_last_callback_cancellation(self):
        self._dock(during=3, classify=False, cancel=True)

    def _temporary_dock(self, *, outer=True, other=False):
        # A nested query observes an owned window of the first family
        # as a child of the second family. There is no second child row
        # for this HWND after the provider restores the original state.
        b = self.b
        rows = self.task.inventory("demo.exe")["windows"]
        peer = self.task.attach_exact(next(r["exact"] for r in rows if r["window_id"]=="w-12"))
        moved = 13 if other else 11
        observed = []
        handles = b.handles

        def top(*args):
            return {k:v for k,v in handles(*args).items() if k != moved}

        def children(hwnd, pid, *args):
            return [] if hwnd != 12 else [
                dict(window_id=f"w-{moved}", parent_id="w-12", pid=pid, thread_id=8,
                     class_name="Fixture", visible=True, enabled=True)]

        def classify(pid):
            if b._surfaces.call_count == 2:
                with patch.object(b, "handles", side_effect=top), patch.dict(b.dll), \
                        patch.object(b, "descendants", side_effect=children):
                    b.dll.pop(moved)
                    view = peer.owned_surfaces(children=True, classify=False)
                    observed.extend(r["window_id"] for r in view["items"] if r["relation"] == "child")
            return self.labels

        b._surfaces.side_effect = classify
        if other:
            self.assertEqual(len(self.w.owned_surfaces(children=outer)["items"]), 3)
            self.assertTrue(self.old._current())
        else:
            self.reject("window_changed", children=outer)
            self.assertFalse(self.old._current())
        self.assertEqual(observed, [f"w-{moved}"])
        self.assertFalse(self.task._retired)

    def test_nested_dock_of_owned_frame(self):
        self._temporary_dock()

    def test_nested_dock_with_top_level_outer_query(self):
        self._temporary_dock(outer=False)

    def test_nested_dock_outside_requested_family(self):
        self._temporary_dock(other=True)

    def _partial_child(self, first, second, name, parent):
        # Exercise the low-level callback even on simulation-only hosts.
        provider = object.__new__(desktop_surfaces._Win32)
        provider.owner_thread = Mock(side_effect=[first,second])
        provider.callback = lambda f: f
        provider.enabled = provider.visible = lambda hwnd: True
        def read_class(hwnd, dest, size):
            dest.value = name
            return len(name)
        provider.class_name = read_class
        def bind(lib, fn, *args):
            if fn == "GetAncestor":
                return lambda hwnd, flag: parent
            self.assertEqual(fn, "EnumChildWindows")
            return lambda hwnd, cb, data: cb(12, data)
        with patch.object(desktop_surfaces.C, "WinDLL", create=True), \
                patch.object(desktop_surfaces,"_function",side_effect=bind):
            with self.assertRaises((d.TaskError,PermissionError)):
                desktop_surfaces._children(self.task, provider, 9, 100, lambda: 50, 10)
        self.assertNotIn("w-9", self.task._retired)
        self.w.verify()

    def test_first_child_owner_change_survives_parent_failure(self):
        self._partial_child((222,8), (100,8), "Fixture", None)
        self.assertIn("w-12",self.task._retired)

    def test_child_class_change_survives_parent_failure(self):
        self._partial_child((100,8), (100,8), "NewFrame", None)
        self.assertIn("w-12",self.task._retired)

    def test_final_child_thread_change_cannot_restore_old_window(self):
        self._partial_child((100,8), (100,91), "Fixture", 9)
        self.assertIn("w-12",self.task._retired)

    def test_temporarily_unreadable_child_is_not_replacement(self):
        self._partial_child((100,8), PermissionError(), "Fixture", 9)
        self.assertNotIn("w-12",self.task._retired)

    def test_hierarchy_only_does_not_claim_semantic_evidence(self):
        self.b._surfaces.side_effect=TimeoutError()
        web = self.w.owned_surfaces(classify=False)
        self.assertEqual({i["window_id"] for i in web["items"]},{"w-9","w-10","w-11"})
        self.assertFalse(web["classified"])
        self.assertIsNone(web["unattributed"])
        self.assertFalse(any(i["kinds"] or i["unclassified"] for i in web["items"]))
        self.b._surfaces.assert_not_called()
        self.reject("timeout")

    def test_hierarchy_only_still_requires_both_observations(self):
        def change(*args):
            self.b.states[10]["owner_id"]="w-12"
            return []
        self.b.descendants.side_effect=change
        self.reject("window_changed",children=True,classify=False)
        self.b._surfaces.assert_not_called()

    def test_hierarchy_only_requires_explicit_boolean(self):
        self.reject("not_sent",classify=0)
        self.b._surfaces.assert_not_called()

    def test_conflict_invalidates_view(self):
        self.b._surfaces.side_effect=lambda _: setattr(self.b,"tick",33) or self.labels
        self.reject("input_conflict")
        self.assertTrue(self.task.paused)
        self.assertFalse(self.old._current())

    def test_pid_only_api_keeps_its_original_scope(self):
        before = self.w.process_surfaces()
        self.assertIsNone(before["owner_window"])
        self.assertEqual(before["items"],self.labels)
        self.labels.append(dict(surfaces(9),pid=999))
        self.reject("unavailable")


@unittest.skipUnless(sys.platform=="win32" and os.getenv("GS_DESKTOP_LIVE_TEST")=="1",
                     "opt-in Win32 ownership fixture")
class LiveFamily(unittest.TestCase):
    programs = fixtures.LiveInventory.programs
    wid = staticmethod(fixtures.LiveInventory.wid)

    def test_family_and_sibling_are_separate(self):
        self._family("family",True)

    def test_owner_paths_do_not_require_slow_menu_classification(self):
        self._family("family-idle",False)

    def _family(self,scenario,classify):
        with self.programs(scenario) as (task, app, instances, _):
            folder, proc = instances[0]
            census = task.inventory(app, pid=proc.pid)
            expected = {key:self.wid(folder,key) for key in ("one","two","owned","nested","unrelated","control")}
            records = {r["window_id"]:r["exact"] for r in census["windows"] if "exact" in r}
            self.assertEqual(set(records),{expected["one"],expected["two"]})
            for key,members in [("one",("one","owned","nested","control")), ("two",("two","unrelated"))]:
                win = task.attach_exact(records[expected[key]])
                report = (win.owned_surfaces(children=True, timeout_ms=6000) if classify else
                          win.owned_surfaces(children=True, classify=False, timeout_ms=6000))
                items = {r["window_id"]:r for r in report["items"]}
                # The application thread can own a hidden default IME. Verify
                # the system-reported handle AND its owner independently. Do
                # not whitelist the class or subtract unexplained windows.
                ime = C.WinDLL("imm32",winmode=0x800).ImmGetDefaultIMEWnd
                ime.restype, ime.argtypes = C.c_void_p, [C.c_void_p]
                owner = C.WinDLL("user32",winmode=0x800).GetWindow
                owner.restype, owner.argtypes = C.c_void_p, [C.c_void_p,C.c_uint]
                wanted = {expected[name] for name in members}
                helper = ime(win.hwnd)
                if helper and (parent := f"w-{owner(helper,4)}") in wanted:
                    hid=f"w-{helper}"
                    self.assertNotIn(hid,expected.values())
                    self.assertEqual((items[hid]["class_name"],items[hid]["owner_id"],
                                      items[hid]["relation"],items[hid]["visible"]),("IME",parent,"owned",False))
                    wanted.add(hid)
                self.assertEqual(set(items),wanted)
                self.assertEqual(report["delivery"],"not_sent")
                if classify:
                    self.assertIn("window",items[expected[key]]["kinds"])
                    self.assertTrue(report["classified"])
                else:
                    self.assertFalse(report["classified"])
                    self.assertIsNone(report["unattributed"])
                if key=="one":
                    self.assertEqual(items[expected["control"]]["parent_id"],expected["owned"])
                    self.assertEqual(items[expected["nested"]]["owner_id"],expected["owned"])
                print("Verified",key,"topology",sorted(row["relation"] for row in items.values()))
