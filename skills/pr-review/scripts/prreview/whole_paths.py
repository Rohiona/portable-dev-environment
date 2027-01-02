"""Correlate a change in render conditions with event, state and branch evidence.

Only persisted semantic arcs are traversed. A question needs both a path and
a matching field/value pair. The original syntax tree remains in the database.
"""

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from itertools import chain
from operator import itemgetter

from .core import require
from .graph_store import SIDES, execute


_RELATIONS = """
    CHANGED_RANGE MARKUP INVOKES HANDLER THROWS PRODUCES IF_TRUE IF_FALSE
    GATE_ON GATE_OFF RENDERS HANDLES CALLBACK CALLS ARG_CALL
    WRITES DISPATCH OBSERVED_AT WATCHES DURING_UPDATE TRANSFORM READ_IN DERIVED_BY
    YIELDS_FIELD FIELD_VALUE CASE_VALUE CASE_KEY REJECT_TEST CHECKS_FIELD LOOKUP_FIELD
""".split()
_OWNER = {"MARKUP", "INVOKES", "HANDLER", "THROWS", "PRODUCES"}
_GATES = ("GATE_ON", "GATE_OFF")
_MAX_RENDER_DEPTH = 10
_MAX_GUARD_DEPTH = 20
_MAX_EFFECT_PATH = 42
_MAX_WRITES = 4
_MAX_STATES = 6000
_MAX_WORK = 2_000_000


@dataclass(frozen=True, slots=True)
class Node:
    id: int
    rev: str
    file: str
    kind: str
    name: str
    lo: int
    hi: int
    changed: bool

    @property
    def ref(self):
        return f"{self.rev}/{self.file}:{self.lo}"

    @property
    def short(self):
        return f"{self.file.rsplit('/', 1)[-1]}:{self.lo} {self.name}"

    @property
    def key(self):
        return self.file, self.name

    @property
    def lit(self):
        # Remove exactly one pair of delimiters. Quotes inside the value matter.
        if len(self.name) >= 2 and self.name[0] in "'`\"" and self.name[-1] == self.name[0]:
            return self.name[1:-1]
        return self.name


def _unique_definitions(conn):
    """Count even isolated and shadowing declarations outside the projection."""
    declarations = defaultdict(list)
    for rev, file, name, node in execute(conn, """
        MATCH (:Ast)-[e:Arc]->(v:Ast) WHERE e.rel = 'DEFINES'
        RETURN v.rev, v.file, v.name, v.id
    """):
        if name and rev in SIDES:
            declarations[file, name].append((rev, node))
    return {node for pairs in declarations.values()
            if len(pairs) == 2 and pairs[0][0] != pairs[1][0]
            for _, node in pairs}


def _endpoints(conn, ids):
    # UNWIND + primary-key lookup keeps unreferenced identifiers out of Python.
    ids = sorted(ids)
    for start in range(0, len(ids), 8192):
        rows = execute(conn, """
            UNWIND $ids AS wanted MATCH (v:Ast {id: wanted})
            RETURN v.id, v.rev, v.file, v.kind, v.name, v.lo, v.hi, v.changed
        """, ids=ids[start:start + 8192])
        for row in sorted(rows):
            yield row[0], Node(*row)


class Index:
    """Read one before/repo pair. A review does not need a live connection."""

    def __init__(self, conn):
        links = execute(conn, """
            MATCH (a:Ast)-[e:Arc]->(b:Ast) WHERE e.rel IN $relations
            RETURN a.id, e.rel, b.id
        """, relations=_RELATIONS)
        links.sort()
        ids = {i for a, _, b in links for i in (a, b)}
        self.data = dict(_endpoints(conn, ids))
        require(self.data.keys() == ids, "経路上の構文ノードが不足しています。")
        self.edges = len(links)
        self.exact = _unique_definitions(conn)
        self.owners = {}
        self.markup = []
        self.delta = defaultdict(list)
        self._out = defaultdict(list)
        self._in = defaultdict(list)
        for a, rel, b in links:
            src, dst = self.data[a], self.data[b]
            require(src.rev == dst.rev and src.rev in SIDES, "版をまたぐ構文上の経路です。")
            self._out[a, rel].append(b)
            self._in[b, rel].append(a)
            if rel in _OWNER:
                require(self.owners.setdefault(b, a) == a, "構文ノードの所属が重複しています。")
            if rel == "MARKUP":
                self.markup.append(b)
            if rel == "CHANGED_RANGE":
                require(src.kind == "File" and dst.kind == "Delta" and src.file == dst.file
                        and 1 <= dst.lo <= dst.hi, "変更行とファイルが一致しません。")
                self.delta[dst.rev, dst.file].append((dst.lo, dst.hi))
        for ranges in self.delta.values():
            ranges.sort()
            require(all(prev[1] < curr[0] for prev, curr in zip(ranges, ranges[1:])),
                    "変更行の範囲が重複しています。")

    def to(self, node, rel):
        return self._out.get((node, rel), ())

    def incoming(self, node, rel):
        return self._in.get((node, rel), ())

    def changed(self, node):
        v = self.data[node]
        ranges = self.delta.get((v.rev, v.file), ())
        pos = bisect_right(ranges, v.hi, key=itemgetter(0))
        return pos > 0 and ranges[pos - 1][1] >= v.lo

    def review(self):
        return _Search(self).review()


