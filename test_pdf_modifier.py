"""Unit tests for utils/pdf_modifier.py — specifically the /K iteration fix."""

import unittest

import pikepdf

from utils.pdf_modifier import (
    _get_child_elements,
    _walk_struct_tree,
    _find_doc_element,
)


def _dict(**kwargs):
    """Helper to create pikepdf.Dictionary with string keys like /S, /K, etc."""
    return pikepdf.Dictionary({k: v for k, v in kwargs.items()})


class TestGetChildElements(unittest.TestCase):
    """Test _get_child_elements handles all /K variants correctly."""

    def test_none_returns_empty(self):
        self.assertEqual(_get_child_elements(None), [])

    def test_integer_mcid_returns_empty(self):
        """An integer /K is a leaf MCID, not a child StructElem."""
        self.assertEqual(_get_child_elements(pikepdf.Object.parse(b"5")), [])

    def test_single_dict_with_s_returns_list_of_one(self):
        """A single Dictionary /K with /S should be treated as one child."""
        child = pikepdf.Dictionary({"/S": pikepdf.Name("/Document")})
        result = _get_child_elements(child)
        self.assertEqual(len(result), 1)
        self.assertEqual(str(result[0].get("/S")), "/Document")

    def test_single_dict_without_s_returns_empty(self):
        """A Dictionary without /S (e.g. an MCR dict) is not a child StructElem."""
        mcr = pikepdf.Dictionary({"/Type": pikepdf.Name("/MCR"), "/MCID": 0})
        self.assertEqual(_get_child_elements(mcr), [])

    def test_array_of_struct_elems(self):
        """An Array of StructElem dicts should return all of them."""
        child1 = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure")})
        child2 = pikepdf.Dictionary({"/S": pikepdf.Name("/P")})
        arr = pikepdf.Array([child1, child2])
        result = _get_child_elements(arr)
        self.assertEqual(len(result), 2)

    def test_array_filters_out_integers(self):
        """Integers in an Array (MCIDs) should be skipped."""
        child = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure")})
        arr = pikepdf.Array([3, child, 7])
        result = _get_child_elements(arr)
        self.assertEqual(len(result), 1)
        self.assertEqual(str(result[0].get("/S")), "/Figure")

    def test_array_filters_out_mcr_dicts(self):
        """MCR dicts (no /S) in an Array should be skipped."""
        figure = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure")})
        mcr = pikepdf.Dictionary({"/Type": pikepdf.Name("/MCR"), "/MCID": 0})
        arr = pikepdf.Array([figure, mcr])
        result = _get_child_elements(arr)
        self.assertEqual(len(result), 1)
        self.assertEqual(str(result[0].get("/S")), "/Figure")


class TestWalkStructTree(unittest.TestCase):
    """Test _walk_struct_tree recurses correctly with single-dict /K."""

    def test_single_dict_k_recurses(self):
        """When /K is a single Dictionary (not an Array), the walker should recurse into it.

        This is the exact bug we fixed — previously `for child in k` on a Dictionary
        iterated its keys (strings) instead of treating it as a single child.
        """
        figure = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure"), "/K": 0})
        doc = pikepdf.Dictionary({
            "/S": pikepdf.Name("/Document"),
            "/K": pikepdf.Array([figure]),
        })
        # StructTreeRoot with /K as a single Dictionary (not wrapped in Array)
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
            "/K": doc,
        })

        visited = []

        def callback(elem, depth):
            s = elem.get("/S")
            if s is not None:
                visited.append((str(s), depth))

        _walk_struct_tree(root, callback)

        # Should visit /Document at depth 1 and /Figure at depth 2
        self.assertIn(("/Document", 1), visited)
        self.assertIn(("/Figure", 2), visited)

    def test_array_k_recurses(self):
        """Normal case: /K is an Array of children."""
        fig1 = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure")})
        fig2 = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure")})
        doc = pikepdf.Dictionary({
            "/S": pikepdf.Name("/Document"),
            "/K": pikepdf.Array([fig1, fig2]),
        })
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
            "/K": pikepdf.Array([doc]),
        })

        visited = []

        def callback(elem, depth):
            s = elem.get("/S")
            if s is not None:
                visited.append((str(s), depth))

        _walk_struct_tree(root, callback)

        self.assertEqual(len([v for v in visited if v[0] == "/Figure"]), 2)

    def test_integer_k_does_not_recurse(self):
        """An element with /K as integer should not recurse (it's a leaf MCID)."""
        leaf = pikepdf.Dictionary({"/S": pikepdf.Name("/Figure"), "/K": 3})
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
            "/K": pikepdf.Array([leaf]),
        })

        visited = []

        def callback(elem, depth):
            s = elem.get("/S")
            if s is not None:
                visited.append((str(s), depth))

        _walk_struct_tree(root, callback)

        # Should visit the Figure but not try to recurse further
        self.assertEqual(visited, [("/Figure", 1)])


class TestFindDocElement(unittest.TestCase):
    """Test _find_doc_element handles single-dict /K."""

    def test_finds_doc_in_single_dict_k(self):
        """When StructTreeRoot /K is a single /Document dict, it should be found."""
        doc = pikepdf.Dictionary({
            "/S": pikepdf.Name("/Document"),
            "/K": pikepdf.Array([]),
        })
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
            "/K": doc,
        })

        result = _find_doc_element(root)
        self.assertEqual(str(result.get("/S")), "/Document")

    def test_finds_doc_in_array_k(self):
        """Normal case: /K is an Array containing the /Document element."""
        doc = pikepdf.Dictionary({
            "/S": pikepdf.Name("/Document"),
            "/K": pikepdf.Array([]),
        })
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
            "/K": pikepdf.Array([doc]),
        })

        result = _find_doc_element(root)
        self.assertEqual(str(result.get("/S")), "/Document")

    def test_creates_doc_when_k_is_none(self):
        """When /K is absent, a new /Document element should be created."""
        root = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructTreeRoot"),
        })

        result = _find_doc_element(root)
        self.assertEqual(str(result.get("/S")), "/Document")


if __name__ == "__main__":
    unittest.main()
