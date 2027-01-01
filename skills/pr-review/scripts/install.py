#!/usr/bin/env python3
"""Install pinned local dependencies and link one checkout to selected clients."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap

SKILL = Path(__file__).resolve().parents[1]
CLI = SKILL / "scripts/pr-review"
NPM = "https://registry.npmjs.org/"
PYPI = "https://pypi.org/simple"


def pins(files):
    """Only consider the skill's own registry lock and hash-pinned Lark wheel."""
    direct = json.loads(files["package.json"])["dependencies"]
    packages = json.loads(files["package-lock.json"])["packages"]
    if (packages.pop("")["dependencies"] != direct or
            any(packages.get("node_modules/" + name, {}).get("version") != pin
                for name, pin in direct.items())):
        raise ValueError("package.json と package-lock.json の依存が一致しません。")
    for path, package in packages.items():
        name = path.split("node_modules/")[-1]
        version = package.get("version", "")
        tarball = f"{NPM}{name}/-/{name.split('/')[-1]}-{version}.tgz"
        if not (re.fullmatch(r"(?:node_modules/(?:@[\w.-]+/)?[\w-][\w.-]*/?)+", path)
                and re.fullmatch(r"\d+\.\d+\.\d+", version)
                and package.get("resolved") == tarball
                and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", package.get("integrity", ""))):
            raise ValueError("npm の固定版・取得元・ハッシュを確認してください。")
    requirements = files["requirements.txt"].replace("\\\n", " ").strip()
    pin = re.fullmatch(r"lark==(\d+(?:\.\d+)+)(?:\s+--hash=sha256:[\da-f]{64})+", requirements)
    if not pin:
        raise ValueError("requirements.txt の Lark の固定版・ハッシュを確認してください。")
    return packages, pin[1]


def current_node(packages):
    for path, package in packages.items():
        manifest = SKILL / path / "package.json"
        if not manifest.exists() and package.get("optional"):
            continue
        try:
            if json.loads(manifest.read_text()).get("version") != package["version"]:
                return False
        except (OSError, ValueError):
            return False
    return True


def python_command(stage, allow_download):
    flags = ["--no-deps", "--only-binary=:all:", "--require-hashes", "--target", str(stage / "python"),
             "--index-url", PYPI, "-r", "requirements.txt"]
    # pip --no-index still follows links in HTML. Expose only local wheel files.
    wheels = stage / "wheels"
    for wheel in (SKILL / ".deps/wheels").glob("lark-*.whl"):
        if not wheel.is_symlink() and wheel.is_file():
            wheels.mkdir(exist_ok=True)
            shutil.copyfile(wheel, wheels / wheel.name)
    if wheels.exists():
        flags.extend(["--find-links", str(wheels)])
    if shutil.which("uv"):
        cmd = ["uv", "--no-config", "--no-python-downloads", "pip", "install", "--python", sys.executable]
        if not allow_download:
            cmd.append("--offline")
            # Cached registry metadata may point at a missing download even
            # when the exact pinned wheel is supplied via --find-links.
            if wheels.exists():
                cmd.append("--no-index")
    else:
        cmd = [sys.executable, "-m", "pip", "--isolated", "install", "--disable-pip-version-check", "--no-input"]
        if not allow_download:
            cmd.append("--no-index")
    return cmd + flags


def verify():
    try:
        subprocess.run([CLI, "verify"], check=True, cwd=SKILL)
    except subprocess.CalledProcessError as exc:
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), "--deps-only"])
        raise ValueError(f"点検に失敗しました。依存関係が不足している場合は {command} で再導入できます。") from exc


