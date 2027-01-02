"""Synthetic movement and takeover after the final target query."""
import unittest

import test_desktop_cursor_guard as cursor


class MoveHandoff(unittest.TestCase):
    exercise = cursor.PointerExit.exercise

    def test_move_drift(self):
        self.exercise("drift", True)

    def test_move_busy(self):
        self.exercise("busy", True)

    def test_move_missing(self):
        self.exercise("missing", True)

    def test_move_late_tick(self):
        self.exercise("tick", True)

    def test_move_late_front(self):
        self.exercise("front", True)

    def test_move_late_revocation(self):
        self.exercise("grant", True)

    def test_stable_move(self):
        self.exercise(None, True)
