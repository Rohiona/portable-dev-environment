"""Offline, source-bound checks. Only fixed tool runners receive guest code as data."""

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import time

from . import __version__
from .core import ENGINE, ROOT, Problem, atomic, digest, json_text, lines, load, log, require, stamp
from .intake import REF, FINDS, registered
from .snapshot import SENSITIVE, allowed

PASS = "再現済み"
CONDITIONAL = "条件付き再現"
REFUTED = "反証済み"
UNKNOWN = "未確認"
DOCUMENT = "資料照合"
STRUCTURE = "構造照合"
DUPLICATE = "重複照合"
PENDING = "検証前"
BLOCKED = {PENDING, UNKNOWN, REFUTED}
CONFIRMED = {PASS, CONDITIONAL, DOCUMENT, STRUCTURE, DUPLICATE}
# Why a check ended without confirming the finding. The first two are results of a
# completed check. The others mean the finding has not been checked yet.
NOT_SEEN, CONTRARY = "試した条件では起きず", "指摘と異なる結果"
UNDECIDED, HALTED = "判定できず", "実行未完了"
# The earlier version shows the failure, but the control is expected to show the same thing.
# A version that did not have the feature yet gives that result too, so it settles nothing.
SAME_AS_CONTROL = (
    "変更前も観測は同じ。ただし対照の期待値が問題の観測値と同じで、"
    "機能がまだ無かっただけでも同じ結果になるため、以前からの問題とは決めません。"
)
GUIDE = "依存と検証方法は references/verification.md を確認してください。"
# No shell, arbitrary command, local dependency paths or user-written runner.
TYPES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
RUNNERS = {"probe.cjs", "bundle-check.cjs", "compare-functions.cjs", "compare-blocks.cjs", "ui-probe.cjs"}


class Unavailable(Problem):
    """A valid request did not yield trustworthy observations."""


def _line(value, limit):
    """One printable line from text that came out of the reviewed tree or its run."""
    text = "".join(c if c.isprintable() else " " for c in str(value))
    return " ".join(text.split())[:limit]


# Fixed messages the engine raises when a script cannot be played as written.
HINTS = {
    "missing request": "台本の resolve / reject が指す番号の通信が、その時点で応答待ちではありません。",
    "missing deferred mock": "deferred の呼び出し番号を確認してください。通信とは別に0から数え、完了できるのは1度だけです。",
    "expected file input": "files にはファイル選択用の input を指定してください。",
    "multiple files not allowed": "複数のファイルを選ぶには multiple が必要です。",
    "history": "back / forward で動かせる履歴がありません。",
    "selector must match exactly once": "セレクターに当たる要素が0件か複数です。",
    "inactive target": "対象か祖先の要素が非表示または無効です。",
    "unsupported default action": "リンクの遷移やフォーム送信になる要素は操作できません。",
}


def explain(response):
    """Say what stopped the run and what to correct. A bare code leaves only guessing."""
    code = _line(response.get("error", ""), 120)
    detail = response.get("detail")
    if not isinstance(detail, dict):
        return code

    def imports(rows):
        found = []
        for r in rows[:16] if isinstance(rows, list) else []:
            if not isinstance(r, dict):
                continue
            names = [_line(n, 60) for n in r.get("names") or [] if isinstance(n, str)][:16]
            files = [_line(f, 160) for f in r.get("files") or [] if isinstance(f, str)][:2]
            more = r.get("more") if type(r.get("more")) is int and r["more"] > 0 else 0
            found.append(f"\"{_line(r.get('name'), 160)}\"" + (f"（{'、'.join(names)}）" if names else "")
                         + (f"［{'、'.join(files)}{f' ほか{more}件' if more else ''}］" if files else ""))
        return "、".join(found)

    parts = [code]
    if detail.get("missing"):
        parts.append("読み込めない import　" + imports(detail["missing"]) + "　外部パッケージと収録外のファイルは"
                     "読み込みません。模擬に同じ指定子で丸括弧内の名前を定義するか、収録済みのファイルを指定してください。"
                     "角括弧内は import しているファイルです。")
    if detail.get("incomplete"):
        parts.append("模擬に足りない名前　" + imports(detail["incomplete"])
                     + "　その模擬から import される名前をすべて定義してください。")
    if detail.get("masked"):
        parts.append("収録済みのファイルと重なる模擬　" + imports(detail["masked"]))
    thrown = detail.get("thrown")
    if isinstance(thrown, dict):
        message = _line(thrown.get("message", ""), 300)
        kind = _line(thrown.get("name", ""), 40)
        text = "実行中のエラー　" + (f"{kind}: {message}" if kind else message)
        at = thrown.get("at")
        if isinstance(at, dict):
            text += f"　発生箇所 {_line(at.get('file'), 160)} の「{_line(at.get('code'), 160)}」"
        elif message in HINTS:
            text += "　" + HINTS[message]
        parts.append(text)
    dom = detail.get("dom")
    if isinstance(dom, dict):
        parts.append(f"模擬画面が受け付けない操作　{_line(dom.get('op'), 24)} {_line(dom.get('reason'), 120)}")
    if isinstance(detail.get("unsupported"), list) and detail["unsupported"]:
        parts.append("模擬ブラウザーにない機能　" + "、".join(_line(x, 60) for x in detail["unsupported"][:8]))
    target = detail.get("target")
    if isinstance(target, dict):
        why = _line(target.get("reason"), 120)
        parts.append(f"操作の対象　{_line(target.get('selector'), 160)}　{why}　{HINTS.get(why, '')}".rstrip("　"))
    if isinstance(detail.get("logs"), list) and detail["logs"]:
        parts.append("後始末で出た記録　" + " / ".join(_line(x, 200) for x in detail["logs"][:3]))
    return "　".join(parts)[:1200]


