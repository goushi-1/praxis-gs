"""A transient layout during a component grab cannot authorize a mosaic."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_desktop_region as region


class CaptureScope(unittest.TestCase):
    setUp = region.Mosaic.setUp
    tearDown = region.Mosaic.tearDown
    read = region.Mosaic.read

    def changed(self, modify, at=3, captures=0):
        calls = []
        def displays():
            rows = deepcopy(self.b.monitors)
            calls.append(len(calls)+1)
            if calls[-1] in (at, at+1):
                modify(rows)
            return rows

        with patch.object(self.b, "displays", displays), self.assertRaises(region.d.TaskError) as err:
            self.task.virtual_desktop(self.selected, authorized=True)
        self.assertEqual(err.exception.code, "window_changed")
        self.assertEqual((self.grab.call_count, calls[-1]), (captures, at))

    def test_new_peer_inside_first_capture(self):
        self.changed(lambda rows: rows.append(dict(rows[0], id="extra", primary=False, bounds=[2,0,2,2])))

    def test_overlapping_peer(self):
        self.changed(lambda rows: rows[1].update(bounds=[0,0,1,2]))

    def test_peer_dpi(self):
        self.changed(lambda rows: rows[1].update(scale=1.25))

    def test_peer_gone_inside_second_capture(self):
        self.changed(lambda rows: rows.pop(0), 6, 1)

    def test_enumeration_order_after_first_capture(self):
        self.changed(lambda rows: rows.reverse(), 6, 1)

    def test_change_during_grab_discards_first_image(self):
        self.changed(lambda rows: rows[1].update(scale=1.5), 4, 1)

    def test_independent_single_display_has_its_own_scope(self):
        self.b.monitors[1]["scale"] = 1.25
        shot = self.task.screenshot(self.selected[0], authorized=True)
        self.assertEqual(shot.bounds, (0,0,2,2))
        self.grab.assert_called_once()
