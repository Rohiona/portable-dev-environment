"""Shared Git comparison settings. Historical snapshots never authorize exceptions."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import stat

from baseline import COMMIT, git, merge_base
from policy import _object


@dataclass
class Comparison:
    path: Path
    ref: str
    target: str
    exceptions: Counter

    def fork(self, root, commit):
        return merge_base(root, commit, self.target, self.ref)


def read_comparison(root, args, policy):
    if not args.shared:
        return None
    directory = Path.home() / ".config/architecture-check-git" / args.config.parent.name
    if not directory.exists() and not directory.is_symlink():
        return None
    path = directory / "comparison.json"
    if (not path.is_file() or path.resolve() != path
            or path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)):
        raise ValueError(f"比較設定には読み取り専用の通常ファイルが必要です。{path}")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
    if not isinstance(data, dict) or set(data) != {"baseRef", "exceptions"}:
        raise ValueError(f"比較設定には baseRef と exceptions を指定してください。{path}")
    ref = data["baseRef"]
    prefix = "refs/remotes/"
    if (not isinstance(ref, str) or not ref.startswith(prefix) or "/" not in ref[len(prefix):]
            or ref.endswith("/HEAD") or not isinstance(data["exceptions"], list)):
        raise ValueError(f"比較対象にはリモート追跡ブランチ、例外には配列を指定してください。{path}")
    if getattr(args, "base", None) not in (None, ref, ref.removeprefix(prefix)):
        raise ValueError(f"登録した比較先 {ref} は引数で変更できません。")
    if getattr(args, "generate_baseline", False):
        raise ValueError("分岐点から比較するため、固定のベースラインは作成できません。")
    exceptions = Counter()
    for entry in data["exceptions"]:
        if not isinstance(entry, dict) or set(entry) != {"key", "count", "reason"}:
            raise ValueError(f"例外には key、count、reason が必要です。{path}")
        key, n, reason = entry["key"], entry["count"], entry["reason"]
        if (not isinstance(key, list) or len(key) < 2 or not all(isinstance(k, str) and k for k in key)
                or key[0] not in policy.severity or policy.scope.get(key[0], "new") != "new"
                or type(n) is not int or n < 1 or tuple(key) in exceptions
                or not isinstance(reason, str) or not reason.strip()):
            raise ValueError(f"例外の規則、キー、件数、理由を確認してください。{path}")
        exceptions[tuple(key)] = n
    # Resolve the exact remote-tracking ref once for the entire push. Avoid
    # DWIM lookup (a similarly named local branch) and fetch side effects.
    git(root, "check-ref-format", ref)
    target = git(root, "show-ref", "--verify", "--hash", ref).decode().strip()
    if not COMMIT.fullmatch(target):
        raise ValueError(f"比較対象を特定できません。{ref}")
    return Comparison(path, ref, target, exceptions)
