"""Optional, read-only comparison of npm declaration metadata for a saved review."""

import json
from pathlib import PurePosixPath
import re

from . import evidence, library_files, react_locks, snapshot
from .core import ENGINE, Problem, digest, json_text, load, node_env, require, run_child

SIDE = {"before": "変更前", "repo": "変更後"}
TESTS = re.compile(r"(^|/)(__tests__|tests?|stories)/|\.(spec|test|stories)\.")
MAX_SOURCE = 4 * 1024 * 1024
MAX_TYPES = 16 * 1024 * 1024
MAX_USES = 48


def _analyze(data):
    try:
        raw = run_child(
            ["node", "--max-old-space-size=512", str(ENGINE / "parts/library-api.cjs")],
            cwd=ENGINE, env=node_env(), seconds=45,
            data=json.dumps(data, ensure_ascii=False).encode(),
        )
    except Problem as exc:
        raise Problem("型宣言の解析が完了しませんでした。確認済みにはできません。") from exc
    require(len(raw) <= MAX_SOURCE and not snapshot.SENSITIVE.search(raw),
            "解析結果が大きすぎるか、保護対象を含むため表示できません。")
    return json.loads(raw)


def _sources(run, info):
    tree = evidence.artifact(run, info, "tree-id.json")
    plan = evidence.artifact(run, info, "plan.json")
    sources, skipped = [], []
    total = 0
    for change in plan["files"]:
        file = change["file"]
        if not file.endswith(react_locks.SOURCE):
            continue
        if TESTS.search(file) or file.endswith(library_files.DECLARATIONS):
            skipped.append(file)
            continue
        for side, index in tree.items():
            require(side in SIDE, "不明な版の記録です。")
            if file not in index:
                continue
            body = evidence.source(run / "input" / side, index, file)
            total += len(body.encode())
            require(total <= MAX_SOURCE, "変更したソースが上限を超え、型宣言を確認できません。")
            scope = next((str(p) for p in PurePosixPath(file).parents
                          if str(p / "package.json") in index), ".")
            sources.append(dict(side=side, file=file, scope=scope, text=body))
    return sources, skipped


def collect(run, repo):
    info = load(run / "source.json")
    require(info.get("artifacts") and not info.get("demo"), "版を確認できる保存済みのレビューを指定してください。")
    sources, skipped = _sources(run, info)
    scan = _analyze(dict(action="scan", sources=sources))
    uses, packages, slots, failures = [], [], {}, []
    total = 0
    for i, use in enumerate(scan["uses"]):
        source = sources[use["index"]]
        commit = info["head" if source["side"] == "repo" else "base"]
        try:
            require(i < MAX_USES and total < MAX_TYPES, "型宣言の解析上限を超えました。")
            package = library_files.resolve(repo, commit, source["file"], use["spec"])
            key = (package["name"], package["version"], package["entry"],
                   digest(json_text(package["files"]).encode()))
            if key not in slots:
                size = sum(len(text.encode()) for text in package["files"].values())
                require(total + size <= MAX_TYPES, "型宣言の総量が上限を超えました。")
                total += size
                slots[key] = len(packages)
                packages.append(package)
            uses.append(dict(use, pkg=slots[key], lock=package["lock"]))
        except Problem as exc:
            failures.append(dict(use, error=str(exc)))
    rows = _analyze(dict(action="inspect", sources=sources, uses=uses, packages=packages)) if uses else []
    require(len(rows) == len(uses), "型宣言の処理件数に不一致があります。")
    output = []
    for u, r in zip(uses, rows):
        require(all(u[k] == r[k] for k in ("index", "spec", "at")), "型宣言の対応先が一致しません。")
        pkg = packages[u["pkg"]]
        output.append(dict(**r, lock=u["lock"], name=pkg["name"], version=pkg["version"],
                           entry=pkg["entry"], types=pkg.get("types"), files=len(pkg["files"])))
    for u in failures:
        output.append(dict(index=u["index"], at=u["at"], spec=u["spec"],
                           gaps=[u["error"]], links=[], notes=[]))
    for r in output:
        source = sources[r.pop("index")]
        r.update(side=source["side"], file=source["file"], scope=source["scope"])
    require(len(output) == len(scan["uses"]), "参照先の件数を照合できません。")
    return dict(base=info["base"], head=info["head"], uses=output,
                gaps=scan["gaps"], skipped=skipped,
                counts=dict(imports=len(scan["uses"]), resolved=len(uses),
                            links=sum(len(x["links"]) for x in rows),
                            notes=sum(len(x["notes"]) for x in rows),
                            incomplete=sum(bool(x["gaps"]) for x in output)+len(scan["gaps"])))


def format_report(data):
    c = data["counts"]
    out = ["外部ライブラリの静的な確認　" + data["base"][:9] + " → " + data["head"][:9],
           "参照 {imports}件、版と型宣言を取得 {resolved}件、出力と設定の対応 {links}件、"
           "関連する説明 {notes}件、未確認 {incomplete}件".format(**c),
           "型宣言からの手掛かりです。既定値の実際の動作と互換性は未検証です。"]
    for i, r in enumerate(data["uses"], 1):
        location = f"{r['file']}:{r['at']}"
        version = "　" + r["version"] if "version" in r else ""
        if r.get("types"):
            version += "（型宣言 {name} {version}）".format(**r["types"])
        out.append(f"\nL{i}　{SIDE[r['side']]}　{r['spec']}{version}　{location}")
        for item in r["links"]:
            mode = {"specified":"指定あり", "omitted":"明示指定なし", "unknown":"指定の有無は不明"}[item["status"]]
            out.extend([
                f"  {item['api']}（{item['call']}行）→ {item['output']}（{item['read']}行）"
                f"　関連設定 {item['option']} は{mode}。宣言上の既定値 {item['default'] or '不明'}",
                f"  定義　{item['signature']}、{item['field']}、{item['definition']}",
            ])
        for note in r["notes"]:
            out.extend([f"  {note['term']} に関する設定候補（このファイルで直接参照なし）　{note['enum']}.{note['name']}　{note['ref']}",
                        "  型宣言の抜粋　" + note["note"]])
        out.extend("  未確認　" + g for g in r["gaps"])
        if not (r["notes"] or r["links"] or r["gaps"]):
            out.append("  対象の明示的な対応は抽出されませんでした。")
    out.extend("未確認　" + g for g in data["gaps"])
    if data["skipped"]:
        out.append("対象外のテスト・宣言　" + "、".join(data["skipped"]))
    return "\n".join(out)
