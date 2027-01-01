"""Check only the local tool and its dependencies, without external services."""

import shutil
import sys

from .core import ROOT, RUNS, Problem, board, load, node_env, require, run_child


def verify():
    home = ROOT.parent
    package = load(home / "package.json")
    for doc in ("jsx-index", "axes", "submit", "verification", "regression", "structure", "screen", "usage", "trials"):
        require((home / f"references/{doc}.md").is_file(), "提出または検証の書式が見つかりません。")
    for name, expected in package["dependencies"].items():
        manifest = home / "node_modules" / name / "package.json"
        require(manifest.is_file() and load(manifest).get("version") == expected,
                f"{name} の版が違うか未導入です。scripts/install.py --deps-only で準備してください。")
    for name in ("esbuild.wasm", "bin/esbuild", "lib/main.js"):
        require((home / "node_modules/esbuild-wasm" / name).is_file(),
                "esbuild-wasm が不完全です。scripts/install.py --deps-only で準備してください。")
    require((home / ".deps/python/lark/__init__.py").is_file(), "Lark を導入してください。")
    require(shutil.which("node"), "Node.js が見つかりません。")
    version = run_child(
        ["node", "-e",
         "const ts=require('typescript'); if(+process.versions.node.split('.')[0]<20) process.exit(1); "
         "if(require('yaml').parse('check: 1').check!==1)process.exit(1); "
         "ts.createSourceFile('sample.ts','export const n = 1',ts.ScriptTarget.Latest); "
         "process.stdout.write(ts.version)"],
        cwd=ROOT, env=node_env(),
    ).decode()
    require(version == package["dependencies"]["typescript"], "TypeScript の版が異なります。")
    try:
        from .tf_hcl import read_blocks
        from lark import __version__ as lark_version
    except ImportError as exc:
        raise Problem("Lark が見つかりません。依存関係を再導入してください。") from exc
    pin = (home / "requirements.txt").read_text().split()[0]
    require(f"lark=={lark_version}" == pin, "Lark の版が異なります。")
    blocks = read_blocks("sample.tf", "locals { number = 1 }")
    require(blocks and blocks[0].kind == "locals", "HCL を解析できません。")
    from .evidence import runner
    sample = runner("probe.cjs", dict(files={"a.ts": "export const f = (v:number) => v + 1"},
                                     entry="a.ts", symbol="f", cases=[{"args": [1]}]))
    require(sample["results"][0]["value"] == 2, "検証用のWASMを起動できません。")
    test = runner("compare-functions.cjs", dict(
        files={"a.ts":"const f = (n:number) => n + 1", "b.ts":"function g(n:number){return n + 2}"},
        left={"file":"a.ts","name":"f","from":1,"to":1},
        right={"file":"b.ts","name":"g","from":1,"to":1}, cases=[{"args":[1]}]))
    require([test[k][0]["value"] for k in ("left","right")]==[2,3],
            "重複候補の比較処理を起動できません。")
    screen = runner("ui-probe.cjs", dict(
        reactVersion=package["dependencies"]["react"],
        files={"example.tsx":'export default function App(){const [n,set]=React.useState(0);return <button onClick={()=>set(n+1)}>{n}</button>}'},
        entry="example.tsx",cases=[dict(args=[dict(steps=[dict(op="click",selector="button")])])]))
    require([frame["text"] for frame in screen["results"][0]["frames"]]==["0","1"],
            "React と jsdom の操作確認に失敗しました。")
    return (f"Python {sys.version.split()[0]}、TypeScript {version}、HCL (Lark {lark_version})、"
            "YAML 解析、QuickJSでの隔離実行・関数の比較、React と jsdom の画面操作、esbuild-wasm の版と提出書式を確認しました。")


def doctor():
    from .prepare import all_runs

    problems = []
    info = [verify()]
    for command in ("git", "node", "rg", "gh"):
        found = shutil.which(command)
        info.append(f"{command}　" + (found or "なし"))
        if not found and command != "gh":
            problems.append(command)
    info.append(f"保存先　{RUNS}")
    for r, _ in all_runs():
        for p in [*r.glob("*.jsonl"), *r.glob("review/*.jsonl"), *r.glob("review/*/out.jsonl")]:
            _, bad = board.jl(str(p))
            if bad:
                problems.append(f"{p.relative_to(RUNS)} に不完全な行が{bad}件")
    require(not problems, "\n".join(info + problems))
    return "\n".join(info + ["確認完了。通信やモデルの起動はしていません。"])