def deps(allow_download=False):
    """Prepare both groups before replacing either. Roll back a failed verification."""
    node = SKILL / "node_modules"
    python = SKILL / ".deps/python"
    for path in (node, python.parent, python, python.parent / "wheels"):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"依存先が通常のディレクトリではありません。{path}")
    files = {name: (SKILL / name).read_text()
             for name in ("package.json", "package-lock.json", "requirements.txt")}
    packages, lark = pins(files)
    need_node = not current_node(packages)
    need_python = not ((python / "lark/__init__.py").is_file()
                       and (python / f"lark-{lark}.dist-info").is_dir())
    if not need_node and not need_python:
        try:
            return verify()
        except ValueError:
            # Matching manifests alone cannot detect missing or corrupt runtime files.
            need_node = need_python = True

    python.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=python.parent) as tmp, ExitStack() as undo:
        stage = Path(tmp)
        # Inherit cache locations but no package-manager settings from the caller.
        env = {k: v for k, v in os.environ.items() if k in (
            "HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "MISE_DATA_DIR", "XDG_CACHE_HOME",
            "npm_config_cache", "NPM_CONFIG_CACHE", "UV_CACHE_DIR",
        )}
        env.update(npm_config_userconfig=str(stage / "empty"), npm_config_globalconfig=os.devnull,
                   npm_config_update_notifier="false", PIP_CONFIG_FILE=os.devnull, NETRC=os.devnull,
                   MISE_AUTO_INSTALL="0", MISE_OFFLINE="1")
        jobs = {}
        print("今回のみダウンロードを許可した依存" if allow_download else "ローカルで導入を試す依存", file=sys.stderr)
        if need_node:
            for name in ("package.json", "package-lock.json"):
                (stage / name).write_text(files[name])
            names = [f"{path.split('node_modules/')[-1]}@{package['version']}"
                     for path, package in packages.items()]
            print(f"npm  {NPM}", file=sys.stderr)
            print(textwrap.fill("  ".join(names), 100, break_on_hyphens=False), file=sys.stderr)
            jobs[node] = ["npm", "ci", "--prefix", tmp, "--workspaces=false", "--registry", NPM,
                          "--ignore-scripts", "--no-audit", "--no-fund"]
            if not allow_download:
                jobs[node].append("--offline")
        if need_python:
            (stage / "requirements.txt").write_text(files["requirements.txt"])
            print(f"  lark=={lark}  {PYPI}  https://files.pythonhosted.org/", file=sys.stderr)
            jobs[python] = python_command(stage, allow_download)
        for cmd in jobs.values():
            try:
                subprocess.run(cmd, cwd=stage, check=True, env=env)
            except subprocess.CalledProcessError as exc:
                if allow_download:
                    raise
                raise ValueError("オフラインで導入できませんでした。上記の名前・固定版・取得元を伝え、"
                                 "利用者が明示的に了承した場合だけ --allow-download を付けて再実行してください。") from exc
        for dest in jobs:
            new = stage / dest.name
            if dest.exists():
                old = dest.rename(stage / ("old-" + dest.name))
                undo.callback(old.rename, dest)
            new.rename(dest)
            undo.callback(dest.rename, new)
        verify()
        undo.pop_all()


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
    p = argparse.ArgumentParser(description="pr-review の依存関係をローカルで導入してリンクを作ります。",
                                allow_abbrev=False)
    p.add_argument("--codex", action="store_true", help="Codex 用に登録")
    p.add_argument("--claude", action="store_true", help="Claude Code 用に登録")
    p.add_argument("--deps-only", action="store_true", help="登録を変えず、不足する依存を導入して点検")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="導入済みのライブラリを点検しリンクだけ作成")
    mode.add_argument("--allow-download", action="store_true", help="事前に了承を得た固定依存を今回だけ取得可能にする")
    p.add_argument("--replace", action="store_true", help="既存のリンクや旧版スキルを退避して移行")
    a = p.parse_args()
    clients = [c for c in ("codex", "claude") if getattr(a, c)]
    if a.deps_only == bool(clients) or (a.deps_only and (a.offline or a.replace)):
        p.error("--codex または --claude を指定してください。依存だけ入れる場合は --deps-only を使います。")
    if sys.version_info < (3, 10):
        p.error("Python 3.10 以上が必要です。")
    home = Path.home()
    todo = plan(home, clients, a.replace) if clients else []
    if a.offline:
        verify()
    else:
        deps(a.allow_download)
    if clients:
        connect(home, todo)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"導入を中止しました。{exc}")
