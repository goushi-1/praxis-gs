"""Exercise transient exact window geometry in the public hit path."""
import unittest

import test_desktop_control_hit as base
from test_desktop_point_bounds import transient


class ControlHitBounds(unittest.TestCase):
    setUp = base.ControlHit.setUp
    tearDown = base.ControlHit.tearDown

    def test_exact_bounds_after_control_hit(self):
        transient(self, self, lambda: self.w.hit_test(self.selector), 2)
