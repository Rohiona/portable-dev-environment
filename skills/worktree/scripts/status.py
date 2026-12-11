"""リポジトリのワークツリーとローカルのブランチの状態を一覧にする（読むだけ）。

使い方: python3 status.py <リポジトリのパス>
"""
import os
import subprocess
import sys

REPO = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
BASE = os.path.expanduser("~/Projects/.worktrees")


def git(*args, cwd=REPO):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True).stdout


name = os.path.basename(git("rev-parse", "--show-toplevel").strip())
remotes = git("for-each-ref", "--format=%(objectname)", "refs/remotes").split()


def unique_count(rev):
    if not rev or set(rev) == {"0"}:
        return "?"
    return git("rev-list", "--count", rev, "--not", *remotes).strip() or "?"


print("# ワークツリー")
print("場所\tパス\tブランチ\t未コミット\tリモートにないコミット")
worktree_branches = set()
entry = {}
for line in git("worktree", "list", "--porcelain").splitlines() + [""]:
    if line.startswith("worktree "):
        entry = {"path": line.split(" ", 1)[1]}
    elif line.startswith("HEAD "):
        entry["head"] = line.split(" ", 1)[1]
    elif line.startswith("branch "):
        entry["branch"] = line.split(" ", 1)[1].removeprefix("refs/heads/")
        worktree_branches.add(entry["branch"])
    elif line.startswith("prunable"):
        entry["prunable"] = True
    elif line == "" and entry:
        path = entry["path"]
        if os.path.realpath(path) == os.path.realpath(REPO):
            place = "本体"
        elif "/.claude/worktrees/" in path:
            place = "アプリ（要配置し直し）"
        elif path.startswith(os.path.join(BASE, name) + "/"):
            rel = path[len(os.path.join(BASE, name)) + 1:]
            branch = entry.get("branch")
            if branch and rel == branch:
                place = "決まりどおり"
            elif branch and branch.startswith("claude/") and rel.split("/")[-1] == branch.split("/")[-1]:
                place = "アプリ（要配置し直し）"
            elif not branch and rel.startswith("detached/"):
                place = "決まりどおり"
            else:
                place = "名前がブランチと違う"
        else:
            place = "決まりの外"
        if entry.get("prunable"):
            dirty = "フォルダなし"
        else:
            dirty = str(len([l for l in git("status", "--porcelain", cwd=path).splitlines() if l.strip()]))
        print(f"{place}\t{path}\t{entry.get('branch', '(detached)')}\t{dirty}\t{unique_count(entry.get('head'))}")
        entry = {}

print()
print("# ローカルのブランチ")
print("ブランチ\tワークツリーで使用\tリモートにないコミット\t最終コミット")
for b in git("for-each-ref", "--format=%(refname:short)", "refs/heads").split():
    used = "使用中" if b in worktree_branches else ""
    date = git("log", "-1", "--format=%cs %s", b).strip()
    print(f"{b}\t{used}\t{unique_count(b)}\t{date}")
