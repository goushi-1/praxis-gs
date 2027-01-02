"""Process-wide surface discovery. No session state, input, or deduced window ownership."""
from contextlib import redirect_stdout
import io
import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

from test_desktop_queries import Application, cli, d, fixture, queries


def entry(kind="window", **options):
    return dict(dict(pid=100, surface_id="w-9", kind=kind, title="fixture",
                     item_count=None, unclassified=[]), **options)


class SurfaceQuery(unittest.TestCase):
    def setUp(self):
        self.b = Application()
        self.t = self.enterContext(d.DesktopTask(backend=self.b))
        self.anchor = self.t.inventory("demo.exe", pid=100, titles=True)["windows"][0]["exact"]
        self.b._surfaces = Mock(return_value=[entry()])
        self.b.snapshot = Mock(side_effect=AssertionError)

    def tearDown(self):
        self.assertFalse(self.b.log or self.b.invocations or self.t.write or self.t.grants)
        self.b.snapshot.assert_not_called()
        self.b.activate.assert_not_called()

    def read(self, **kw):
        return queries.list_surfaces(self.t, self.anchor, **kw)

    def refuse(self, code, **kw):
        with self.assertRaises(d.TaskError) as error:
            self.read(**kw)
        self.assertEqual(error.exception.code, code)
        self.assertEqual(error.exception.info["delivery"], "not_sent")
        self.assertNotIn("private", str(error.exception.info))

    def test_one_anchor_does_not_claim_siblings_or_leak_titles(self):
        self.b._surfaces.return_value += [entry(surface_id="w-10", title="private")]
        result = self.read()
        self.b._surfaces.assert_called_once_with(100)
        self.assertEqual(result, dict(scope="process", pid=100,
                         surfaces=[{"id":"w-9","type":"window"},{"id":"w-10","type":"window"}]))

    def test_independent_kinds_on_one_hwnd(self):
        self.b._surfaces.return_value += [entry("focused"), entry("sheet"), entry("menu", item_count=0)]
        rows = self.read()["surfaces"]
        self.assertEqual([item["type"] for item in rows], ["window","focused","sheet","menu"])
        self.assertEqual(rows[-1]["item_count"], 0)
        self.assertNotIn("item_count", rows[0])

    def test_unclassified_does_not_mean_absent(self):
        unread = ["menu","sheet"]
        self.b._surfaces.return_value = [entry(unclassified=unread)]
        row, = self.read()["surfaces"]
        unread.clear()
        self.assertEqual(row["unclassified"], ["menu","sheet"])

    def test_explicit_titles_preserve_missing_and_empty(self):
        self.b._surfaces.return_value += [entry("popover", surface_id="w-19", title=None),
                                          entry("menu", title="")]
        a, b, c = self.read(titles=True)["surfaces"]
        self.assertEqual(a["title"], "fixture")
        self.assertNotIn("title", b)
        self.assertEqual(c["title"], "")

    def test_duplicate_classification(self):
        self.b._surfaces.return_value += [entry(title="private")]
        self.refuse("ambiguous")

    def test_wrong_pid_rejects_entire_list(self):
        self.b._surfaces.return_value += [entry("menu",pid=101,title="private")]
        self.refuse("window_changed", titles=True)

    def test_same_hwnd_changed_title(self):
        self.b._surfaces.return_value = [entry(title="private")]
        self.refuse("window_changed")

    def test_unreadable_metadata(self):
        for values in (dict(surface_id="private"),dict(surface_id="w-0"),dict(surface_id="w-18446744073709551616"),
                       dict(kind="private"),dict(title=1),dict(unclassified=["private"]),
                       dict(item_count=True),dict(item_count=-1)):
            with self.subTest(values=values):
                self.b._surfaces.return_value = [entry(**values)]
                self.refuse("unavailable")

    def test_no_implicit_scope_from_malformed_provider_envelope(self):
        data = dict(scope="process", pid=100, owner_window=None, items=[entry()])
        for change in (dict(scope="window"), dict(pid=100.0), dict(owner_window="w-9"), dict(items=None)):
            with self.subTest(change=change), patch.object(d.Window, "process_surfaces", return_value=data | change):
                self.refuse("unavailable")

    def test_empty_report_never_grants_a_target(self):
        self.b._surfaces.return_value = []
        self.assertEqual(self.read(), {"scope": "process", "pid": 100, "surfaces": []})

    def test_bad_title_flag(self):
        self.refuse("not_sent", titles=1)
        self.b._surfaces.assert_not_called()

    def test_missing_instance(self):
        del self.anchor["process_instance"]
        self.refuse("not_sent")
        self.b._surfaces.assert_not_called()

    def test_input_changed_inside_provider(self):
        def change(pid):
            self.b.tick += 1
            return [entry()]
        self.b._surfaces.side_effect = change
        self.refuse("input_conflict")
        self.assertTrue(self.t.paused)

    def test_process_replaced(self):
        def change(pid):
            self.b.instance += 1
            return [entry()]
        self.b._surfaces.side_effect = change
        self.refuse("window_changed")

    def test_delivery_under_one_deadline(self):
        now = [10.]
        def delay(pid):
            now[0] += .05
            return [entry()]
        self.b._surfaces.side_effect = delay
        with patch.object(queries.time, "perf_counter", side_effect=lambda:now[0]):
            self.refuse("timeout", timeout_ms=40)
        self.b._surfaces.assert_called_once()

    def test_cancellation_stays_cancellation(self):
        signal = KeyboardInterrupt()
        self.b._surfaces.side_effect = signal
        with self.assertRaises(KeyboardInterrupt) as info:
            self.read()
        self.assertIs(info.exception, signal)
        self.b._surfaces.assert_called_once()

    def command(self, rows, *args):
        backend = Application()
        backend._surfaces = Mock(return_value=rows)
        with patch.object(d, "DesktopTask", return_value=d.DesktopTask(backend=backend)), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(self.anchor))), redirect_stdout(io.StringIO()) as out:
            code = cli.main(["list-surfaces", "--target-stdin", *args, "--json"])
        self.assertFalse(backend.log or backend.invocations)
        backend.activate.assert_not_called()
        return code, json.loads(out.getvalue())

    def test_cli_output(self):
        code, report = self.command([entry()], "--titles")
        self.assertEqual(code, 0)
        self.assertEqual(report, {"ok":True,"data":self.read(titles=True)})

    def test_cli_does_not_expose_a_partial_list(self):
        code, report = self.command([entry(),entry("menu",pid=200,title="private")],"--titles")
        self.assertEqual((code,report),(2,dict(ok=False,error=dict(code="window_changed",delivery="not_sent"))))

    def test_cli_requires_binding(self):
        with patch.object(d, "DesktopTask", side_effect=AssertionError), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["list-surfaces"]), 2)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"], "invalid_input")


@unittest.skipUnless(sys.platform == "win32" and os.getenv("GS_DESKTOP_LIVE_TEST") == "1",
                     "only opt-in disposable same-process windows")
class SurfaceQueryWindows(unittest.TestCase):
    def test_same_caption_separate_ids(self):
        with fixture.LiveLifecycle().fixture("pair", write=False) as (task, exe, root, proc, wait):
            info = task.inventory(exe.name, pid=proc.pid, titles=True)
            records = [r["exact"] for r in info["windows"] if "exact" in r]
            self.assertEqual(len(records), 2)
            ids = {record["window_id"] for record in records}
            self.assertEqual(len(ids), 2)
            for i, record in enumerate(records):
                result = queries.list_surfaces(task, record, titles=bool(i))
                self.assertEqual((result["scope"], result["pid"]), ("process", proc.pid))
                windows = {r["id"]: r for r in result["surfaces"] if r["type"] == "window"}
                self.assertTrue(ids <= windows.keys())
                for wid in ids:
                    self.assertEqual("title" in windows[wid], bool(i))
                    if i:
                        self.assertEqual(windows[wid]["title"], record["title"])
            self.assertEqual(task.counts["full_snapshots"], 0)
            self.assertFalse(task.write or task.grants)
