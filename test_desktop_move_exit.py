"""Mouse movement shares the same final guard as hover."""
import unittest

import test_desktop_mouse_move as move
from test_desktop_pointer_exit import _after_monitor


class MoveExit(unittest.TestCase):
    def test_final_input(self):
        _after_monitor(self, move.MouseMove(), "input")

    def test_final_foreground(self):
        _after_monitor(self, move.MouseMove(), "foreground")

    def test_both_changed(self):
        _after_monitor(self, move.MouseMove(), "both")

    def test_stable(self):
        _after_monitor(self, move.MouseMove(), None)
