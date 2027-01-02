"""Exercise transient exact window geometry in the public move path."""
import unittest

import test_desktop_mouse_move as base
from test_desktop_point_bounds import transient


class MouseMoveBounds(unittest.TestCase):
    setUp = base.MouseMove.setUp
    allow = base.MouseMove.allow
    execute = base.MouseMove.execute
    move = base.MouseMove.move

    def test_before_movement(self):
        self.allow()
        transient(self, self, self.execute, 2)

    def test_after_movement(self):
        self.allow()
        transient(self, self, self.execute, 4, after=True)