def versions():
    home = ROOT.parent
    pins = load(home / "package.json")["dependencies"]
    actual = {}
    for name in pins:
        manifest = home / "node_modules" / name / "package.json"
        if not manifest.is_file():
            raise Unavailable("道具の依存が不足しています。" + GUIDE)
        actual[name] = load(manifest)["version"]
    if actual != pins:
        raise Unavailable("道具の依存の版が異なります。" + GUIDE)
    return actual


def fields(value, required, optional=()):
    require(
        isinstance(value, dict)
        and set(required) <= value.keys()
        and set(value) <= set(required) | set(optional),
        "検証の項目が不足または不明です。" + GUIDE,
    )


def clean(s, limit=240):
    require(
        isinstance(s, str)
        and s.strip() not in ("", "なし", "未確認", "不明")
        and len(s) <= limit
        and s.replace("　", " ").isprintable()
        and not SENSITIVE.search(s.encode()),
        "検証の説明や出典を確認してください。",
    )
    return s.strip()


def safe_bytes(obj, limit=128 * 1024):
    encoded = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
    require(
        len(encoded) <= limit and not SENSITIVE.search(encoded),
        "検証データが過大か、機密値の可能性があります。",
    )
    return encoded


def same(a, b):
    # In Python False == 0, which would turn a type regression into a pass.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(
        b, sort_keys=True, allow_nan=False
    )


def artifact(run, info, name):
    p = run / "input" / name
    require(
        p.is_file()
        and not p.is_symlink()
        and digest(p.read_bytes()) == info["artifacts"].get(name),
        "収集時と検証資料が異なります。新しい回を準備してください。",
    )
    return load(p)


def source(root, index, name):
    require(
        isinstance(name, str) and allowed(name) and name in index,
        "検証ファイルがこの版の収録対象にありません。",
    )
    p = root / name
    require(
        p.resolve() == p and p.is_file() and p.stat().st_size <= 2 * 1024 * 1024,
        "検証ファイルの場所または大きさが不正です。",
    )
    data = p.read_bytes()
    oid = index[name]
    h = hashlib.new("sha1" if len(oid) == 40 else "sha256")
    h.update(f"blob {len(data)}\0".encode() + data)
    require(
        h.hexdigest() == oid and not SENSITIVE.search(data),
        "収集した版と検証対象が一致しません。新しい回を準備してください。",
    )
    return data.decode("utf-8")


def cite(run, info, tree, ref):
    m = REF.fullmatch(clean(ref, 500))
    require(m and m[1] != "before", "現在の版の根拠を、ファイルと行で指定してください。")
    root = run / "input"
    if m[2] == "desc.md" and not m[1]:
        p = root / "desc.md"
        require(
            not p.is_symlink() and digest(p.read_bytes()) == info["description_sha256"],
            "説明が変わっています。",
        )
        text = p.read_text()
    else:
        text = source(root / "repo", tree["repo"], m[2])
    rows = text.splitlines()
    start, end = int(m[3]), int(m[4] or m[3])
    require(
        1 <= start <= end <= len(rows) and any(s.strip() for s in rows[start - 1 : end]),
        "根拠が空または行番号が範囲外です。",
    )
    return m[2], start, end


