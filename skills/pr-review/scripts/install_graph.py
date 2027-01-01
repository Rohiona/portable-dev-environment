#!/usr/bin/env python3
"""Install the optional Ladybug wheel without changing pr-review's base runtime."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SKILL = Path(__file__).resolve().parents[1]
VERSION = "0.24.1"
PIN = f"ladybug=={VERSION}"
PYPI = "https://pypi.org/simple"
LOCK = "requirements-graph.txt"


def requirements():
    # Accept one pinned distribution only. Never forward pip options from a lock.
    lock = SKILL / LOCK
    if lock.is_symlink() or not lock.is_file():
        raise ValueError(f"{LOCK} が通常のファイルではありません。")
    content = lock.read_text(encoding="utf-8")
    if not re.fullmatch(re.escape(PIN) + r"(?:\s+--hash=sha256:[0-9a-f]{64})+",
                        content.replace("\\\n", " ").strip()):
        raise ValueError(f"{LOCK} の {PIN} とハッシュを確認してください。")
    return content


def command(stage, allow_download):
    flags = ["--no-deps", "--only-binary=:all:", "--require-hashes",
             "--target", str(stage / "graph-python"), "--index-url", PYPI, "-r", LOCK]
    # --no-index still follows HTML links. Offer only regular wheel files.
    wheels = stage / "wheels"
    for wheel in (SKILL / ".deps/wheels").glob(f"ladybug-{VERSION}-*.whl"):
        if (not wheel.is_symlink() and wheel.is_file()
                and re.fullmatch(r"[a-zA-Z0-9_.-]+", wheel.name)):
            wheels.mkdir(exist_ok=True)
            shutil.copyfile(wheel, wheels / wheel.name)
    if wheels.exists():
        flags.extend(["--find-links", str(wheels)])
    if shutil.which("uv"):
        cmd = ["uv", "--no-config", "--no-python-downloads", "pip", "install", "--python", sys.executable]
        if not allow_download:
            cmd.append("--offline")
            # Prefer explicitly supplied wheels over incomplete registry caches.
            if wheels.exists():
                cmd.append("--no-index")
    else:
        cmd = [sys.executable, "-I", "-B", "-m", "pip", "--isolated", "install",
               "--disable-pip-version-check", "--no-input"]
        if not allow_download:
            cmd.append("--no-index")
    return cmd + flags


def verify(target, env):
    # Do not accept a global installation, user site or PYTHONPATH as a substitute.
    check = """
from importlib.metadata import version
from pathlib import Path
import sys
target = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(target))
if version("ladybug") != sys.argv[2]:
    sys.exit("Ladybug の版が一致しません。")
import ladybug
if not Path(ladybug.__file__).resolve().is_relative_to(target):
    sys.exit("Ladybug の読込先が異なります。")
if ladybug.__version__ != sys.argv[2]:
    sys.exit("Ladybug のネイティブライブラリの版が一致しません。")
"""
    openssl = target.parent / "openssl3"
    if sys.platform == "darwin" and all((openssl / name).is_file()
                                        for name in ("libssl.3.dylib", "libcrypto.3.dylib")):
        env = dict(env, DYLD_LIBRARY_PATH=str(openssl))
    try:
        subprocess.run([sys.executable, "-I", "-B", "-S", "-c", check, str(target), VERSION],
                       cwd=SKILL, check=True, env=env)
    except subprocess.CalledProcessError as exc:
        raise ValueError("Ladybug の点検に失敗しました。Python の版と OpenSSL 3 を確認してください。") from exc


def install(allow_download=False):
    deps = SKILL / ".deps"
    target = deps / "graph-python"
    for path in (deps, target, deps / "wheels", deps / "openssl3"):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f"依存先が通常のディレクトリではありません。{path}")
    content = requirements()
    env = {k: v for k, v in os.environ.items() if k in (
        "HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "MISE_DATA_DIR", "XDG_CACHE_HOME", "UV_CACHE_DIR",
    )}
    env.update(PIP_CONFIG_FILE=os.devnull, NETRC=os.devnull, MISE_AUTO_INSTALL="0", MISE_OFFLINE="1")
    if (target / "ladybug/__init__.py").is_file() and (target / f"ladybug-{VERSION}.dist-info").is_dir():
        try:
            return verify(target, env)
        except ValueError:
            pass  # Retry from a pinned wheel if the installed runtime is broken.

    deps.mkdir(exist_ok=True)
    # First install copies into place. Keep temporary folders off managed checkouts.
    # A replacement renames the previous directory and must stay on its volume.
    staging_parent = deps if target.exists() else None
    with tempfile.TemporaryDirectory(prefix="install-graph-", dir=staging_parent) as tmp, ExitStack() as undo:
        stage = Path(tmp)
        (stage / LOCK).write_text(content, encoding="utf-8")
        mode = "今回のみダウンロードを許可" if allow_download else "オフラインで導入"
        print(f"{mode}　{PIN}  {PYPI}  https://files.pythonhosted.org/", file=sys.stderr)
        try:
            subprocess.run(command(stage, allow_download), cwd=stage, check=True, env=env)
        except subprocess.CalledProcessError as exc:
            if allow_download:
                raise
            raise ValueError("オフラインで導入できませんでした。対応する wheel を .deps/wheels/ に置くか、"
                             "本人が了承した場合だけ --allow-download を付けてください。") from exc
        new = stage / target.name
        if target.exists():
            old = target.rename(stage / "old")
            undo.callback(old.rename, target)
            new.rename(target)
            undo.callback(target.rename, new)
        else:
            # Some managed checkouts permit creating a directory but not renaming one.
            target.mkdir(mode=0o700)
            undo.callback(shutil.rmtree, target)
            shutil.copytree(new, target, dirs_exist_ok=True)
        verify(target, env)
        undo.pop_all()


def main():
    parser = argparse.ArgumentParser(description="任意のグラフ解析用に Ladybug を導入して点検します。", allow_abbrev=False)
    parser.add_argument("--allow-download", action="store_true", help="了承済みの固定版を今回だけ取得可能にする")
    args = parser.parse_args()
    if sys.implementation.name != "cpython" or not (3, 11) <= sys.version_info[:2] <= (3, 15):
        parser.error("Ladybug には CPython 3.11〜3.15 が必要です。")
    install(args.allow_download)
    print(f"{PIN} を点検しました。")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"導入を中止しました。{exc}")
