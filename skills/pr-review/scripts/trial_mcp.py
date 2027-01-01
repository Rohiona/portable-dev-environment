"""One prepared review, one local MCP tool. Run with Python -I -B."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from prreview.core import Problem, node_env, run_dir

PAGE = {"--page": r"[1-9][0-9]{0,6}"}
PAGED = {**PAGE, "--budget": r"[0-9]{4,5}"}
ITEM = r"chat-[1-9][0-9]*"
JEST_ENV = "PR_REVIEW_JEST_REPO"
OPTIONS = {
    "brief": PAGED, "context": PAGE, "related": {**PAGED, "--index": None},
    "batch": {**PAGED, "--reuse": r"[a-f0-9]{24}"},
    "submit": {"--finish": None}, "amend": {"--reason": r".{1,300}"},
    "probe": {"--replay": None}, "ui-preview": {"--full": None, "--item": ITEM},
}
ACTIONS = {
    "manual": "verification|screen|structure|submit|regression",
    "brief": "", "batch": "", "format": "", "status": "", "submit": "", "finish": "",
    "ui-preview": "", "probe": ITEM, "tests": ITEM, "evidence": f"({ITEM})?", "compare-dry": r"D[1-9][0-9]*",
    "related": r"(P[1-9][0-9]*)?", "budget": r"(start|status|end)?",
    "inspect": rf"{ITEM}|(?:T|問い)[1-9][0-9]*", "amend": rf"{ITEM}|(?:T|問い)[1-9][0-9]*",
    "context": r"(overview|guide|inventory|builds|ci|architecture|dry|index|references|[IRV][0-9]+|graph|contracts|extract|views|ledger|E[1-9][0-9]*|impact|G[0-9]+|slices|S[1-9][0-9]*|questions|claims|units|P[1-9][0-9]*)?",
    "read": r"[^:\\]+:[1-9][0-9]*(?:-[1-9][0-9]*)?",
}
TOOL = {
    "name": "review",
    "description": "準備済みの1回だけを扱う。args はレビュー ID の後の引数。JSON の入力は payload に渡す。"
                   "manual の引数は verification、regression、screen、structure、submit のいずれか1つ。"
                   "予算の操作は start、status、end のみ。続行確認が出たら作業を止める。",
    "inputSchema": {
        "type": "object", "required": ["action"], "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": sorted(ACTIONS)},
            "args": {"type": "array", "items": {"type": "string"}},
            "payload": {"type": "object", "additionalProperties": True},
        },
    },
}


def valid(args, obj):
    """Reject option abbreviations, help, extra positionals and unexpected JSON."""
    action = obj.get("action")
    if (not isinstance(action, str) or action not in ACTIONS
            or obj.keys() - {"action", "args", "payload"}
            or not isinstance(args, list) or len(args) > 32
            or not all(isinstance(s, str) and 0 < len(s) <= 600
                       and s.replace("　"," ").isprintable() for s in args)):
        return False
    positional, seen = [], set()
    options = OPTIONS.get(action, {})
    tokens = iter(args)
    for arg in tokens:
        if not arg.startswith("-"):
            positional.append(arg)
            continue
        if arg not in options or arg in seen:
            return False
        seen.add(arg)
        if pattern := options[arg]:
            value = next(tokens, "")
            if value.startswith("-") or not re.fullmatch(pattern, value):
                return False
    if action == "read":
        if not positional or any(s.startswith("/") or ".." in s.split("/") for s in positional):
            return False
    elif len(positional) > 1:
        return False
    if not all(re.fullmatch(ACTIONS[action], x) for x in positional or [""]):
        return False
    if action == "amend" and "--reason" not in seen:
        return False
    needs_json = (action in ("submit", "amend", "compare-dry", "ui-preview")
                  or action == "probe" and "--replay" not in seen
                  or action == "batch" and "--reuse" not in seen)
    return isinstance(obj.get("payload"), dict) if needs_json else "payload" not in obj


def content(text, failed=False):
    return {"content": [{"type": "text", "text": text}], "isError": failed}


def stopped(run):
    path = run / "budget.json"
    if not path.exists():
        return False
    state = json.loads(path.read_bytes())
    return state["paused"] or state["elapsed"] >= state["limit"]


def invoke(run, obj):
    args = obj.get("args", [])
    if not valid(args, obj):
        return content("この操作はできません。操作名・引数・JSON 入力を確認してください。", True)
    if stopped(run):
        return content("検証停止中。本人の回答を待ち、ここで終了してください。", True)
    action = obj["action"]
    if action == "manual":
        topic = args[0]
        if topic == "submit" and (run / "input/plan.json").is_file():
            plan = json.loads((run / "input/plan.json").read_bytes())
            if "extraction" in plan:
                from prreview import bundle
                return content(bundle.format_text(plan))
        path = ROOT.parent / "references" / (topic + ".md")
        if path.resolve() != path or not path.is_file():
            return content("手順書を読み込めません。", True)
        return content(path.read_text(encoding="utf-8"))
    argv = [sys.executable, "-I", "-B", str(ROOT / "pr-review"), action]
    if action != "format" or (run / "input/plan.json").is_file():
        argv.append(run.name)
    # The model cannot choose a path. Scope one host-provided binding to verification.
    repo = os.environ.get(JEST_ENV) if action in ("probe", "ui-preview") else None
    if repo:
        if not os.path.isabs(repo):
            return content("Jest の実行先を確認してください。", True)
        argv.extend([*args, "--jest-repo", repo])
    else:
        argv.extend(args)
    data = json.dumps(obj["payload"], ensure_ascii=False, allow_nan=False) if "payload" in obj else ""
    try:
        proc = subprocess.run(
            argv, input=data, capture_output=True, encoding="utf-8", timeout=180 if repo else 120,
            env=node_env(PR_REVIEW_RUNS=str(run.parent), PR_REVIEW_GRAPH_PYTHON=os.environ.get("PR_REVIEW_GRAPH_PYTHON", sys.executable)),
        )
    except subprocess.TimeoutExpired:
        return content("操作が時間切れになりました。完了状態を確認してください。", True)
    if proc.returncode not in (0, 2):
        return content("操作が異常終了しました。", True)
    # The local CLI uses stderr for progress and approval even on exit 0.
    text = "\n".join(s.rstrip() for s in (proc.stdout, proc.stderr) if s)
    if repo:
        text = text.replace(repo, "[Jest の実行先]")
    if stopped(run):
        return content(text + "\n本人の回答を待ち、ここで終了してください。", True)
    return content(text, proc.returncode != 0)


def reply(run, msg):
    method, params = msg["method"], msg.get("params", {})
    if method == "initialize":
        return dict(protocolVersion=params["protocolVersion"], capabilities={"tools": {}},
                    serverInfo={"name": "localreview", "version": "1.0.0"})
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call" and params.get("name") == "review":
        return invoke(run, params["arguments"])
    raise ValueError


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def main():
    os.umask(0o077)
    if len(sys.argv) != 2 or not os.path.isabs(os.environ.get("PR_REVIEW_RUNS", "")):
        return 2
    try:
        run = run_dir(sys.argv[1])
    except Problem:
        return 2
    for line in sys.stdin.buffer:
        response = {"jsonrpc": "2.0", "id": None}
        try:
            msg = json.loads(line, object_pairs_hook=unique)
            if not isinstance(msg, dict):
                raise ValueError
            if "id" not in msg:
                continue
            if type(msg["id"]) not in (int,str):
                raise ValueError
            response["id"] = msg["id"]
            response["result"] = reply(run, msg)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
            response["error"] = {"code": -32602, "message": "Invalid request"}
        print(json.dumps(response, allow_nan=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