def runner(name, data):
    require(name in RUNNERS, "不明な検証方式です。")
    cmd = shutil.which("node")
    if not cmd:
        raise Unavailable("Node.js を導入してください。")
    # Resolve a version-manager shim in the tool directory with a clean environment.
    env = {k: os.environ[k] for k in ("PATH", "MISE_DATA_DIR", "HOME") if k in os.environ}
    env["NODE_NO_WARNINGS"] = "1"
    args = [cmd, "--max-old-space-size=256", str(ENGINE / name)]
    buf = safe_bytes(data, 4 * 1024 * 1024)
    with subprocess.Popen(
        args,
        env=env,
        cwd=ENGINE,
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as child:
        try:
            raw, _ = child.communicate(buf, timeout=8)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as err:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            if isinstance(err, KeyboardInterrupt):
                raise
            raise Unavailable("隔離した処理が時間切れになりました。") from err
    if child.returncode or not raw or len(raw) > 262144:
        raise Unavailable("隔離環境が異常終了しました。" + GUIDE)
    try:
        response = json.loads(raw)
    except ValueError as err:
        raise Unavailable("検証結果が不完全です。" + GUIDE) from err
    safe_bytes(response, 300_000)
    if response.get("ok") is not True:
        raise Unavailable("検証を完了できません。" + explain(response))
    return response


def read_modules(root, index, names):
    if len(names) > 64:
        raise Unavailable("一度に検証できるファイルは64件までです。")
    result = {}
    size = 0
    for name in names:
        s = source(root, index, name)
        size += len(s.encode())
        if size > 524288:
            raise Unavailable("検証対象は合計512KiBに収めてください。")
        result[name] = s
    return result


def observe(spec, out):
    """Treat a return or an intercepted call count as the observable."""
    if "watch" not in spec:
        return out["value"]
    watch = spec["watch"]
    return sum(
        row["module"] == watch["module"] and row["symbol"] == watch["symbol"]
        for row in out["calls"]
    )


def experiment(run, tree, spec, side):
    names = list(dict.fromkeys([spec["entry"], *spec.get("files", [])]))
    if any(f not in tree[side] for f in names):
        return {"state": "比較不可", "reason": "対象または依存がこの版にありません。"}
    order = ("problem", "control")
    request = dict(
        entry=spec["entry"],
        symbol=spec["symbol"],
        mocks=spec.get("mocks", {}),
        watch=spec.get("watch"),
        available=[n for n in tree[side] if n.endswith((*TYPES, ".json"))],
    )
    samples = []
    for pair in (order, order[::-1]):
        request["cases"] = [{"args": spec[k]["args"]} for k in pair]
        for _ in range(13):
            sources = read_modules(run / "input" / side, tree[side], names)
            request["files"] = {n: v for n, v in sources.items() if n.endswith(TYPES)}
            request["configs"] = {n: v for n, v in sources.items() if n.endswith(".json")}
            response = runner("probe.cjs", request)
            if not response.get("needed"):
                break
            names.extend(response["needed"])
        else:
            raise Unavailable("12回の探索で依存がそろいません。files で明示してください。")
        samples.append(dict(zip(pair, response["results"], strict=True)))
    first, replay = samples
    report = dict(
        runtime=response["runtime"],
        declaration=response["declaration"],
        observations=first,
        replay=replay,
        sources={f: tree[side][f] for f in sources},
    )
    if not same(first, replay):
        return dict(report, state="不成立", reason="順序を変えた再実行で結果が揺れました。")
    for key, out in first.items():
        case = spec[key]
        if spec["entry"] not in out["loaded"]:
            return dict(report, state="不成立", reason="対象の入口を通っていません。")
        if not same(case.get("calls", []), out["calls"]):
            return dict(
                report, state="不成立", reason="模擬の呼び出し順・引数・失敗が台本と一致しません。"
            )
        unexpected = [x for x in out["logs"] if x["level"] != "log"]
        if not same(case.get("logs", []), unexpected):
            return dict(
                report, state="不成立", reason="想定外のエラー・警告、または記録漏れがあります。"
            )
    if any(
        not any(
            s["module"] == name and s["symbol"] == symbol
            for out in first.values()
            for s in out["calls"]
        )
        for name, m in request["mocks"].items()
        for symbol in m
    ):
        return dict(report, state="不成立", reason="指定した模擬が実際の処理を通っていません。")
    control, actual = observe(spec, first["control"]), observe(spec, first["problem"])
    report.update(actual=actual, control=control)
    if not same(control, spec["control"]["expected"]):
        return dict(report, state="不成立", reason="対照ケースが期待値と一致しません。")
    if same(actual, spec["problem"]["expected"]):
        return dict(report, state="期待どおり")
    if same(actual, spec["problem"]["failure"]):
        return dict(report, state="問題を観測")
    return dict(report, state="不成立", reason="想定した現象とは異なる結果でした。")


def behavior(run, info, tree, item, spec, proof):
    fields(
        spec,
        ("entry", "symbol", "basis", "problem", "control"),
        ("files", "mocks", "mock_basis", "condition", "watch", "refute", "assertion"),
    )
    cite(run, info, tree, spec["basis"])
    clean(spec["symbol"], 100)
    args = spec.get("files", [])
    require(
        isinstance(args, list)
        and all(
            isinstance(f, str) and f.endswith(TYPES) and allowed(f) for f in [spec["entry"], *args]
        ),
        "対象は収集したJS・TSの相対パスで指定してください。",
    )
    refs = [REF.fullmatch(x) for x in item["body"]["refs"]]
    spans = [(int(m[3]), int(m[4] or m[3])) for m in refs if m and m[2] == spec["entry"]]
    require(spans, "入口のファイルを指摘の根拠に含めてください。")
    prob, control = spec["problem"], spec["control"]
    for k, c in (("problem", prob), ("control", control)):
        fields(c, ("args", "expected", *(["failure"] if k == "problem" else [])), ("calls", "logs"))
        require(isinstance(c["args"], list), "args は配列です。")
    require(not same(prob["expected"], prob["failure"]), "問題の値と期待値を区別してください。")
    require(
        len(prob["args"]) == len(control["args"])
        and sum(not same(a, b) for a, b in zip(prob["args"], control["args"])) == 1,
        "対照は同じ台本で引数を1か所だけ変えてください。",
    )
    if "mocks" in spec:
        require(isinstance(spec["mocks"], dict) and spec["mocks"], "模擬の定義を指定してください。")
        require(
            all(not k.startswith((".", "/", ":")) for k in spec["mocks"]),
            "相対参照や実コードの置き換えはできません。",
        )
        require("mock_basis" in spec and "condition" in spec, "模擬には条件と出典が必要です。")
        cite(run, info, tree, spec["mock_basis"])
    else:
        require(not {"mock_basis", "watch"} & spec.keys(), "模擬の定義がありません。")
    if "watch" in spec:
        w = spec["watch"]
        fields(w, ("module", "symbol"))
        require(
            isinstance(w["module"], str)
            and isinstance(spec["mocks"].get(w["module"]), dict)
            and w["symbol"] in spec["mocks"][w["module"]],
            "観測する模擬が定義されていません。",
        )
    if "condition" in spec:
        clean(spec["condition"])
    require(
        spec.get("assertion", "possible") in ("possible", "always"), "発生条件を確認してください。"
    )
    if "refute" in spec:
        require(spec.get("assertion") == "always", "発生の可能性を正常な一例では反証できません。")
        fields(spec["refute"], ("reason", "source"))
        clean(spec["refute"]["reason"])
        path, start, end = cite(run, info, tree, spec["refute"]["source"])
        require(
            path == spec["entry"] and any(a <= end and b >= start for a, b in spans),
            "反証には該当する処理の根拠を示してください。",
        )
        require("condition" not in spec and not spec.get("mocks"), "仮定に頼る反証はできません。")

    new = proof["repo"] = experiment(run, tree, spec, "repo")
    declaration = new.get("declaration")
    if not declaration or not any(
        a <= declaration["to"] and b >= declaration["from"] for a, b in spans
    ):
        raise Unavailable(
            "対象の関数宣言と根拠が対応しません。入口に直接対応する根拠を確認してください。"
        )
    try:
        old = experiment(run, tree, spec, "before")
    except (Unavailable, ValueError, OSError) as err:
        old = dict(
            state="比較不可",
            reason=str(err) if isinstance(err, Problem) else "変更前の検証に失敗。",
        )
    proof["before"] = old
    if new["state"] == "問題を観測":
        proof["comparison"] = {"問題を観測": "以前から", "期待どおり": "今回から"}.get(
            old["state"], "比較不可"
        )
        if proof["comparison"] == "以前から" and same(control["expected"], prob["failure"]):
            proof["comparison"], proof["comparison_reason"] = "比較不可", SAME_AS_CONTROL
        stated = {"はい": "以前から", "いいえ": "今回から"}.get(item["body"].get("before_answer"))
        if stated and proof["comparison"] not in (stated, "比較不可"):
            return UNKNOWN, "変更前の観測が提出内容と異なります。訂正後に再検証してください。"
        return (
            CONDITIONAL if "condition" in spec else PASS
        ), "問題条件と対照を別々の環境で順序を変えて再確認。"
    if new["state"] == "期待どおり":
        proof["comparison"] = {"問題を観測": "この条件では解消", "期待どおり": "再現せず"}.get(
            old["state"], "比較不可"
        )
        if "refute" in spec:
            return REFUTED, spec["refute"]["reason"]
        return UNKNOWN, "試した条件では起きませんでした。これだけでは反証にしません。"
    return UNKNOWN, new["reason"]


def bundle(run, info, tree, item, spec, proof):
    fields(spec, ("build", "basis"))
    cite(run, info, tree, spec["basis"])
    table = artifact(run, info, "builds.json")["issues"]
    key = clean(spec["build"], 10)
    require(
        re.fullmatch(r"B[1-9]\d*", key) and int(key[1:]) <= len(table),
        "対象のビルド候補がありません。",
    )
    issue = table[int(key[1:]) - 1]
    require(
        issue["side"] == "repo" and issue["kind"] == "fixed-extension" and issue["resolved"],
        "固定拡張子と対照を特定できません。静的な候補にとどめます。",
    )
    if issue.get("absent") is not True:
        raise Unavailable("収集対象外の指定先は Git 上の欠落を確認できません。")
    require(
        any(
            m and m[2] == issue["file"] and int(m[3]) <= issue["line"] <= int(m[4] or m[3])
            for m in map(REF.fullmatch, item["body"]["refs"])
        ),
        "対象の import を根拠に含めてください。",
    )
    source(run / "input/repo", tree["repo"], issue["config"])
    names = list(dict.fromkeys([*issue["chain"], issue["resolved"]]))
    require(
        allowed(issue["expected"]) and issue["expected"] not in tree["repo"],
        "指定先の存在を再確認してください。",
    )
    files = read_modules(run / "input/repo", tree["repo"], names)
    args = dict(files=files, issue=issue)
    a = runner("bundle-check.cjs", args)
    b = runner("bundle-check.cjs", args)
    proof.update(
        issue=issue,
        repo=a,
        replay=b,
        comparison="静的な差分のみ",
        sources={f: tree["repo"][f] for f in [issue["config"], *names]},
    )
    if same(a, b) and a["confirmed"] and a["fixedFailed"] and a["controlPassed"]:
        return (
            CONDITIONAL,
            "抽出した固定拡張子の規則で解決に失敗し、通常の参照先では成功。全体ビルドは未確認。",
        )
    return UNKNOWN, "限定したバンドルで差を確定できません。対象版のビルド条件を確認してください。"


def lock_control(run, info, tree, item, spec, proof):
    """A controlled experiment establishes a tool behavior, never the CI outcome."""
    from . import ci_control

    fields(spec, ("ci", "basis"))
    cite(run, info, tree, spec["basis"])
    key = clean(spec["ci"], 10)
    issues = artifact(run, info, "ci.json")["issues"]
    require(
        re.fullmatch(r"C[1-9]\d*", key) and int(key[1:]) <= len(issues),
        "該当するCIの候補がありません。",
    )
    issue = issues[int(key[1:]) - 1]
    require(issue["mode"] == "write" and issue["locks"], "ロックの更新条件を確認してください。")
    require(
        any(
            m and m[2] == issue["file"] and int(m[3]) <= issue["line"] <= int(m[4] or m[3])
            for m in map(REF.fullmatch, item["body"]["refs"])
        ),
        "導入コマンドの行を指摘の根拠に含めてください。",
    )
    deps = artifact(run, info, "inventory.json")["repo"]["dependencies"]
    sources = {issue["file"]: tree["repo"][issue["file"]]}
    if version_path := issue["version_file"]:
        source(run / "input/repo", tree["repo"], version_path)
        sources[version_path] = tree["repo"][version_path]
    proof.update(
        issue=issue,
        sources=sources,
        locks={p: deps[p] for p in issue["locks"]},
        comparison="変更前は静的に照合。実行は架空の依存を使った対照実験。",
    )
    first = proof["repo"] = ci_control.check(issue["kind"], issue["version"])
    if not first["confirmed"]:
        return UNKNOWN, first["reason"]
    second = proof["replay"] = ci_control.check(issue["kind"], issue["version"])
    if not same(first, second):
        return UNKNOWN, "CIの依存導入の再試行で結果が一致しません。"
    return CONDITIONAL, (
        f"{key} {issue['kind']} {first['version']}。{first['reason']}"
        "対象のCI全体の成否と外部設定は未確認。"
    )


def linked_questions(run, plan, item):
    """Resolve explicit links from the latest answers, including aliases and restored questions."""
    events = lines(run / "review/chat/out.jsonl")
    linked = {k for k, x in registered(events).items() if x["id"] == item["id"]}
    latest = {x["id"]: x for x in events if x["t"] == "check"}
    restored = {x["restored"] for x in events if x["t"] == "finding"
                and x["id"] == item["id"] and x.get("restored")}
    return [q for i, q in enumerate(plan["questions"], 1)
            if (q.get("category") == "return-use" and f"問い{i}" in restored)
            or linked.intersection(latest.get(f"問い{i}", {}).get("findings", []))]


def linked_checks(run, info, item):
    if not item.get("id") or "dry.json" not in info.get("artifacts", {}):
        return set()
    plan = artifact(run, info, "plan.json")
    return {q["reviewKey"] for q in linked_questions(run, plan, item) if q.get("reviewKey")}


def evaluate(run, info, item, spec, proof, *, jest_repo=None, previous=None):
    tree = artifact(run, info, "tree-id.json")
    body = item["body"]
    for ref in body["refs"]:
        cite(run, info, tree, ref)
    if "blocked" in spec:
        fields(spec, ("blocked", "setup"))
        if jest_repo:
            from . import jest_policy
            jest_policy.blocked(run, info, item, previous)
        return UNKNOWN, clean(spec["blocked"]) + "　次に必要な準備　" + clean(spec["setup"])
    linked=linked_checks(run,info,item)
    if linked:
        require(spec.get("dry",spec.get("architecture")) in linked,
                "指摘に結び付いた構造・重複候補を検証してください。"+"、".join(sorted(linked)))
        if any(k.startswith("D") for k in linked):
            require("dry" in spec,"重複の指摘は同じ入力で両方の処理を確認してください。")
    if "jest" in spec:
        from .regression import verify
        return verify(run, info, tree, item, spec, proof, jest_repo)
    if "architecture" in spec:
        from .structure import verify_group
        return verify_group(run, info, tree, item, spec, proof)
    if "dry" in spec:
        from .dry import verify_pair
        return verify_pair(run, info, tree, item, spec, proof)
    if "fact" in spec:
        fields(spec, ("fact", "basis"))
        require(
            body["kind"] == "抜け"
            or (
                body["size"] == "コードは変えない"
                and body.get("touch")
                and all(
                    REF.fullmatch(r)[2].endswith((".md", ".mdx", ".txt")) for r in body["touch"]
                )
            ),
            "動作の指摘に資料照合だけでは不十分です。実行条件を整えてください。",
        )
        cite(run, info, tree, spec["basis"])
        return DOCUMENT, clean(spec["fact"])
    if "ci" in spec:
        return lock_control(run, info, tree, item, spec, proof)
    proof["tools"] = versions()
    if "ui" in spec or "entry" in spec:
        from . import entry_slice
        route = entry_slice.resolve(run, info, tree, item)
        if route:
            proof["entry"] = route
            if "gap" in route:
                return UNKNOWN, route["gap"]
            ui = spec.get("ui", {})
            if (not isinstance(ui, dict) or ui.get("entry") != route["file"]
                    or ui.get("symbol", "default") != route["exportedAs"]):
                return UNKNOWN, f"画面の入口 {route['entry']} から検証してください。"
        from . import jest_policy
        ui = spec.get("ui", spec)
        require(isinstance(ui, dict), "検証の入口を確認してください。")
        proof["fallback"] = jest_policy.allow(run, info, ui.get("entry"), previous, jest_repo)
    if "ui" in spec:
        from .screen import verify
        result = verify(run, info, tree, item, spec, proof)
    elif "build" in spec:
        return bundle(run, info, tree, item, spec, proof)
    else:
        result = behavior(run, info, tree, item, spec, proof)
    from . import mock_guard
    if result[0] in (PASS, CONDITIONAL, REFUTED) and mock_guard.applies(spec, proof):
        if reason := mock_guard.check(run, info, tree, item, spec, proof):
            return UNKNOWN, reason
    return result


def policy(run):
    version = load(run / "source.json").get("verification")
    require(version in (None, 1), "この形式の検証記録には対応していません。")
    return version == 1


def history(run, board):
    """Never apply evidence from another revision, even when the ID is reused."""
    latest = {}
    info = load(run / "source.json")
    records = lines(run / "verification.jsonl")
    for e in records:
        require(
            e.get("head") == info["head"] and e.get("base") == info["base"],
            "検証対象の版が一致しません。",
        )
        require(e["state"] in CONFIRMED | {UNKNOWN, REFUTED}, "不明な検証状態です。記録を確認してください。")
        key = e["item"]
        if key in board["X"] and e["sha"] == board["X"][key]["sha"]:
            if (e["state"] in (PASS, CONDITIONAL) and "ui" in e["plan"]
                    and not e["proof"].get("repo", {}).get("react")):
                # Preserve the original log and decisions, but never admit a
                # legacy screen result as version-matched evidence for a question.
                e = dict(e, state=UNKNOWN, reason="旧記録は React の版が未照合です。start --new で同じ版を準備してください。")
            latest[key] = e
    # A deleted retry must not bring back an earlier, now stale confirmation.
    if (run / "done.json").exists():
        done = load(run / "done.json")
        if "receipt" in done:
            require(done.get("verification_ids") == [r["id"] for r in records],
                    "検証の記録に欠落または順番の不一致があります。元の履歴を確認してください。")
    from . import mock_guard
    return {k: mock_guard.legacy(run, info, board["X"][k], row) for k, row in latest.items()}


def state(row):
    return row["state"] if row else PENDING


def unfinished(row):
    """The check reached no conclusion, and the person has not set the finding aside.

    A finding that was run and did not occur is a result. One whose run stopped, or
    whose script did not hold, has not been checked at all and must not pass in silence.
    """
    return bool(row) and row["state"] == UNKNOWN and row["event"] != "defer" \
        and not row["reason"].startswith((NOT_SEEN, CONTRARY))


def show(row):
    if not row:
        return PENDING
    s = [row["state"], row["reason"]]
    spec, proof = row["plan"], row["proof"]
    if spec.get("basis"):
        s.append("期待・根拠 " + spec["basis"])
    if case := proof.get("jest"):
        origin = "追加ケース" if case["added"] else "既存テスト"
        s.append(f"Jest {origin} {case['test']}　{case['name']}")
        if case.get("red"):
            s.append(f"RED　期待 {case['expected']}、観測 {case['received']}")
    route = proof.get("entry")
    if route and "entry" in route:
        if route.get("checks") and not route["missing"]:
            s.append(f"入口 {route['entry']} の実行、{route['read']}行の入力、"
                     f"{route['decision']}行の判定、{route['sink']}行の呼び出しを確認")
        elif row["state"] == UNKNOWN:
            from .entry_slice import hint
            s.append(hint(route))
    if fallback := proof.get("fallback"):
        s.append("QuickJS の使用理由 " + fallback["reason"])
    if spec.get("condition"):
        s.append("前提条件 " + spec["condition"])
    if spec.get("mock_basis"):
        s.append("模擬の出典 " + spec["mock_basis"])
    if spec.get("refute"):
        s.append("反証の根拠 " + spec["refute"]["source"])
    if "actual" in proof.get("repo", {}):

        def short(obj):
            t = json.dumps(obj, ensure_ascii=False)
            return t if len(t) <= 70 else t[:69] + "…"

        target = spec.get("symbol", spec.get("observe", ""))
        if isinstance(target, dict):
            target = f"{_line(target.get('module', ''), 160)} / {_line(target.get('name', ''), 100)} の呼び出し回数"
        s.append(
            f"{target}　期待 {short(spec['problem']['expected'])}、"
            f"観測 {short(proof['repo']['actual'])}、対照 {short(proof['repo']['control'])}"
        )
    if "comparison" in proof and not proof.get("mockGuard", {}).get("blocked"):
        s.append("前後比較 " + proof["comparison"])
        if "comparison_reason" in proof:
            s.append("変更前の制約 " + proof["comparison_reason"])
        elif "ui" in spec and proof["comparison"] == "比較不可":
            reason = proof.get("before", {}).get("reason")
            if reason:
                s.append("変更前の制約 " + reason[:180])
    return "　".join(s)


def report(run, b, key=None):
    require(
        policy(run), "旧版または練習用の回です。新しい実行検証には start --new を使ってください。"
    )
    items = {i: x for i, x in b["X"].items() if x["kind"] in FINDS}
    latest = history(run, b)
    if key:
        require(key in items, "指摘IDを確認してください。")
        return json_text(
            [r for r in lines(run / "verification.jsonl") if r["item"] == key]
        ).rstrip()
    result = [f"{i}　{x['body']['title']}　{show(latest.get(i))}" for i, x in items.items()]
    return "\n".join(result + [budget(run), GUIDE])


def budget(run):
    from .budget import summary
    return summary(run)


def record(run, b, key, spec=None, *, replay=False, reopen=None, defer=None, jest_repo=None):
    require(
        (run / "done.json").exists() and policy(run),
        "現行版の資料を使い、提出を確定してから検証してください。",
    )
    item = b["X"].get(key)
    require(item and item["kind"] in FINDS, "検証対象の指摘IDを確認してください。")
    require(
        not any(key in a["指摘"] for a in b["answered"]),
        "回答済みです。判断の前提が変わった場合は amend で対象を訂正してください。",
    )
    prev = history(run, b).get(key)
    info = load(run / "source.json")
    event = "probe"
    started = time.monotonic()
    proof = {}
    # Stopped before any observation: the runner, its inputs, or a script declared as blocked.
    halted = False
    if reopen:
        require(state(prev) == REFUTED, "反証済みの指摘だけを戻せます。")
        spec = prev["plan"]
        event, verdict, reason, halted = "reopen", UNKNOWN, "再調査　" + clean(reopen), True
    elif defer:
        require(unfinished(prev), "検証で結論が出ていない指摘だけを保留にできます。")
        spec = prev["plan"]
        event, verdict = "defer", UNKNOWN
        if prev["proof"].get("mockGuard", {}).get("blocked"):
            proof["mockGuard"] = prev["proof"]["mockGuard"]
        reason = "本人の判断で保留　" + clean(defer) + "　保留前　" + prev["reason"][:400]
    else:
        if replay:
            require(prev and prev["event"] == "probe", "再実行する台本がありません。")
            spec = prev["plan"]
            require("blocked" not in spec, "準備が整ったら新しい台本を指定してください。")
        if "refute" in spec:
            trial = {k: v for k, v in spec.items() if k != "refute"}
            require(
                prev
                and prev["event"] == "probe"
                and prev["proof"].get("repo", {}).get("state") == "期待どおり"
                and (same(prev["plan"], trial) or same(prev["plan"], spec)),
                "反証の前に、同じ条件で問題が起きないことを独立に観測してください。",
            )
        try:
            safe_bytes(spec)
            verdict, reason = evaluate(run, info, item, spec, proof, jest_repo=jest_repo, previous=prev)
        except (KeyError, TypeError, ValueError, OSError) as e:
            raise Problem("検証データや実行環境を確認してください。" + GUIDE) from e
        except Unavailable as exc:
            verdict, reason, halted = UNKNOWN, str(exc), True
        halted = halted or "blocked" in spec
    if verdict == UNKNOWN and event != "defer":
        observed = proof.get("repo", {})
        category = (
            HALTED if halted or not proof
            else proof["outcome"] if proof.get("outcome") in (NOT_SEEN, CONTRARY)
            else NOT_SEEN if observed.get("state") == "期待どおり"
            else UNDECIDED
        )
        reason = f"{category}　{reason}"
    revision = bool(prev and prev["event"] == "probe" and not same(prev["plan"], spec))
    record = dict(
        event=event,
        item=key,
        sha=item["sha"],
        head=info["head"],
        base=info["base"],
        tool_version=__version__,
        at=stamp(),
        plan=spec,
        proof=proof,
        state=verdict,
        reason=reason,
        revision=revision,
        ms=round(1000 * (time.monotonic() - started)),
    )
    if verdict == UNKNOWN:
        from .improvements import snapshot
        record["improvement"] = snapshot(item, record)
    record["id"] = digest(safe_bytes(record, 2_000_000) + os.urandom(16))[:20]
    log(run / "verification.jsonl", record)
    done = load(run / "done.json")
    if "receipt" in done:
        done["verification_ids"].append(record["id"])
        atomic(run / "done.json", done)
    note = ""
    if verdict == UNKNOWN:
        note = "\n" + ("検証で結論が出ていません。" if unfinished(record) else "")
        note += f"未確認の改善課題に記録しました。根拠と準備は pr-review improvements {run.name} で確認できます。"
    elif state(prev) == UNKNOWN:
        note = "\n改善課題の再検証が完了しました。"
    return f"{key}　{show(record)}{note}\n{budget(run)}"
