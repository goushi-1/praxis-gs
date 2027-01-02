"""Exercise transient exact window geometry in the public selection path."""
import unittest

import test_desktop_selection as base
from test_desktop_point_bounds import transient


class ReadRangeBounds(unittest.TestCase):
    def setUp(self):
        base.ReadRange.setUp(self)
        self.task, self.w = self.t, self.win
    tearDown = base.ReadRange.tearDown

    read = base.ReadRange.read

    def test_list_mismatch_before_selection_read(self):
        transient(self, self, self.read, 2)

    def test_list_mismatch_at_final_document_check(self):
        transient(self, self, self.read, 3)
