"""JSX index invariants on synthetic source. No repository or model is needed."""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import core, jsx_groups


def route(q, c, channel="change", rank=1, score=1, thin=None):
    return dict(q=q, c=c, channel=channel, rank=rank, tieStart=rank, tieEnd=rank, primary=True, score=score,
                thin=thin, functions=[], props=["onClick"], callbacks=True, owner=True, html=False)


class Index(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="groups-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("before", "repo"):
            (self.root / folder).mkdir()
        self.scan = dict(nodes={}, sites={}, locations={}, rows=[], totals={})

    def site(self, key, node):
        self.scan["locations"][key] = jsx_groups._address(node)
        self.scan["sites"][key] = {k: node[k] for k in ("path", "side", "line", "column", "tag")}
        if key.startswith("q"):
            self.scan["totals"][key] = dict(change=0, shape=0, link=0)

    def component(self, key, filename):
        side = "repo" if key.startswith("q") else "before"
        source = "function run() {}\r\n/*📎*/ <Box save={run}><Item onClick={run}/></Box>"
        (self.root / side / filename).write_bytes(source.encode())

        def offset(term):
            return len(source[:source.index(term)].encode("utf-16-le")) // 2

        def at(term):
            return dict(side=side, path=filename, line=2, column=1 + offset(term) - offset("/*"))

        def make(tag, end, prop, parent=None):
            handler = dict(prop=prop, site=at(prop), fn="run", start=0, endLine=1,
                           declaration=dict(side=side, path=filename, line=1, column=1))
            node = dict(**at("<" + tag), tag=tag, owner=tag, start=offset("<" + tag), end=end,
                        single=bool(parent), parent=parent, handlers=[handler], related=[])
            self.scan["nodes"][jsx_groups._address(node)] = node
            return node

        parent = make("Box", offset("</Box>") + 6, "save")
        child = make("Item", offset("</Box>"), "onClick", jsx_groups._address(parent))
        child["related"].append(dict(parent=dict(parent["handlers"][0], supply="save={run}"),
                                     child=dict(child["handlers"][0], supply="onClick={run}"), use=[]))
        self.site(key, child)
        return parent, child

    def pair(self):
        a = self.component("q0", "a.tsx")
        b = self.component("q1", "b.tsx")
        self.scan["rows"] = [route("q1", "q0"), route("q0", "q1"), route("q0", "q1", "link")]
        self.scan["totals"]["q0"].update(change=1, link=1)
        self.scan["totals"]["q1"].update(change=1)
        return a, b

    def build(self):
        return jsx_groups.build(self.root, self.scan)

    def test_two_entry_points_one_detail_and_an_inserted_parent(self):
        self.pair()
        index = self.build()
        self.scan["rows"].reverse()
        self.assertEqual(index, self.build())
        self.assertEqual([e["groups"] for e in index["entries"]], [["J001"], ["J001"]])
        group, = index["groups"]
        self.assertEqual(group["entry"], "I01")
        self.assertEqual(group["comparisons"], ["R001", "R002"])
        direct, extra = index["comparisons"]
        self.assertEqual(len(direct["routes"]), 3)
        self.assertEqual(extra["routes"], [])
        self.assertEqual(extra["proof"][0]["source"], "R001")
        self.assertEqual(extra["proof"][0]["left"]["child"]["prop"], "onClick")

    def test_never_duplicate_or_promote_a_parent(self):
        (x, _), (y, _) = self.pair()
        self.site("q2", x)
        self.site("q3", y)
        self.scan["rows"].append(route("q2", "q3"))
        self.scan["totals"]["q2"]["change"] = 1
        self.assertEqual(self.build()["counts"]["parents"], 0)
        self.assertEqual(self.build()["groups"][0]["comparisons"], ["R001", "R002"])
        self.scan["rows"][-1]["thin"] = "static"
        index = self.build()
        self.assertEqual(index["groups"][0]["comparisons"], ["R001"])
        self.assertEqual(index["references"][0]["id"], "V001")

    def test_both_owner_matches_and_prop_roles_are_needed(self):
        (x, child), _ = self.pair()
        for node in (x, child):
            value = node["owner"]
            node["owner"] = "other"
            self.assertEqual(self.build()["counts"]["parents"], 0)
            node["owner"] = value
        child["handlers"][0]["prop"] = child["related"][0]["child"]["prop"] = "other"
        self.assertEqual(self.build()["counts"]["parents"], 0)

    def test_tie_across_cutoff_unless_another_route_resolves_it(self):
        self.component("q0", "a.tsx")
        self.scan["totals"]["q0"].update(shape=6, link=1)
        for i in range(5):
            self.component(f"v{i}", f"old{i}.tsx")
            self.scan["rows"].append(dict(route("q0", f"v{i}", "shape", i + 1), tieStart=1, tieEnd=6))
        self.scan["rows"].append(route("q0", "v0", "link"))
        index = self.build()
        self.assertEqual([r["tie"] for r in index["references"]], [True] * 4)
        self.assertEqual(len(index["comparisons"][0]["routes"]), 2)
        self.assertTrue(all(r["a"].startswith("repo/") for r in index["comparisons"]))
        self.assertEqual(index["counts"]["pairs"], 5)

    def test_a_boundary_on_either_side_stops_grouping(self):
        (a, _), (b, child) = self.pair()
        child.update(single=False, related=[])
        self.site("q2", a)
        self.site("q3", b)
        self.scan["rows"].append(route("q2", "q3"))
        self.scan["totals"]["q2"]["change"] = 1
        index = self.build()
        self.assertEqual(index["counts"]["groups"], 2)
        self.assertEqual(index["counts"]["parents"], 0)
        self.assertEqual([len(e["groups"]) for e in index["entries"]], [2, 1, 1])

    def test_expected_channel_counts_include_missing_queries(self):
        self.pair()
        self.scan["coverage"] = dict(querySites=2, candidateSites=0)
        self.assertEqual(self.build()["counts"]["queries"], 2)
        self.scan["coverage"]["candidateSites"] = 1
        with self.assertRaises(core.Problem):
            self.build()

    def test_no_match_is_preserved(self):
        self.component("q0", "a.tsx")
        self.assertEqual(self.build()["unpaired"], ["q0"])
        self.assertEqual(self.build()["groups"], [])

    def test_corrupt_rank_location_or_tree_rejected(self):
        (parent, child), _ = self.pair()
        bad = [lambda d: d["totals"]["q0"].pop("shape"),
               lambda d: d["rows"].pop(),
               lambda d: d["rows"][1].update(rank=2),
               lambda d: d["locations"].pop("q0"),
               lambda d: d["sites"]["q0"].update(column=0),
               lambda d: d["nodes"][jsx_groups._address(child)].update(parent=None),
               lambda d: d["nodes"][jsx_groups._address(parent)].update(parent=jsx_groups._address(child)),
               lambda d: d["nodes"][jsx_groups._address(child)]["related"][0]["parent"].update(start=3)]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(core.Problem):
                data = deepcopy(self.scan)
                change(data)
                jsx_groups.build(self.root, data)
        (self.root / "repo/a.tsx").write_text("unrelated\n")
        with self.assertRaises(core.Problem):
            self.build()


if __name__ == "__main__":
    unittest.main()
