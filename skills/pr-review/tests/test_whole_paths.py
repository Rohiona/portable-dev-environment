"""Exercise the persisted semantic joins without a scanner or native database."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import whole_paths
from prreview.core import Problem


class Graph:
    """Stand in for the unordered rows from the three fixed read queries."""

    def __init__(self):
        self.nodes = {}
        self.edges = []
        self.file = "widgets/visitor's.tsx"
        self.files = {rev: self.add("File", rev=rev) for rev in ("before", "repo")}

    def add(self, kind, name="", rev="repo", lo=1, hi=None):
        i = len(self.nodes) + 1
        self.nodes[i] = (i, rev, self.file, kind, name, lo, hi or lo, False)
        return i

    def link(self, src, rel, dest):
        self.edges.append((src, rel, dest))
        return dest

    def fn(self, name, rev="repo"):
        return self.link(self.files[rev], "DEFINES", self.add("ArrowFunction", name, rev))

    def render(self, owner, target, line=1):
        rev = self.nodes[owner][1]
        site = self.link(owner, "MARKUP", self.add("JsxSelfClosingElement", "Item", rev, line))
        self.link(site, "RENDERS", target)
        return site

    def call(self, owner, dest=None):
        site = self.link(owner, "INVOKES", self.add("CallExpression"))
        if dest is not None:
            self.link(site, "CALLS", dest)
        return site

    def handler(self, owner, target):
        event = self.link(owner, "HANDLER", self.add("JsxAttribute", "onClick"))
        return self.link(event, "HANDLES", target)

    def execute(self, conn, query, **values):
        assert self.file not in query
        if "relations" in values:
            return [row for row in reversed(self.edges) if row[1] in values["relations"]]
        if "ids" in values:
            return [self.nodes[i] for i in reversed(values["ids"])]
        assert "DEFINES" in query
        rows = []
        for _, rel, node in self.edges:
            if rel == "DEFINES":
                i, rev, file, _, name, *_ = self.nodes[node]
                rows.append((rev, file, name, i))
        return rows

    def index(self):
        with patch.object(whole_paths, "execute", self.execute):
            return whole_paths.Index(None)


class Paths(unittest.TestCase):
    def setUp(self):
        graph = self.graph = Graph()
        self.old_item = graph.fn("Item", "before")
        self.item = graph.fn("Item")
        self.mode = graph.fn("enabled")
        self.old_root = graph.fn("Screen", "before")
        self.root = graph.fn("Screen")
        self.old = graph.render(self.old_root, self.old_item, 9)
        self.new = graph.render(self.root, self.item, 10)
        graph.link(self.old, "GATE_OFF", graph.fn("enabled", "before"))
        graph.link(graph.files["repo"], "CHANGED_RANGE", graph.add("Delta", lo=10, hi=11))

    def review(self):
        return self.graph.index().review()

    def test_projection_and_intervals_are_independent_of_row_order(self):
        g = self.graph
        ignored = g.link(self.new, "REF", g.add("Identifier", "ignored"))
        g.link(g.files["repo"], "CHANGED_RANGE", g.add("Delta", lo=4, hi=5))
        gap = g.link(self.root, "INVOKES", g.add("CallExpression", lo=6, hi=9))
        spans = g.link(self.root, "INVOKES", g.add("CallExpression", lo=5, hi=14))
        idx = g.index()
        self.assertNotIn(ignored, idx.data)
        self.assertFalse(idx.changed(gap))
        self.assertTrue(idx.changed(spans))
        self.assertEqual(idx.delta["repo", g.file], [(4, 5), (10, 11)])
        self.assertEqual(idx.review()["changes"], {"repo": 1})
        g.edges.reverse()
        self.assertEqual(json.dumps(idx.review()), json.dumps(self.review()))

    def test_invalid_cross_revision_and_duplicate_ownership_fail_closed(self):
        g = self.graph
        g.link(self.old_root, "MARKUP", self.new)
        with self.assertRaises(Problem):
            g.index()
        g.edges.pop()
        g.link(self.item, "MARKUP", self.new)
        with self.assertRaises(Problem):
            g.index()

    def test_isolated_shadowing_declaration_prevents_mode_pairing(self):
        self.assertEqual(len(self.review()["branches"]), 1)
        self.graph.fn("enabled")
        self.assertEqual(self.review()["branches"], [])

    def test_unique_use_can_move_between_enclosing_components(self):
        g = self.graph
        g.edges.remove((self.root, "MARKUP", self.new))
        g.link(g.fn("DifferentContainer"), "MARKUP", self.new)
        self.assertEqual(len(self.review()["branches"]), 1)

    def test_multiple_sites_do_not_cross_join_when_guard_stays_put(self):
        g = self.graph
        g.link(self.new, "GATE_OFF", self.mode)
        g.render(g.fn("Second", "before"), self.old_item, 9)
        g.render(g.fn("Second"), self.item, 10)
        self.assertEqual(self.review()["branches"], [])
        extra = g.render(self.root, self.item, 11)
        result = self.review()
        self.assertEqual(result["branches"], [])
        self.assertIn(["ambiguous_render", extra], result["cut"])

    def test_hoisting_checks_all_parent_routes_and_terminates_on_cycles(self):
        g = self.graph
        site = g.render(g.fn("Container"), self.root)
        g.link(site, "GATE_OFF", self.mode)
        g.render(self.root, self.root)
        self.assertEqual(self.review()["branches"], [])
        g.render(g.fn("Another"), self.root)
        self.assertEqual(len(self.review()["branches"]), 1)
        with patch.object(whole_paths, "_MAX_GUARD_DEPTH", 0):
            result = self.review()
            self.assertEqual(result["cut"], [["guard_depth", self.new]])
            self.assertEqual(result["branches"], [])

    def _subscription(self, writer):
        g = self.graph
        slot = g.link(writer, "WRITES", g.add("VariableDeclaration"))
        read = g.link(slot, "OBSERVED_AT", g.add("CallExpression"))
        subscriber = g.link(read, "WATCHES", g.fn("notify"))
        test = g.fn("check")
        g.link(g.call(subscriber, test), "GATE_ON", self.mode)
        return subscriber, test

    def _reject(self, kind="StringLiteral", name="'1'"):
        g = self.graph
        handler = g.handler(self.item, g.fn("select"))
        forward = g.fn("forward")
        g.call(handler, forward)  # Same destination, no producing argument.
        producer = g.fn("make")
        prop = g.link(producer, "PRODUCES", g.add("PropertyAssignment", "code"))
        g.link(prop, "FIELD_VALUE", g.add("StringLiteral", '"1"'))
        outer = g.call(handler, forward)
        g.link(outer, "ARG_CALL", g.call(handler, producer))
        _, test = self._subscription(g.call(forward))
        failure = g.link(test, "THROWS", g.add("ThrowStatement"))
        check = g.link(failure, "REJECT_TEST", g.add(kind, name))
        g.link(check, "LOOKUP_FIELD", g.add("StringLiteral", "'code'"))
        return handler, outer

    def test_converging_paths_keep_the_argument_and_its_actual_call(self):
        handler, outer = self._reject()
        idx = self.graph.index()
        result = idx.review()
        question, = result["questions"]
        self.assertEqual(question["kind"], "reject")
        self.assertEqual(question["path"][:2], [handler, outer])
        self.assertEqual(question["field"], "code")
        self.assertEqual(idx.review(), result)

    def test_numeric_and_string_tags_are_distinct(self):
        self._reject("FirstLiteralToken", "1")
        self.assertEqual(self.review()["questions"], [])

    def test_limit_records_are_stable_and_do_not_hide_partial_search(self):
        handler, _ = self._reject()
        idx = self.graph.index()
        for key, reason in (("_MAX_STATES", "effect_limit"), ("_MAX_EFFECT_PATH", "effect_depth")):
            with self.subTest(key=key), patch.object(whole_paths, key, 1):
                self.assertEqual(idx.review()["cut"], [[reason, handler]])
        with patch.object(whole_paths, "_MAX_WORK", 0):
            self.assertEqual(idx.review()["cut"], [["search_limit", self.old]])
        self.assertFalse(idx.review()["cut"])

    def test_write_and_render_limits_identify_the_interrupted_branch(self):
        g = self.graph
        nested = g.fn("Nested")
        g.render(self.item, nested)
        write = g.call(g.handler(nested, g.fn("select")))
        self._subscription(write)
        with patch.object(whole_paths, "_MAX_RENDER_DEPTH", 0):
            self.assertEqual(self.review()["cut"], [["render_depth", self.item]])
        with patch.object(whole_paths, "_MAX_WRITES", 0):
            self.assertEqual(self.review()["cut"], [["write_limit", write]])

    def test_later_read_needs_a_matching_edit_on_the_same_dispatcher(self):
        g = self.graph
        handler = g.handler(self.item, g.fn("select"))
        write = g.call(handler)
        chosen = g.link(write, "WRITES", g.add("VariableDeclaration"))
        select = g.link(write, "TRANSFORM", g.fn("selectValue"))
        g.link(select, "YIELDS_FIELD", g.add("PropertyAssignment", "quantity"))
        read = g.link(chosen, "OBSERVED_AT", g.add("CallExpression"))
        dispatcher = g.fn("dispatch")
        update = g.link(read, "DURING_UPDATE", g.call(dispatcher))
        transform = g.link(update, "TRANSFORM", g.fn("apply"))
        helper = g.fn("tag")
        g.call(transform, helper)
        prop = g.link(helper, "PRODUCES", g.add("PropertyAssignment", "type"))
        g.link(prop, "FIELD_VALUE", g.add("StringLiteral", "'set'"))
        subscriber, _ = self._subscription(update)
        processor = g.fn("process")
        g.link(g.call(subscriber, processor), "GATE_OFF", self.mode)
        case = g.link(processor, "CASE_VALUE", g.add("StringLiteral", "'set'"))
        g.link(case, "CASE_KEY", g.add("PropertyAccessExpression", "x.type"))

        editor = g.handler(g.fn("Editor"), g.fn("edit"))
        operation = g.fn("send")
        callback = g.link(g.call(editor, operation), "CALLBACK", g.fn("editValue"))
        g.link(callback, "YIELDS_FIELD", g.add("PropertyAssignment", "unrelated"))
        slot = g.link(g.call(operation), "WRITES", g.add("VariableDeclaration"))
        g.link(slot, "DISPATCH", dispatcher)
        result = self.review()
        self.assertEqual(result["questions"], [])
        self.assertEqual(result["needs_trace"][0][:2], (self.new, handler))
        g.link(callback, "YIELDS_FIELD", g.add("PropertyAssignment", "quantity"))
        question, = self.review()["questions"]
        self.assertEqual((question["kind"], question["later"]), ("skip", 1))
        self.assertIn(editor, question["edit"])
        g.edges.remove((update, "TRANSFORM", transform))
        g.link(write, "TRANSFORM", transform)
        self.assertEqual(self.review()["questions"], [])


if __name__ == "__main__":
    unittest.main()
