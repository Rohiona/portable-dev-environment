"""Describe the selected Git material without naming protected or unreadable files."""

from collections import Counter
from pathlib import Path
import re

from .core import load


LOCKS = set(
    "package-lock.json pnpm-lock.yaml yarn.lock bun.lock bun.lockb npm-shrinkwrap.json "
    "deno.lock poetry.lock uv.lock pdm.lock pipfile.lock cargo.lock composer.lock "
    "gemfile.lock go.sum go.work.sum pubspec.lock .terraform.lock.hcl".split()
)
DEPENDENCIES = LOCKS | set(
    "package.json pnpm-workspace.yaml deno.json pyproject.toml requirements.txt "
    "cargo.toml composer.json pubspec.yaml .terraform-version".split()
)
# Permit build targets such as Dockerfile.ci, web.Dockerfile and Makefile.test.
BUILD = re.compile(
    r"(?:[a-z0-9]+[._-])*(?:dockerfile|containerfile|(?:gnu)?makefile|jenkinsfile)(?:[._-][a-z0-9]+)*"
    r"|package\.json|buildspec|(?:buildspec|cloudbuild|(?:docker-)?compose)(?:[._-][a-z0-9]+)*\.ya?ml"
    r"|(?:(?:esbuild|build|bundle)(?:\.config)?|(?:vite|webpack|rollup|next)\.config(?:\.[a-z0-9_-]+)*)\.[cm]?[jt]s"
)
REASONS = {
    "protected": "保護対象",
    "unsafe": "不正なパス",
    "generated": "生成物・外部コード",
    "lock": "ロックファイル等（本文対象外）",
    "unsupported": "未対応形式",
    "mode": "リンク等の通常ファイル以外",
    "large": "サイズ超過",
    "binary": "バイナリ",
    "encoding": "UTF-8以外",
    "sensitive": "機密値の疑い",
    "peer": "他方の版に機密値の疑い",
    "version": "固定版を特定できない",
}


def _counts(paths, skipped):
    reasons = Counter(skipped[p] for p in paths if p in skipped)
    return dict(
        total=len(paths),
        collected=len(paths) - reasons.total(),
        excluded=dict(sorted(reasons.items())),
    )


def version(oid, items, skipped, changed):
    builds, dependencies = [], {}
    for path, (sha, _, _) in items.items():
        name = path.rsplit("/", 1)[-1].lower()
        if BUILD.fullmatch(name):
            builds.append(path)
        if name in DEPENDENCIES and skipped.get(path) in (None, "lock"):
            dependencies[path] = sha.decode()
    return dict(
        commit=oid,
        tree=_counts(items, skipped),
        changed=_counts(changed.intersection(items), skipped),
        build=_counts(builds, skipped),
        entries=[p for p in builds if p not in skipped],
        dependencies=dependencies,
    )


def _overview(data):
    changes = data["changes"]
    before, repo = data["before"], data["repo"]

    def summary(side, scope):
        counts = side[scope]
        return f"{counts['collected']}/{counts['total']}"

    return (
        f"差分に収録 {changes['included']}/{changes['total']} 件（対象外 {changes['excluded']} 件）。"
        f"本文収集（変更前 → 変更後） 全体 {summary(before, 'tree')} → {summary(repo, 'tree')} 件、"
        f"ビルド入口（ファイル名で判定） {summary(before, 'build')} → {summary(repo, 'build')} 件。"
    )


def inventory_overview(input_root: Path) -> str:
    path = input_root / "inventory.json"
    return _overview(load(path)) if path.is_file() else "収集範囲の記録なし。"


def inventory_report(input_root: Path) -> str:
    path = input_root / "inventory.json"
    if not path.is_file():
        return "収集範囲の記録なし。"
    data = load(path)
    lines = [_overview(data)]
    changes = data["changes"]
    if changes["ambiguous"]:
        lines.append(f"ファイルとディレクトリの入れ替えで差分から除外 {changes['ambiguous']} 件。")
    for side, label in (("before", "変更前"), ("repo", "変更後")):
        record = data[side]
        lines.append(f"{label} {record['commit']}")
        for scope, title in (
            ("tree", "ツリー全体"),
            ("changed", "この版にある変更パス"),
            ("build", "ビルド入口"),
        ):
            counts = record[scope]
            if not counts["total"]:
                lines.append(f"{title}　該当なし")
                continue
            excluded = "、".join(f"{REASONS[k]} {n}件" for k, n in counts["excluded"].items())
            lines.append(
                f"{title}　本文収集 {counts['collected']}/{counts['total']} 件、除外 {excluded or 'なし'}"
            )
        lines.extend(f"  {side}/{name}" for name in record["entries"])
    lines.append(
        "依存定義とロックファイルの Git blob ID（変更前 → 変更後）。"
        "ロックファイルは本文を収集しません。"
    )
    old, new = data["before"]["dependencies"], data["repo"]["dependencies"]
    for name in sorted(old.keys() | new.keys()):
        lines.append(f"{name}　{old.get(name, '記録なし')} → {new.get(name, '記録なし')}")
    if not old and not new:
        lines.append("該当する記録なし。")
    return "\n".join(lines)
