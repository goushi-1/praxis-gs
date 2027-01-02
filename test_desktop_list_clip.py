"""The whole list must fit each ancestor, including on readback."""
import unittest

import test_desktop_reveal as reveal


class Clipping(unittest.TestCase):
    setUp = reveal.Reveal.setUp
    tearDown = reveal.Reveal.tearDown
    reject = reveal.Reveal.reject

    def clip(self, bounds, *, after=False, hidden=False, outer=False):
        def wrap(data, parent, row):
            branch = parent
            for i in range(2):
                branch = reveal.widget("group", "Container", "group"+str(i),
                                       children=[branch], states=[])
                branch["bounds"] = [0,0,180,110]
                if i == int(outer) and (not after or self.b.log):
                    if bounds is None:
                        del branch["bounds"]
                    else:
                        branch["bounds"] = bounds
                    if hidden:
                        branch["visible"] = False
            data["tree"]["children"] = [branch]
        self.b.change = wrap

    def blocked(self, bounds, **options):
        self.clip(bounds, **options)
        self.assertNotEqual(self.w.capability(**reveal.CALL)["status"], "available")
        plan = self.w.capabilities([reveal.CALL])
        self.assertNotEqual(plan["items"][0]["status"], "available")
        with self.assertRaises(reveal.d.TaskError):
            self.w.scroll_to(reveal.ROW)
        self.reject()

    def test_only_the_row_would_fit(self):
        self.blocked([0,0,90,70])

    def test_clipped_by_grandparent(self):
        self.blocked([0,0,149,90], outer=True)

    def test_no_overlap(self):
        self.blocked([160,0,20,80])

    def test_missing_intermediate_bounds(self):
        self.blocked(None)

    def test_explicit_hidden_container(self):
        self.blocked([0,0,160,100], hidden=True)

    def test_clipped_after_delivery(self):
        self.clip([0,0,90,70], after=True)
        with self.assertRaises(reveal.d.TaskError) as stopped:
            self.w.perform(**reveal.CALL)
        self.assertTrue(self.t.paused)
        self.assertEqual(stopped.exception.info["delivery"], "acknowledged")
        with self.assertRaises(reveal.d.TaskError):
            self.w.perform(**reveal.CALL)
        self.assertEqual(len(self.b.log), 1)

    def test_exact_fit_success(self):
        self.clip([0,0,150,90])
        self.assertEqual(self.w.perform(**reveal.CALL)["delivery"], "confirmed")
        self.assertEqual(len(self.b.log), 1)