class _Limit(Exception):
    """Stop extending paths while retaining completed evidence."""


class _Search:
    def __init__(self, index):
        self.index = index
        self.data = index.data
        self.cuts = set()
        self.work = _MAX_WORK
        self.changes = Counter()
        self.coverage = Counter()
        self.paths = set()
        self.before_join = set()
        self.needs_trace = set()
        self.questions = {}

    def _charge(self, node, count=1):
        # A depth limit alone does not bound fan-out or products of joins.
        self.work -= count
        if self.work < 0:
            self.cuts.add(("search_limit", node))
            raise _Limit

    def to(self, node, rel):
        result = self.index.to(node, rel)
        self._charge(node, 1 + len(result))
        return result

    def incoming(self, node, rel):
        result = self.index.incoming(node, rel)
        self._charge(node, 1 + len(result))
        return result

    def gates(self, site):
        return {(polarity, self.data[fn].key) for polarity in _GATES
                for fn in self.to(site, polarity) if fn in self.index.exact}

    def _exposed(self, site, gate):
        """Require a path to a root without this gate, even if it moved up."""
        todo = deque([(site, 0)])
        seen = {site}
        while todo:
            current, depth = todo.popleft()
            if gate in self.gates(current):
                continue
            owner = self.index.owners.get(current)
            if owner is None:
                self.cuts.add(("missing_owner", current))
                continue
            parents = [*self.incoming(owner, "RENDERS"), *self.incoming(owner, "CALLBACK")]
            if not parents:
                return True
            if depth >= _MAX_GUARD_DEPTH:
                self.cuts.add(("guard_depth", current))
                continue
            for parent in parents:
                if parent not in seen:
                    seen.add(parent)
                    todo.append((parent, depth + 1))
        return False

    def _pairs(self, old, new):
        # A sole use may move between parents. With several uses, only pair
        # sites in the same uniquely identified parent, once per side.
        if len(old) == len(new) == 1:
            yield old[0][0], *new[0]
            return
        groups = defaultdict(list)
        for site, fn in chain(old, new):
            parent = self.index.owners[site]
            if parent in self.index.exact:
                groups[self.data[parent].key].append((site, fn))
            elif self.index.changed(site):
                self.cuts.add(("ambiguous_render", site))
        unmatched = []
        for group in groups.values():
            if len(group) == 2 and self.data[group[0][0]].rev != self.data[group[1][0]].rev:
                yield group[0][0], *group[1]
            else:
                unmatched.extend(site for site, _ in group)
        # A use added or deleted on only one side has no counterpart to join.
        if len({self.data[site].rev for site in unmatched}) > 1:
            for site in unmatched:
                if self.index.changed(site):
                    self.cuts.add(("ambiguous_render", site))

    def frontier(self):
        sites = defaultdict(list)
        changed = set()
        for site in self.index.markup:
            rev = self.data[site].rev
            if self.index.changed(site):
                self.changes[rev] += 1
                changed.add(site)
            for fn in self.to(site, "RENDERS"):
                if fn in self.index.exact:
                    sites[rev, self.data[fn].key].append((site, fn))
        for (rev, key), new in sorted(sites.items()):
            if rev != "repo" or not (old := sites.get(("before", key))):
                continue
            if not any(site in changed for site, _ in chain(old, new)):
                continue
            self.coverage["changed_render_targets"] += 1
            for prev, site, fn in self._pairs(old, new):
                if site not in changed and prev not in changed:
                    continue
                for gate in sorted(self.gates(prev)):
                    if self._exposed(site, gate):
                        self.coverage["removed_guard_pairs"] += 1
                        yield prev, site, fn, *gate

    def _children(self, fn):
        for site in self.to(fn, "MARKUP"):
            for target in self.to(site, "RENDERS"):
                yield site, target
        for call in self.to(fn, "INVOKES"):
            if self.data[call].name.rsplit(".", 1)[-1] in ("map", "flatMap", "useMemo"):
                for target in self.to(call, "CALLBACK"):
                    yield call, target

    def handlers(self, root):
        todo = deque([[root]])
        seen = {root}
        while todo:
            path = todo.popleft()
            fn = path[-1]
            for event in self.to(fn, "HANDLER"):
                for handler in self.to(event, "HANDLES"):
                    yield path + [event, handler]
            for site, target in self._children(fn):
                if target in seen:
                    continue
                if len(path) // 2 >= _MAX_RENDER_DEPTH:
                    self.cuts.add(("render_depth", fn))
                    break
                if len(seen) >= _MAX_STATES:
                    self.cuts.add(("render_limit", root))
                    return
                seen.add(target)
                todo.append(path + [site, target])

    def _writes(self, call, path):
        """Only dispatch or explicit subscriptions continue a state change.

        A read during another write needs a separate event. Keep the boundary
        so the join can demand independent evidence of that later transaction.
        """
        for slot in self.to(call, "WRITES"):
            if slot in path:
                continue
            for fn in self.to(slot, "DISPATCH"):
                yield [call, slot, fn], 0, False
            for read in self.to(slot, "OBSERVED_AT"):
                for fn in self.to(read, "WATCHES"):
                    yield [call, slot, read, fn], 0, True
                for update in self.to(read, "DURING_UPDATE"):
                    for other in self.to(update, "WRITES"):
                        if other == slot or other in path:
                            continue
                        for check in self.to(other, "OBSERVED_AT"):
                            for fn in self.to(check, "WATCHES"):
                                yield [call, slot, read, update, other, check, fn], 1, True

    def _next(self, path, writes, later, watched):
        for call in self.to(path[-1], "INVOKES"):
            for target in chain(self.to(call, "CALLS"), self.to(call, "CALLBACK")):
                if target not in path:
                    yield [call, target], writes, later, watched
            if watched:
                continue
            if writes >= _MAX_WRITES:
                if self.to(call, "WRITES"):
                    self.cuts.add(("write_limit", call))
                continue
            for route, next_event, subscribed in self._writes(call, path):
                yield route, writes + 1, next_event, subscribed

    def flow(self, handler):
        todo = deque([([handler], 0, 0, False, ())])
        seen = set()
        while todo:
            path, writes, later, watched, origins = todo.popleft()
            fn = path[-1]
            if watched and any(self.gates(c) for c in self.to(fn, "INVOKES")):
                yield fn, path, later
            for route, count, event, subscribed in self._next(path, writes, later, watched):
                if len(path) + len(route) > _MAX_EFFECT_PATH:
                    self.cuts.add(("effect_depth", handler))
                    continue
                # Keep paths with different arguments or writes, even when they
                # converge on the same subscription. Plain call diamonds merge.
                call = route[0]
                evidence = origins
                if not watched and (count != writes or self.to(call, "ARG_CALL")):
                    evidence += tuple(route)
                state = (route[-1], count, event, subscribed, evidence)
                if state in seen:
                    continue
                if len(seen) >= _MAX_STATES:
                    self.cuts.add(("effect_limit", handler))
                    return
                seen.add(state)
                todo.append((path + route, count, event, subscribed, evidence))

    def _produced(self, fn):
        for field in self.to(fn, "PRODUCES"):
            for value in self.to(field, "FIELD_VALUE"):
                yield self.data[field].lit, self.data[value], field

    def tags(self, path):
        for current, target in zip(path, path[1:]):
            # The subscribed callback consumes the value. Calls inside it
            # cannot introduce an argument to the original write.
            if target in self.to(current, "WATCHES"):
                break
            if target in self.to(current, "WRITES"):
                for transform in self.to(current, "TRANSFORM"):
                    for call in self.to(transform, "INVOKES"):
                        for helper in self.to(call, "CALLS"):
                            for key, value, prop in self._produced(helper):
                                yield "transform", key, value, [transform, call, helper, prop]
            if target in self.to(current, "CALLS"):
                for inner in self.to(current, "ARG_CALL"):
                    for fn in self.to(inner, "CALLS"):
                        for key, value, prop in self._produced(fn):
                            yield "argument", key, value, [inner, fn, prop]

    def _edits(self, dispatcher):
        for slot in self.incoming(dispatcher, "DISPATCH"):
            for write in self.incoming(slot, "WRITES"):
                update = self.index.owners.get(write)
                if update is None:
                    continue
                for call in self.incoming(update, "CALLS"):
                    handler = self.index.owners.get(call)
                    if handler is None or not self.incoming(handler, "HANDLES"):
                        continue
                    for callback in self.to(call, "CALLBACK"):
                        for field in self.to(callback, "YIELDS_FIELD"):
                            yield field, [handler, call, field, update, write, slot, dispatcher]

    def updater(self, path):
        # Corroborate the second transaction with an event that updates a
        # field from the first write and reaches the same dispatch function.
        for pos in range(2, len(path) - 1):
            read, update = path[pos:pos + 2]
            if update not in self.to(read, "DURING_UPDATE"):
                continue
            dispatcher = self.index.owners.get(update)
            if dispatcher is None:
                continue
            write = path[pos - 2]
            fields = {}
            for fn in chain(self.to(write, "TRANSFORM"), self.to(write, "CALLBACK")):
                for field in self.to(fn, "YIELDS_FIELD"):
                    fields.setdefault(self.data[field].lit, field)
            for field, trace in self._edits(dispatcher):
                name = self.data[field].lit
                if name and name in fields:
                    return [fields[name], *trace, update]
        return []

    def consequences(self, fn, polarity, mode):
        opposite = "GATE_OFF" if polarity == "GATE_ON" else "GATE_ON"
        allowed, other = [], []
        for call in self.to(fn, "INVOKES"):
            gates = self.gates(call)
            if (opposite, mode) in gates:
                allowed.append(call)
            if (polarity, mode) in gates:
                other.append(call)
        if not allowed:
            return
        handled = set()
        for call in allowed:
            for dest in self.to(call, "CALLS"):
                handled.add(dest)
                for failure in self.to(dest, "THROWS"):
                    for test in self.to(failure, "REJECT_TEST"):
                        yield "reject", allowed, other, [call, dest, failure, test]
        for call in other:
            for dest in self.to(call, "CALLS"):
                if dest in handled:
                    continue
                for value in self.to(dest, "CASE_VALUE"):
                    for field in self.to(value, "CASE_KEY"):
                        yield "skip", allowed, other, [call, dest, field, value]

    def _matches(self, kind, tail, later, origin, field, value):
        test = self.data[tail[-1]]
        # TypeScript also emits no-substitution templates as string literals.
        # The kind still distinguishes the number 1 from the string "1".
        numeric = ("NumericLiteral", "FirstLiteralToken")
        if not field or (test.kind in numeric) != (value.kind in numeric) or test.lit != value.lit:
            return False
        if kind == "skip":
            key = self.data[tail[-2]].name.rsplit(".", 1)[-1]
            return later and origin == "transform" and key == field
        fields = chain(self.to(test.id, "CHECKS_FIELD"), self.to(test.id, "LOOKUP_FIELD"))
        return not later and origin == "argument" and any(self.data[f].lit == field for f in fields)

    def _join(self, prev, site, trace, polarity, mode, fn, path, later):
        handler = trace[-1]
        tags = None
        edit = None
        for kind, allowed, other, tail in self.consequences(fn, polarity, mode):
            self.paths.add((handler, fn, mode))
            if tags is None:
                tags = list(self.tags(path))
            for origin, field, value, source in tags:
                self._charge(handler)
                self.before_join.add((handler, fn, mode, kind, field, value.lit, self.data[tail[-1]].lit))
                if not self._matches(kind, tail, later, origin, field, value):
                    continue
                if edit is None:
                    edit = self.updater(path) if later else []
                if later and not edit:
                    self.needs_trace.add((site, handler, mode, "missing later event"))
                    continue
                # A tag produced only by the initial selection says nothing
                # about which command the corroborated edit will dispatch.
                if later and source[0] not in self.to(edit[-1], "TRANSFORM"):
                    continue
                key = (site, handler, mode, kind, tail[-1])
                if key not in self.questions or len(path) < len(self.questions[key]["path"]):
                    self.questions[key] = dict(
                        kind=kind, gate=mode, polarity=polarity, old=prev, new=site,
                        ui=trace, path=path, later=later, field=field, value=value.lit,
                        source=source, allowed=allowed, other=other, consequence=tail, edit=edit,
                    )

    def review(self):
        branches = []
        try:
            for prev, site, fn, polarity, mode in self.frontier():
                branch = dict(old=self.data[prev].ref, now=self.data[site].ref, mode=mode, handlers=0)
                branches.append(branch)
                for trace in self.handlers(fn):
                    branch["handlers"] += 1
                    for flow in self.flow(trace[-1]):
                        self._join(prev, site, trace, polarity, mode, *flow)
        except _Limit:
            pass
        return dict(changes=dict(self.changes), coverage=dict(self.coverage), branches=branches,
                    paths=len(self.paths), beforeJoin=len(self.before_join),
                    questions=list(self.questions.values()), needs_trace=sorted(self.needs_trace),
                    cut=[list(item) for item in sorted(self.cuts)])
