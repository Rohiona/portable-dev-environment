#!/usr/bin/env python3
"""PreToolUse(Bash) フック：git worktree add / move の作り先を決まりの場所にそろえる。

決まり（~/.claude/skills/worktree/SKILL.md）：
  ~/Projects/.worktrees/<リポジトリ名>/<ブランチ名そのまま>
  ブランチを持たない（detached）ものは ~/Projects/.worktrees/<リポジトリ名>/detached/<目的>

作り先が決まりと違えば、正しいパスを示して止める。読み取れないコマンドは止めない。
"""
import json
import os
import re
import shlex
import subprocess
import sys

BASE = os.path.expanduser("~/Projects/.worktrees")
ADD_OPTS_WITH_VALUE = {"-b", "-B", "--orphan", "--reason"}


def git(cwd, *args):
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_name(cwd):
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return ""
    common = common.rstrip("/")
    root = os.path.dirname(common) if os.path.basename(common) == ".git" else common
    return os.path.basename(root)


def is_branch(cwd, name):
    for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
        if subprocess.run(["git", "-C", cwd, "show-ref", "--verify", "--quiet", ref]).returncode == 0:
            return True
    return False


def resolve(cwd, path):
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return os.path.normpath(path)


def check(tokens, cwd):
    """1つの git コマンドを調べ、問題があれば理由の文字列を返す。"""
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        if tokens[i] == "-C" and i + 1 < len(tokens):
            cwd = resolve(cwd, tokens[i + 1])
            i += 2
        elif tokens[i] in ("-c", "--git-dir", "--work-tree") and i + 1 < len(tokens):
            i += 2
        else:
            i += 1
    if tokens[i:i + 1] != ["worktree"] or len(tokens) <= i + 1:
        return None
    sub, rest = tokens[i + 1], tokens[i + 2:]
    name = repo_name(cwd)
    if not name:
        return None

    if sub == "add":
        branch, detached, positional = None, False, []
        j = 0
        while j < len(rest):
            t = rest[j]
            if t in ADD_OPTS_WITH_VALUE and j + 1 < len(rest):
                if t in ("-b", "-B", "--orphan"):
                    branch = rest[j + 1]
                j += 2
                continue
            if t == "--detach":
                detached = True
            elif not t.startswith("-"):
                positional.append(t)
            j += 1
        if not positional:
            return None
        path = resolve(cwd, positional[0])
        commitish = positional[1] if len(positional) > 1 else None
        if branch is None and not detached:
            if commitish is None:
                branch = os.path.basename(path)
            elif is_branch(cwd, commitish):
                branch = commitish
            else:
                detached = True
    elif sub == "move":
        if len(rest) < 2:
            return None
        src = resolve(cwd, rest[-2])
        path = resolve(cwd, rest[-1])
        head = git(src, "rev-parse", "--abbrev-ref", "HEAD")
        branch = None if head in ("", "HEAD") else head
        detached = branch is None
    else:
        return None

    root = os.path.join(BASE, name)
    if detached:
        if path.startswith(os.path.join(root, "detached") + "/"):
            return None
        expected = os.path.join(root, "detached", "<目的>")
    else:
        expected = os.path.join(root, branch)
        if path == expected:
            return None
    return (
        f"ワークツリーの作り先が決まりと違います。\n"
        f"  指定: {path}\n"
        f"  決まり: {expected}\n"
        f"ワークツリーは ~/Projects/.worktrees/<リポジトリ名>/<ブランチ名そのまま> に作ります"
        f"（ブランチを持たないものは detached/<目的>）。~/.claude/skills/worktree/SKILL.md を読んで、パスを直してください。"
    )


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if data.get("tool_name") != "Bash":
        return 0
    command = (data.get("tool_input") or {}).get("command", "")
    if "worktree" not in command:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    for part in re.split(r"&&|\|\||;|\||\n", command):
        try:
            tokens = shlex.split(part)
        except ValueError:
            continue
        # cd で移動してから実行する形にも対応する
        if tokens[:1] == ["cd"] and len(tokens) > 1:
            cwd = resolve(cwd, tokens[1])
            continue
        if tokens[:1] != ["git"]:
            continue
        try:
            reason = check(tokens, cwd)
        except Exception:
            reason = None
        if reason:
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }, ensure_ascii=False))
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
