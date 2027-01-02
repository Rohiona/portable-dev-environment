"""Check complete graph-to-card assignment including gaps and files with no signals."""

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from prreview import extraction, graph_projection, graph_store
from prreview.core import Problem
from test_graph_projection import impact, jsx


class Extract(unittest.TestCase):
    @unittest.skipUnless((ROOT/".deps/graph-python/ladybug/__init__.py").is_file(),
                         "Install optional graph dependencies")
    def test_real_db_drilldown_and_missing_link(self):
        # Use the same isolated CLI worker as the runtime. No checkout, executable
        # fixture or project configuration is used.
        from prreview import graph
        plan = dict(files=[dict(file="example.ts",added=1,deleted=0),dict(file="removed.txt",added=0,deleted=2),
                           dict(file="new.md",added=0,deleted=0)], packets=[dict(id="P1",files=["example.ts","removed.txt"])],
                    impact=dict(impact(),jsx=jsx()), questions=[dict(title="Q",fact="change",ask="result?")])
        changes = [dict(file="example.ts", ranges=[dict(side="repo",start=2,end=2,sampleLine=2,sample="return n")]),
                   dict(file="removed.txt",ranges=[dict(side="before",start=1,end=2,sampleLine=2,sample="was")]),
                   dict(file="new.md",ranges=[])]
        with tempfile.TemporaryDirectory() as tmp:
            out = graph.build(Path(tmp),plan,{},changes)
        extraction.validate(out)
        ex=out['extraction']
        a,b,c=ex['cards']
        self.assertEqual(len(ex['cards']), 3)
        self.assertEqual(a['counts']['comparisons'],2)
        self.assertEqual(a['counts']['references'],1)
        self.assertEqual(a['counts']['groups'],3)
        self.assertEqual(a['counts']['gaps'],1)
        self.assertEqual(ex['coverage']['unassigned'],1)
        self.assertEqual(ex['commonQuestions'],[1])
        self.assertEqual(b['refs'],['before/removed.txt:2'])
        self.assertEqual(c['refs'],[])
        self.assertIn('return n',extraction.text(ex,'E1'))
        self.assertIn('was',extraction.text(ex,'E2'))
        self.assertIn('new.md',extraction.text(ex,'extract'))
        self.assertNotIn('impact',out)
        self.assertNotIn('ledger',ex)
        ex['cards'].pop()
        with self.assertRaises(Problem):
            extraction.validate(out)

    def test_broken_membership_is_rejected(self):
        from unittest.mock import patch
        plan=dict(files=[dict(file='example.ts',added=0,deleted=0)],questions=[],impact=impact())
        _,g=graph_projection.project(plan,{})
        extraction.attach(g,[dict(file='example.ts',ranges=[])])
        members=[(src,dst) for src,rel,dst in g.rels if rel=='EXTRACTS']
        with patch.object(graph_store,'execute',side_effect=[members[1:],[]]), self.assertRaises(Problem):
            extraction.collect(None,g,plan)

    def test_graph_version_controls_the_required_edges(self):
        from unittest.mock import patch
        plan = dict(files=[dict(file="a.ts", added=0, deleted=0)], questions=[], impact={})
        _, g = graph_projection.project(plan, dict(repo=dict(points=[], routes=[], contracts={})))
        extraction.attach(g, [dict(file="a.ts", ranges=[])])
        with patch.object(graph_store, "execute", return_value=[]):
            extraction.collect(None, g, plan)
            for owner in ("extract/0", "extract_scope/unassigned"):
                edge = (owner, "REQUIRES_VIEW", "review_axis/J")
                g.rels.remove(edge)
                with self.subTest(owner=owner), self.assertRaisesRegex(Problem, "必須10観点"):
                    extraction.collect(None, g, plan)
                g.rels.add(edge)
            # A graph saved before J was introduced has nine edges per owner.
            g.rels = {edge for edge in g.rels if edge[2] != "review_axis/J"}
            del g.vertices["review_axis/J"]
            with self.assertRaisesRegex(Problem, "必須10観点"):
                extraction.collect(None, g, plan)
            g.vertices["contract_scope/root"][1]["schema"] = 6
            extraction.collect(None, g, plan)

    def test_consecutive_reference_ranges_are_exact(self):
        self.assertEqual(extraction._compact(["R001","R002","R005"]), "R001〜R002、R005")


if __name__=="__main__":
    unittest.main()
