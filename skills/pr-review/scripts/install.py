#!/usr/bin/env python3
"""Install pinned local dependencies and link one checkout to selected clients."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

SKILL = Path(__file__).resolve().parents[1]
CLI = SKILL / "scripts/pr-review"


def deps():
    """Keep dependencies local, verify hashes, run no package lifecycle scripts."""
    for path in (SKILL / "node_modules", SKILL / ".deps", SKILL / ".deps/python"):
        if path.is_symlink():
            raise ValueError(f"依存先がリンクになっています。{path}")
    with tempfile.TemporaryDirectory(prefix="review-install-") as tmp:
        # An enclosing npm workspace or the caller's npm script must not redirect ci.
        ignore = {
            "node_options", "node_path", "npm_config_global", "npm_config_prefix",
            "npm_config_workspace", "npm_config_userconfig", "npm_config_globalconfig",
        }
        env = {k: v for k, v in os.environ.items() if k.lower() not in ignore}
        env.update(npm_config_userconfig=os.path.join(tmp, "empty"),
                   npm_config_globalconfig=os.devnull, npm_config_update_notifier="false")
        subprocess.run(
            ["npm", "ci", "--prefix", str(SKILL), "--workspaces=false",
             "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=SKILL, check=True, env=env,
        )
    flags = ["--no-deps", "--only-binary=:all:", "--require-hashes", "--target",
             str(SKILL / ".deps/python"), "--upgrade", "-r", "requirements.txt"]
    if shutil.which("uv"):
        cmd = ["uv", "--no-config", "pip", "install", "--python", sys.executable]
    else:
        cmd = [sys.executable, "-m", "pip", "--isolated", "install", "--disable-pip-version-check"]
    subprocess.run(cmd + flags, cwd=SKILL, check=True)


def plan(home, clients, replace):
    # Preserve an existing skill directory. Managed environments may permit
    # updating files inside it without allowing the directory itself to move.
    destinations = [(home / ".local/bin/pr-review", CLI)]
    for client in clients:
        link = home / f".{client}/skills/pr-review"
        if link.is_symlink() or not link.is_dir():
            destinations.append((link, SKILL))
            continue
        children = ("SKILL.md", "references", "agents", "scripts")
        marker = link / "SKILL.md"
        if (not {p.name for p in link.iterdir()}.issubset(children) or
                any((link / c).exists() and not (link / c).is_symlink() for c in children[1:]) or
                not (marker.is_symlink() or (marker.is_file() and
                     "name: pr-review" in marker.read_text().splitlines()[:6]))):
            raise ValueError(f"導入先が異なる内容です。{link}")
        destinations.extend((link / c, SKILL / c) for c in children)
    todo = []
    for link, target in destinations:
        if link.is_symlink() and link.resolve() == target:
            continue
        exists = link.is_symlink() or link.exists()
        if exists and not replace:
            raise ValueError(f"{link} は使用中です。内容を確認し、移行時のみ --replace を付けてください。")
        if exists and not link.is_symlink() and target != SKILL / "SKILL.md":
            raise ValueError(f"既存のファイルは変更しません。{link}")
        todo.append((link, target, exists))
    return todo


def connect(home, todo):
    if not todo:
        print("リンクはすでに最新です。")
        return
    backup = None
    undo = []
    try:
        for link, target, exists in todo:
            link.parent.mkdir(parents=True, exist_ok=True)
            prev = None
            if exists:
                if backup is None:
                    base = home / ".local/share/pr-review/backups"
                    base.mkdir(mode=0o700, parents=True, exist_ok=True)
                    prefix = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-")
                    backup = Path(tempfile.mkdtemp(prefix=prefix, dir=base))
                    print(f"移行前の保存先　{backup}")
                prev = backup / link.relative_to(home)
                prev.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                link.rename(prev)
            undo.append((link, target, prev))
            link.symlink_to(target, target_is_directory=target.is_dir())
            print(f"{link} → {target}")
    except BaseException:
        for link, target, prev in reversed(undo):
            if link.is_symlink() and link.readlink() == target:
                link.unlink()
            if prev is not None and not (link.is_symlink() or link.exists()):
                prev.rename(link)
        raise


def main():
    p = argparse.ArgumentParser(description="pr-review の依存関係を導入してリンクを作ります。")
    p.add_argument("--codex", action="store_true", help="Codex 用に登録")
    p.add_argument("--claude", action="store_true", help="Claude Code 用に登録")
    p.add_argument("--deps-only", action="store_true", help="登録を変えず、固定した依存を再導入して点検")
    p.add_argument("--offline", action="store_true", help="導入済みのライブラリを点検しリンクだけ作成")
    p.add_argument("--replace", action="store_true", help="既存のリンクや旧版スキルを退避して移行")
    a = p.parse_args()
    clients = [c for c in ("codex", "claude") if getattr(a, c)]
    if a.deps_only == bool(clients) or (a.deps_only and (a.offline or a.replace)):
        p.error("--codex または --claude を指定してください。依存だけ入れる場合は --deps-only を使います。")
    if sys.version_info < (3, 10):
        p.error("Python 3.10 以上が必要です。")
    home = Path.home()
    todo = plan(home, clients, a.replace) if clients else []
    if not a.offline:
        deps()
    try:
        subprocess.run([CLI, "verify"], check=True, cwd=SKILL)
    except subprocess.CalledProcessError as exc:
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), "--deps-only"])
        raise ValueError(f"点検に失敗しました。依存関係が不足している場合は {command} で再導入できます。") from exc
    if clients:
        connect(home, todo)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"導入を中止しました。{exc}")
