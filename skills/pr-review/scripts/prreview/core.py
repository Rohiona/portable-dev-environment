"""Private state and fail-closed inputs shared by all commands."""

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
RUNS = Path(os.environ.get("PR_REVIEW_RUNS", Path.home() / ".local/share/pr-review/runs")).expanduser().resolve()
sys.path.insert(0, str(ENGINE / "store"))
import board


class Problem(Exception):
    """Phrasing suitable for the CLI."""


def require(ok, reason):
    if not ok:
        raise Problem(reason)


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    """Read-after-crash sees the entire file or its previous version."""
    if not isinstance(data, str):
        data = json_text(data)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lines(path):
    if not path.exists():
        return []
    records, bad = board.jl(str(path))
    require(
        not bad,
        f"{path.name} に不完全な行が {bad} 件あります。元データを保ったまま doctor で確認してください。",
    )
    return records


def log(path, record):
    board.log(str(path), record)


@contextlib.contextmanager
def lock(path):
    """Serialize lookup + validation + append, including cross-terminal callers."""
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run_dir(key):
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,85}", key), "無効なレビューIDです。")
    path = RUNS / key
    require(
        not path.is_symlink() and (path / "source.json").is_file(),
        "保存済みのレビューが見つかりません。sessions でIDを確認してください。",
    )
    return path


def node_env(**kw):
    # No provider API keys, TypeScript loaders, user rc or PR-specific init code.
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "MISE_DATA_DIR")
    }
    env.update(NODE_NO_WARNINGS="1", **kw)
    return env


def run_child(argv, *, cwd=None, seconds=65, data=None, env=None):
    try:
        p = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            input=data,
            env=env,
            cwd=cwd,
            timeout=seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise Problem(f"{Path(argv[0]).name} が {seconds} 秒で時間切れになりました。") from exc
    if p.returncode:
        # Don't echo external stderr; it may contain a private remote, PR data or code.
        raise Problem(
            f"{Path(argv[0]).name} の {Path(str(argv[1])).name} が失敗しました（終了値 {p.returncode}）。"
        )
    return p.stdout


def parse_key_list(value):
    require(
        isinstance(value, list) and all(isinstance(x, str) for x in value),
        "IDは文字列の配列で指定してください。",
    )
    return list(dict.fromkeys(value))


def store_dir(run):
    return str(run / "review")


def code_root(run):
    return str(run / "input" / "repo")


def validated_board(run):
    base = run / "review"
    for f in ("decisions.jsonl", "shown.jsonl", "marks.jsonl"):
        lines(base / f)
    states = board.board(store_dir(run), code_root(run))
    require(not states["torn"], "入力の末尾が不完全です。doctor で確認してください。")
    return states
