"""A matched assertion on a real, referenced path; a nonzero exit is not evidence."""
import json
from pathlib import PurePosixPath
import re
from collections import Counter

from . import entry_slice, evidence as ev, jest_policy, jest_runner, library_files, mock_guard, snapshot, test_targets
from .core import Problem, digest, require

MAX_FILES = 64
MAX_BYTES = 2 * 1024 * 1024
MATCHERS = ("toBe", "toEqual", "toStrictEqual")


def _label(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _validate(run, info, tree, item, spec):
    ev.fields(spec, ("condition", "basis", "jest"))
    require(item["body"].get("kind") == "指摘" or spec["basis"] is None,
            "仕様の抜けは期待値を断定せず basis に null を指定してください。")
    ev.clean(spec["condition"])
    if spec["basis"] is not None:
        ev.cite(run, info, tree, spec["basis"])
    plan = spec["jest"]
    ev.fields(plan, ("test", "target", "name", "control", "expected", "received"),
              ("files", "modules", "aliases", "code"))
    target, test = plan["target"], plan["test"]
    files, modules, aliases = plan.get("files", []), plan.get("modules", []), plan.get("aliases", {})
    require(isinstance(files, list) and len(files) <= MAX_FILES
            and all(isinstance(n, str) and len(n) <= 512 and snapshot.allowed(n)
                    and n.endswith(ev.TYPES + (".json",)) and PurePosixPath(n).name != "package.json"
                    for n in [test, target, *files]), "収録した JS・TS と補助 JSON を相対パスで指定してください。")
    require(test.endswith(ev.TYPES) and test_targets.TEST.search(test)
            and not test_targets.TEST.search(target) and target.endswith(ev.TYPES)
            and test not in files, "テストファイルと実装を区別してください。")
    refs = [ev.REF.fullmatch(ref) for ref in item["body"]["refs"]]
    spans = [(int(m[3]), int(m[4] or m[3])) for m in refs if m and m[2] == target]
    require(spans, "Jest の検証対象を指摘の根拠に含めてください。")
    for key in ("name", "control"):
        require(ev.clean(plan[key], 240) == plan[key], "テスト名を確認してください。")
    require(plan["name"].casefold() != plan["control"].casefold(), "対照は別のテストを指定してください。")
    require(not ev.same(plan["expected"], plan["received"])
            and all(len(_label(plan[k])) <= 240 for k in ("expected", "received")),
            "異なる期待値と問題時の値を各240字以内で指定してください。")
    if "code" in plan:
        text = plan["code"]
        require(isinstance(text, str) and text.strip() and len(text.encode()) <= 65536
                and "\0" not in text, "追加ケースだけを64KiB以内で指定してください。")
    else:
        require(test in tree["repo"], "既存のテストを選ぶか、新しいケースを指定してください。")
    require(isinstance(modules, list) and len(modules) <= 32, "直接利用するパッケージを列挙してください。")
    for module in modules:
        library_files._module(module)
    require(isinstance(aliases, dict) and len(aliases) <= 32 and all(
        re.fullmatch(r"[@A-Za-z0-9_][@\w./-]{0,199}", k) and k not in modules
        and v in [target, *files] for k, v in aliases.items()),
        "別名の対応先は検証する実装または補助ファイルだけです。")
    return spans


def _files(run, tree, side, plan):
    result = {}
    size = 0
    for path in dict.fromkeys([plan["target"], *plan.get("files", [])]):
        text = ev.source(run / "input" / side, tree[side], path)
        size += len(text.encode())
        require(size <= MAX_BYTES, "テストで読む実装と補助ファイルは合計2MiBまでです。")
        result[path] = text
    return result


def _paths(coverage, spans):
    """Use the focused run only. An unrelated control must not satisfy this check."""
    hits = {v["start"]["line"] for k, v in coverage.get("statementMap", {}).items()
            if coverage["s"].get(k, 0) > 0}
    return sorted(n for n in hits if any(a <= n <= b for a, b in spans))[:16]


def _judge(rows, code, plan, *, focus=False):
    active = [r for r in rows if r["status"] != "pending"] if focus else rows
    cases = {r["fullName"]: r for r in active}
    if (not cases or len(cases) != len(active)
            or any(r["status"] not in ("passed", "failed") or r.get("invocations") != 1 for r in active)):
        raise ev.Unavailable("テスト名の重複、未実行、再試行があります。1回ずつ実行してください。")
    if plan["name"] not in cases or (focus and len(cases) != 1):
        raise ev.Unavailable("対象テストを一意に選べません。describe を含む完全なテスト名を確認してください。")
    row = cases[plan["name"]]
    if not focus:
        control = cases.get(plan["control"])
        if not control or control["status"] != "passed" or not control["numPassingAsserts"]:
            raise ev.Unavailable("正常な対照の検査が通っていません。対照と環境を確認してください。")
        if any(r["status"] != "passed" for r in rows if r is not row):
            raise ev.Unavailable("対象外のテストも失敗しています。失敗を切り分けてください。")
    if row["status"] == "passed" and code == 0 and row["numPassingAsserts"]:
        return "GREEN"
    details = row.get("failureDetails", [])
    if code != 1 or row["status"] != "failed" or len(details) != 1 or not isinstance(details[0], dict):
        raise ev.Unavailable("テストの終了と失敗の記録が合いません。設定や後処理を確認してください。")
    m = details[0].get("matcherResult")
    if not isinstance(m, dict) or m.get("name") not in MATCHERS or m.get("pass") is not False:
        raise ev.Unavailable("指定した比較による失敗ではありません。例外・待機時間と検査方法を確認してください。")
    if any(key not in m or not ev.same(m[key], plan[source])
           for key, source in (("expected", "expected"), ("actual", "received"))):
        return "OTHER"
    return "RED"


def _experiment(runtime, files, plan, spans, record, baseline=(), *, route=None):
    rows, code, _ = jest_runner.execute(runtime, files, plan)
    if baseline and Counter(r["fullName"] for r in baseline) - Counter(r["fullName"] for r in rows):
        raise ev.Unavailable("追加前のテストが一部実行されていません。元のケースを維持してください。")
    result = _judge(rows, code, plan)
    record.update(total=len(rows), control=plan["control"], result=result)
    if result == "OTHER":
        return result
    focused, code, coverage = jest_runner.execute(runtime, files, plan, focus=True)
    record["replay"] = _judge(focused, code, plan, focus=True)
    if record["replay"] != result:
        raise ev.Unavailable("対象だけを別に実行すると結果が変わりました。状態の共有を確認してください。")
    if route:
        # A reviewer may cite adjacent JSX. Machine-derived lines are attested too.
        spans = spans + [(route[k], route[k]) for k in ("read", "decision", "sink")]
    record["lines"] = _paths(coverage, spans)
    if result == "RED" and route and not entry_slice.check(route, coverage):
        return "MISSED_ENTRY"
    if not record["lines"]:
        raise ev.Unavailable("対象だけの実行で根拠行の通過を確認できません。対象の処理と模擬範囲を確認してください。")
    return result


def _before(run, info, tree, repo, plan, spec_text, proof):
    # The test remains identical, even if an older test already existed.
    if any(p not in tree["before"] for p in [plan["target"], *plan.get("files", [])]):
        proof.update(comparison="比較不可", comparison_reason="変更前に同じ対象または補助ファイルがありません。")
        return
    try:
        files = _files(run, tree, "before", plan)
        files[plan["test"]] = spec_text
        runtime = jest_runner.environment(repo, info["base"], plan["target"], plan.get("modules", []))
        result = _experiment(runtime, files, plan, [(1, 2**31)], proof.setdefault("before", {}))
        proof["comparison"] = {"RED": "以前から", "GREEN": "今回から"}.get(result, "比較不可")
    except (Problem, OSError, ValueError, TypeError, KeyError):
        proof.update(comparison="比較不可", comparison_reason="変更前の環境・入力・対照を同じ条件で確認できません。")


def verify(run, info, tree, item, spec, proof, repo):
    spans = _validate(run, info, tree, item, spec)
    plan = spec["jest"]
    test = plan["test"]
    case = proof["jest"] = dict(test=test, name=plan["name"], added="code" in plan, red=False)
    if not repo:
        raise ev.Unavailable("Jest は未実行です。内容を確認した信頼済みのテストだけ --jest-repo で指定してください。")
    route = entry_slice.resolve(run, info, tree, item)
    if route:
        proof["entry"] = route
        if route.get("gap"):
            return ev.UNKNOWN, route["gap"]
        if route["file"] != plan["target"]:
            return ev.UNKNOWN, f"入口を検査できません。Jest の target に {route['file']} を指定してください。"
    files = _files(run, tree, "repo", plan)
    original = ev.source(run / "input/repo", tree["repo"], test) if test in tree["repo"] else ""
    try:
        try:
            runtime = jest_runner.environment(repo, info["head"], plan["target"], plan.get("modules", []))
        except (Problem, ValueError, TypeError, KeyError, OSError):
            # Only a failure of the independent core check can authorize fallback.
            reason = jest_policy.fixed_failure(repo, info["head"], plan["target"])
            if reason:
                case["unavailable"] = reason
                raise ev.Unavailable(f"Jest の固定依存が使えません。{reason} 同じ指摘・入口と --jest-repo で QuickJS を試せます。") from None
            raise
        proof["tools"] = runtime[2]
        baseline = []
        if "code" in plan and test in tree["repo"]:
            rows, code, _ = jest_runner.execute(runtime, {**files, test: original}, plan)
            if code or not rows or any(x["status"] != "passed" or x["fullName"] == plan["name"] for x in rows):
                raise ev.Unavailable("追加前のテストが全件合格していないか、同名のケースが既にあります。")
            baseline = rows
            case["baseline"] = len(rows)
        text = files[test] = original + ("\n" + plan["code"] if "code" in plan else "")
        case["sha256"] = digest(text.encode())
        result = _experiment(runtime, files, plan, spans, case, baseline, route=route)
    except ev.Unavailable:
        raise
    except (Problem, ValueError, TypeError, KeyError, OSError) as e:
        reason = str(e)[:180] if isinstance(e, Problem) else "導入版・ファイルとテスト結果を確認してください。"
        raise ev.Unavailable("Jest の実行準備または結果の照合ができません。" + reason) from e
    if result == "MISSED_ENTRY":
        return ev.UNKNOWN, (f"Jest は RED ですが、{route['entry']} からの経路を確認できません。"
                            "通過を確認できない箇所　" + "、".join(route["missing"]))
    if result == "RED":
        case.update(red=True, expected=_label(plan["expected"]), received=_label(plan["received"]))
    if reason := mock_guard.check(run, info, tree, item, spec, proof):
        return ev.UNKNOWN, reason
    if result == "GREEN":
        proof["outcome"] = ev.NOT_SEEN
        return ev.UNKNOWN, "Jest の対象と対照が通りました。この条件で再現せず、他の条件は未確認です。"
    if result != "RED":
        proof["outcome"] = ev.CONTRARY
        return ev.UNKNOWN, "Jest の期待値または実測値が申告と異なります。検査の対象と条件を確認してください。"
    if not spec["basis"]:
        return ev.UNKNOWN, "失敗は再現しましたが、期待する動作の根拠が未確認です。仕様を確認してください。"
    _before(run, info, tree, repo, plan, text, proof)
    stated = {"はい": "以前から", "いいえ": "今回から"}.get(item["body"].get("before_answer"))
    if stated and proof["comparison"] not in (stated, "比較不可"):
        return ev.UNKNOWN, "変更前の観測が提出内容と異なります。訂正後に再検証してください。"
    return ev.CONDITIONAL, "対照は合格。対象のみの再実行でも根拠行を通り、指定の比較で失敗しました。"
