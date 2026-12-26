"""Compare direct local Terraform inputs. Produce evidence, never deployment verdicts."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import posixpath
from .tf_hcl import read_blocks


@dataclass(frozen=True, order=True)
class Source:
    # Directory and scope distinguish variables with the same spelling.
    key: tuple[str, str, str]
    value: str
    refs: tuple[str, ...]


def literal(field):
    if not field:
        return "未指定"
    t = field.tokens
    if len(t) == 1 and t[0] in ('""', "null", "true", "false"):
        return t[0]
    if len(t) == 1 and t[0].startswith('"') and "$" not in t[0]:
        return "空でない文字列"
    return "式（値は未確認）"


class Model:
    def __init__(self, blocks):
        self.resources = {}
        self.expressions = {}
        self.defaults = {}
        self.locals = {}
        self.calls = defaultdict(list)
        for b in blocks:
            # Multiple locals blocks share the same namespace. Index each
            # attribute separately, so one block cannot shadow its neighbours.
            if b.kind in ("resource", "output", "module", "locals"):
                for field in b.fields.values():
                    self.expressions[b.key, field.name] = b, field
            if b.kind == "module":
                src = b.fields.get("source")
                if src and len(src.tokens) == 1:
                    path = src.tokens[0].strip('"')
                    if path.startswith(("./", "../")) and "$" not in path:
                        target = posixpath.normpath(posixpath.join(b.directory, path))
                        self.calls[target].append(b)
            elif b.kind == "variable":
                self.defaults[b.directory, b.labels[0]] = b
            elif b.kind == "locals":
                for name, field in b.fields.items():
                    self.locals[b.directory, name] = b, field
            elif b.kind == "resource":
                self.resources[b.key] = b
        self.sources = lru_cache(maxsize=8192)(self._sources)

    def _sources(self, directory, kind, name, depth=0):
        if depth > 12:
            raise ValueError("循環参照または深いモジュール参照")
        key = directory, kind, name
        if kind == "local":
            if (directory, name) not in self.locals:
                return ()
            b, field = self.locals[directory, name]
            return self._follow(b, field, key, depth)
        declaration = self.defaults.get((directory, name))
        default = declaration.fields.get("default") if declaration else None
        refs = (
            (f"repo/{declaration.file}:{default.line}",)
            if default
            else ((declaration.ref,) if declaration else ())
        )
        if directory not in self.calls:
            return (Source(key, literal(default), refs),)
        found = set()
        for call in self.calls[directory]:
            arg = call.fields.get(name)
            own = call.directory, f"module.{call.labels[0]}", name
            if arg:
                found.update(self._follow(call, arg, own, depth))
            else:
                found.add(Source(own, literal(default), (call.ref, *refs)))
            if len(found) > 256:
                raise ValueError("モジュールへの入力経路が多すぎます")
        return tuple(sorted(found))

    def _follow(self, block, field, own, depth):
        t = field.tokens
        ref = f"repo/{block.file}:{field.line}"
        if len(t) == 3 and t[0] in ("var", "local") and t[1] == ".":
            return tuple(
                Source(s.key, s.value, (ref, *s.refs))
                for s in self.sources(block.directory, t[0], t[2], depth + 1)
            )
        return (Source(own, literal(field), (ref,)),)


@dataclass(frozen=True)
class Test:
    token: int
    kind: str
    variable: str
    op: str
    value: str
    end: int


def operand(tok):
    # Never emit a deployment string or a numeric value from the PR.
    if tok in ('""', "null"):
        return tok
    if tok.startswith('"') and "$" not in tok:
        return "空でない文字列"
    if tok in ("true", "false"):
        return "真偽値"
    if tok.isdigit():
        return "数値"
    return None


def tests(field):
    """One comparison per occurrence, even on a shared line."""
    t = field.tokens
    for i, kind, name in field.refs():
        if kind not in ("var", "local"):
            continue
        left, right = t[max(0, i - 2) : i], t[i + 3 : i + 5]
        if len(right) == 2 and right[0] in ("==", "!=") and (value := operand(right[1])):
            yield Test(i, kind, name, right[0], value, i + 5)
        elif len(left) == 2 and left[1] in ("==", "!=") and (value := operand(left[0])):
            yield Test(i, kind, name, left[1], value, i + 3)
        elif (
            left == ("length", "(")
            and len(t) > i + 5
            and t[i + 3] == ")"
            and t[i + 4] in (">", "<", "!=", "==", "<=", ">=")
            and t[i + 5].isdigit()
        ):
            yield Test(i, kind, name, t[i + 4], "長さ", i + 6)
        elif right and right[0] == "?" and (i == 0 or t[i - 1] in ("(", "!", "&&", "||")):
            yield Test(i, kind, name, "", "真偽値", i + 3)


def bounds(tokens, test):
    """A direct equality has five tokens in either operand order."""
    start, end = test.end - 5, test.end
    while start > 0 and end < len(tokens) and tokens[start - 1] == "(" and tokens[end] == ")":
        if start >= 2 and (tokens[start - 2] == "!" or tokens[start - 2].isidentifier()):
            break
        start -= 1
        end += 1
    return start, end


def effective_tests(field):
    # A paired guard only covers its own operand and expression, never a sibling.
    found = list(tests(field))
    for j, test in enumerate(found):
        for other in found[max(j - 1, 0) : j + 2]:
            if (other.kind, other.variable, other.op) != (test.kind, test.variable, test.op):
                continue
            if {test.value, other.value} != {'""', "null"}:
                continue
            first, second = sorted((test, other), key=lambda g: g.token)
            join = "&&" if test.op == "!=" else "||"
            _, end = bounds(field.tokens, first)
            start, _ = bounds(field.tokens, second)
            if field.tokens[end:start] == (join,):
                break
        else:
            yield test


def count_exclusions(block, test):
    """Recognize only simple, complete count guards on the same operand."""
    c = block.fields.get("count")
    if block.kind != "resource" or not c:
        return set()
    op = {("?", "1", ":", "0"): "!=", ("?", "0", ":", "1"): "=="}.get(c.tokens[-4:])
    checks = list(tests(c))
    if (
        not op
        or not 1 <= len(checks) <= 2
        or any(
            (t.kind, t.variable, t.op) != (test.kind, test.variable, op)
            or t.value not in ('""', "null")
            for t in checks
        )
    ):
        return set()
    start, end = bounds(c.tokens, checks[0])
    if len(checks) == 2:
        next_start, last = bounds(c.tokens, checks[1])
        if c.tokens[end:next_start] != (("&&",) if op == "!=" else ("||",)):
            return set()
        end = last
    if c.tokens[:start] != ("(",) * start or c.tokens[end:-4] != (")",) * start:
        return set()
    return {t.value for t in checks}


def route_changed(before, after, block, field):
    prior = before.expressions.get((block.key, field.name))
    if not prior or prior[1].tokens != field.tokens:
        return True
    if block.kind == "resource" and prior[0].shape.get("count") != block.shape.get("count"):
        return True
    for _, k, n in field.refs():
        if k not in ("var", "local"):
            continue

        def for_model(model):
            return {(s.key, s.value) for s in model.sources(block.directory, k, n)}

        if for_model(before) != for_model(after):
            return True
    return False


def compare_tests(before, after):
    peers = defaultdict(lambda: defaultdict(list))
    candidates = []
    ref_types = {}
    for b, field in after.expressions.values():
        checks = list(effective_tests(field))
        if not checks:
            continue
        changed = route_changed(before, after, b, field)
        for test in checks:
            sources = after.sources(b.directory, test.kind, test.variable)
            ref = f"repo/{b.file}:{field.lines[test.token]}"
            if changed:
                candidates.append((b, field, test, sources, ref))
            else:
                for s in sources:
                    peers[s.key][test.value].append((b.key, ref))
                    ref_types[ref] = b.kind

    groups = defaultdict(list)
    comparable = 0
    for b, field, test, sources, ref in candidates:
        # Compare roots independently: a match in one environment must not
        # veto a discrepancy in another environment.
        baseline = defaultdict(set)
        matched = set()
        for s in sources:
            prior = {
                value: {r for owner, r in items if owner != b.key}
                for value, items in peers.get(s.key, {}).items()
            }
            prior = {value: refs for value, refs in prior.items() if refs}
            if len(prior) == 1 and test.value not in prior:
                value, refs = next(iter(prior.items()))
                baseline[value].update(refs)
            matched.update(prior.get(test.value, ()))
        if not baseline and not matched:
            continue
        comparable += 1
        excluded = count_exclusions(b, test)
        if baseline:
            for value in excluded:
                baseline.pop(value, None)
            if not baseline:
                continue
            reason = "既存の判定と比較方法が異なる"
        elif (
            test.value == '""'
            and test.op == "!="
            and field.name != "count"
            and "null" not in excluded
            and any(s.value == "null" for s in sources)
        ):
            # Don't validate an empty-string-only fix when a caller explicitly supplies null.
            reason = "別の呼び出し元に null がある"
            baseline[test.value] = matched
        else:
            continue
        compared = "・".join(sorted(baseline))
        refs = sorted(set().union(*baseline.values()))
        groups[b.key, test.kind, test.variable, test.value, reason, compared].append(
            (field, test, ref, sources, {r: ref_types[r] for r in refs})
        )
    return groups, comparable, len(candidates)


def as_question(key, records):
    (_, block_kind, labels), kind, variable, value, reason, compared = key
    owner = ".".join(labels) if block_kind == "resource" else ".".join((block_kind, *labels))
    sources, ref_types = records[0][-2:]
    peers = sorted(ref_types)
    buckets = defaultdict(list)
    for r in peers:
        buckets[ref_types[r]].append(r)
    sites = [
        dict(
            ref=ref,
            attribute=f.name,
            comparison=t.op + " " + t.value,
            id=f"{ref}#{owner}.{f.name}@{t.token}",
        )
        for f, t, ref, _, _ in records
    ]
    paths = []
    for s in sources:
        folder, namespace, name = s.key
        note = "既定値 " if namespace == "var" else ""
        paths.append(
            dict(source=f"{folder}/{namespace}.{name}", value=note + s.value, refs=list(s.refs))
        )
    where = "、".join(f"{x['attribute']} {x['comparison'].strip()}（{x['ref']}）" for x in sites)
    via = "、".join(
        x["source"] + " " + x["value"] + "（" + " → ".join(x["refs"]) + "）" for x in paths
    )
    proof = "、".join(
        f"{label} {len(items)}か所（例 {items[0]}）" for label, items in sorted(buckets.items())
    )
    return dict(
        title=f"Terraform　{owner} の {kind}.{variable}　{reason}",
        fact=f"今回 {where}。既存の {proof} は {compared} で判定。入力経路　{via}",
        ask=("空文字と null を含め、" if value in ('""', "null") else "")
        + "経路ごとに何が作られ、値がどこに渡るか。各箇所を個別に確認し、実害と未確認の条件を区別する。",
        category="terraform-condition",
        sites=sites,
        sources=paths,
        peers=peers,
        peer_types=dict(buckets),
    )


# Common environment labels alone do not indicate inputs with the same use.
METADATA = {
    "tags",
    "default_tags",
    "project_name",
    "name_prefix",
    "region",
    "aws_region",
    "environment",
}


def origins(model, b):
    result = set()
    for field in b.fields.values():
        if field.name in ("count", "for_each", "tags", "name", "region", "environment"):
            continue
        for _, kind, name in field.refs():
            if kind in ("var", "local"):
                result.update(
                    (field.name, s.key)
                    for s in model.sources(b.directory, kind, name)
                    if s.key[-1] not in METADATA
                )
    return result


def companions(model):
    # Index consumers of a resource in its own module. Comments and example
    # strings cannot create edges. Retain the location of each actual use.
    links = defaultdict(dict)
    for b in model.resources.values():
        for field in b.fields.values():
            for i, kind, name in field.refs():
                target = b.directory, "resource", (kind, name)
                if target in model.resources and target != b.key:
                    links[target][b.labels[0]] = f"repo/{b.file}:{field.lines[i]}"
    return links


def common(values):
    first, *rest = values
    return set(first).intersection(*rest)


def guard_mode(block, key):
    field = block.fields.get(key)
    if field is None:
        return None
    return tuple((t.op, t.value) for t in tests(field)) or ("有",)


def checks_source(model, block, attr, source):
    return any(
        s.key == source
        for t in tests(block.fields[attr])
        for s in model.sources(block.directory, t.kind, t.variable)
    )


def structural(before, after):
    unchanged = defaultdict(list)
    fresh = []
    for b in after.resources.values():
        prev = before.resources.get(b.key)
        if prev and prev.signature == b.signature and prev.shape == b.shape:
            unchanged[b.labels[0]].append(b)
        else:
            fresh.append(b)
    uses = companions(after)
    baseline = companions(before)
    by_source = defaultdict(list)
    for kind, peers in unchanged.items():
        for p in peers:
            for link in origins(after, p) & origins(before, before.resources[p.key]):
                by_source[kind, link].append(p)
    diff = []
    absent = []
    origin_targets = set()
    companion_targets = 0
    for b in fresh:
        prev = before.resources.get(b.key)
        kind, name = b.labels
        label = f"{kind}.{name}（{b.ref}）"
        # Compare only attributes missing or changed here. A new optional attribute
        # on its own isn't evidence of an omitted step. No voting across scopes.
        clues = {}
        for link in sorted(origins(after, b)):
            peers = by_source[kind, link]
            if len(peers) < 2:
                continue
            origin_targets.add(b.key)
            attr, root = link
            shared = common([p.shape for p in peers])
            for key in sorted(shared):
                if prev and prev.shape.get(key) == b.shape.get(key):
                    continue
                if key in ("count", "for_each"):
                    # A conditional on an unrelated flag must not hide a missing guard.
                    # Direct comparisons on this source already have a primary check.
                    if checks_source(after, b, attr, root) or (
                        key in b.fields and checks_source(after, b, key, root)
                    ):
                        continue
                    forms = {guard_mode(p, key) for p in peers}
                    if len(forms) != 1 or guard_mode(b, key) in forms:
                        continue
                elif key in b.shape:
                    continue
                clues.setdefault(
                    key,
                    f"{attr} の入力元 {'/'.join(root)}、既存{len(peers)}件（例 {peers[0].ref}）",
                )
        if clues:
            detail = "、".join(f"{k}（{s}）" for k, s in clues.items())
            diff.append(f"Terraform　{label} の指定が同じ入力元の既存例と異なる　{detail}")
        # One observation per target. Don't re-report an unrelated edit to an
        # existing resource which had no consumer in the first place.
        peers = unchanged[kind]
        if prev or len(peers) < 2:
            continue
        companion_targets += 1
        missing = common([uses[p.key].keys() & baseline[p.key].keys() for p in peers])
        missing -= uses[b.key].keys()
        if missing:
            extra = "、".join(f"{k}（例 {uses[peers[0].key][k]}）" for k in sorted(missing))
            absent.append(
                f"Terraform　同種の既存{len(peers)}件を参照する {extra} から、{label} への直接参照は見つからない。用途の差も確認する。"
            )
    return diff, absent, len(origin_targets), companion_targets


def analyze(before, after):
    """Compare two maps of filtered .tf sources. Group only at presentation time."""
    warnings = []

    def model(files, side):
        blocks = []
        for file, text in sorted(files.items()):
            parsed = read_blocks(file, text)
            if parsed is None:
                warnings.append(
                    f"Terraform の構文を読み取れません。{side}/{file} を差分で確認してください。"
                )
            else:
                blocks.extend(parsed)
        return Model(blocks)

    old = model(before, "before")
    current = model(after, "repo")
    if warnings:
        # Missing blocks could turn a genuine peer into an apparent omission.
        return empty(warnings)
    try:
        grouped, comparable, candidates = compare_tests(old, current)
        questions = [as_question(k, grouped[k]) for k in sorted(grouped)]
        diff, absent, with_origin, with_peers = structural(old, current)
    except (ValueError, RecursionError):
        return empty(["Terraform の入力経路を追えません。差分と呼び出し側を確認してください。"])
    return dict(
        questions=questions,
        notes=diff + absent,
        warnings=warnings,
        metrics=dict(
            conditions=len(questions),
            origins=len(diff),
            companions=len(absent),
            candidates=candidates,
            origin_targets=with_origin,
            companion_targets=with_peers,
            comparable=comparable,
            sites=sum(len(q["sites"]) for q in questions),
        ),
    )


def empty(warnings):
    return dict(
        questions=[],
        notes=[],
        warnings=warnings,
        metrics=dict(
            conditions=0,
            origins=0,
            companions=0,
            comparable=0,
            sites=0,
            candidates=0,
            origin_targets=0,
            companion_targets=0,
        ),
    )
