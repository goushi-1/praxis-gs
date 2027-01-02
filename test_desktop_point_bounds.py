"""Nested exact lists are physical evidence even when all OS samples agree."""
import unittest
from unittest.mock import patch

import test_desktop_points as px


def transient(case, fixture, read, hits, *, after=False, peer=False):
    b = fixture.b
    windows = b.windows
    observed = []
    def listing(*args, **kwargs):
        rows = windows(*args, **kwargs)
        if kwargs.get("exact") and not observed and b.point_hit.call_count >= hits:
            target = next(r for r in rows if r["window_id"] == fixture.w.scope[0])
            observed.append(tuple(target["bounds"]))
            shifted = [230,20,280,130]
            if peer:
                fixture.task._listed_owner(dict(target, window_id="w-73", bounds=shifted))
            else:
                target["bounds"] = shifted
        return rows

    with patch.object(b, "windows", listing):
        if peer:
            case.assertEqual(read()["hit"], "inside_window")
        else:
            with case.assertRaises(px.d.TaskError) as failure:
                read()
            info = failure.exception.info
            case.assertEqual(info["delivery"], "unknown" if after else "not_sent")
            if after:
                case.assertTrue(fixture.task.paused and fixture.task._unconfirmed_dispatch)
                fixture.task.resume(inspected=True)
                with case.assertRaises(px.d.TaskError):
                    read()
            else:
                case.assertEqual(failure.exception.code, "window_changed")
    case.assertEqual(observed, [(-500,20,280,130)])
    case.assertFalse(b.log)
    case.assertNotIn(fixture.w.scope[0], fixture.task._retired)
    if hasattr(b, "pointer_move"):
        case.assertEqual(b.pointer_move.call_count, int(after))


class PointBounds(unittest.TestCase):
    setUp = px.Points.setUp
    tearDown = px.Points.tearDown

    def read(self):
        return self.w.point(20,4)

    def test_final_list_contradicts_both_physical_reads(self):
        transient(self, self, self.read, 2)
        self.assertEqual(self.read()["hit"], "inside_window")

    def test_first_list_change_is_not_forgotten(self):
        transient(self, self, self.read, 1)

    def test_another_hwnd_does_not_change_the_result(self):
        transient(self, self, self.read, 2, peer=True)

    def test_all_active_scopes_for_the_same_window_see_the_change(self):
        with self.assertRaises(px.d.TaskError) as failure:
            with px.points._fixed_frame(self.w) as require:
                require((-500,20,280,130))
                transient(self, self, self.read, 2)
        self.assertEqual(failure.exception.code, "window_changed")
        self.assertEqual(self.read()["hit"], "inside_window")

    def test_list_in_another_task_is_irrelevant(self):
        with px.d.DesktopTask(backend=px.Frames()) as other:
            alias, = px._windows(other,"demo.exe")
            with px.points._fixed_frame(self.w) as require:
                require((-500,20,280,130))
                other._listed_owner(dict(window_id=alias.scope[0], pid=100,
                                         title=alias.title, bounds=[230,20,280,130]))
