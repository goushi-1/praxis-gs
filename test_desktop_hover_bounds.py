"""Exercise transient exact window geometry in the public hover path."""
import unittest

import test_desktop_hover as base
from test_desktop_point_bounds import transient


class HoverBounds(unittest.TestCase):
    setUp = base.Hover.setUp
    allow = base.Hover.allow
    execute = base.Hover.execute
    move = base.Hover.move

    def test_before_movement(self):
        self.allow()
        transient(self, self, self.execute, 2)

    def test_after_movement(self):
        self.allow()
        transient(self, self, self.execute, 4, after=True)
