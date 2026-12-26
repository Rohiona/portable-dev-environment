"""Check only the local tool and its dependencies, without external services."""

import shutil
import sys

from .core import ROOT, RUNS, Problem, board, load, node_env, require, run_child


def verify():
    home = ROOT.parent
    package = load(home / "package.json")
    require((home / "references/submit.md").is_file(), "提出書式が見つかりません。")
    require((home / "node_modules/typescript/lib/typescript.js").is_file(), "TypeScript を導入してください。")
    require((home / ".deps/python/lark/__init__.py").is_file(), "Lark を導入してください。")
    require(shutil.which("node"), "Node.js が見つかりません。")
    version = run_child(
        ["node", "-e",
         "const ts=require('typescript'); if(+process.versions.node.split('.')[0]<20) process.exit(1); "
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
    return f"Python {sys.version.split()[0]}、TypeScript {version}、HCL (Lark {lark_version}) と提出書式を確認しました。"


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
