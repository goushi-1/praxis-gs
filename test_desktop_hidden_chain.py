"""A descendant's positive claim does not override an invisible container."""
import unittest

import test_desktop_queries as queries


class HiddenChain(unittest.TestCase):
    setUp = queries.Queries.setUp
    tearDown = queries.Queries.tearDown
    read = queries.Queries.read
    change = queries.Queries.change

    def verify(self, want, *, parent=False, root=True, **flags):
        def update(node, data):
            data["tree"]["visible"] = root
            data["tree"]["children"][0]["visible"] = parent
            node.update(flags)

        self.change(update)
        result = self.read("is", "visible")
        self.assertIs(result["result"], want)
        self.assertIs(result["applicable"], want is not None)

    def test_explicit_hidden_container(self):
        self.verify(False)

    def test_hidden_root_above_visible_container(self):
        self.verify(False, parent=True, root=False)

    def test_contradiction_with_boolean(self):
        self.verify(None, visible=True)

    def test_contradiction_with_positive_state(self):
        self.verify(None, states=["visible"])

    def test_negative_evidence_agrees(self):
        self.verify(False, visible=False)

    def test_visible_container_and_child(self):
        self.verify(True, parent=True, visible=True)

    def test_missing_child_bounds(self):
        self.verify(None, parent=True, bounds=None)
