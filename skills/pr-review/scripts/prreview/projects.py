"""Read optional, user-owned guide settings and select evidence from the snapshot."""

from pathlib import Path
import os
import re

from .core import Problem, load, require
from .snapshot import allowed


def slug(project):
    return project.rsplit("/", 1)[-1]


def profile(project):
    raw = os.environ.get("PR_REVIEW_PROFILES")
    path = Path(raw).expanduser() if raw else Path.home() / ".config/pr-review/projects.json"
    if not raw and not path.exists():
        return None
    require(path.is_file(), "プロジェクト設定が見つかりません。")
    data = load(path)
    require(isinstance(data, dict), "プロジェクト設定はプロジェクト名ごとのオブジェクトです。")
    settings = data.get(project, data.get(slug(project)))
    if settings is not None:
        require(isinstance(settings, dict), "プロジェクトごとの設定はオブジェクトです。")
    return settings


def workspace(project, repo):
    settings = profile(project)
    if settings is not None:
        value = settings.get("workspace", True)
        require(isinstance(value, bool), "workspace には真偽値を指定してください。")
        return value
    return any((repo / name).is_dir() for name in ("packages", "apps", "firebase", "libs"))


def documents(settings, key):
    refs = settings.get(key, [])
    require(
        isinstance(refs, list) and all(
            isinstance(ref, str) and allowed(ref) and ref.endswith((".md", ".mdx", ".txt"))
            for ref in refs
        ),
        f"{key} にはリポジトリ内の文書の相対パスを配列で指定してください。",
    )
    return list(refs)


def guide(project, repo, changed):
    """A missing document is a note about scope, not a defect."""
    settings = profile(project)
    if settings is None:
        if not (repo / "docs/README.md").is_file():
            return None
        settings = {"core": ["docs/README.md"]}
    intro = settings.get("intro", "変更内容と資料の対応を確認する。")
    require(isinstance(intro, str), "intro は文字列で指定してください。")
    core = documents(settings, "core")
    related = documents(settings, "related")
    rules = settings.get("rules", [])
    require(isinstance(rules, list), "rules は配列で指定してください。")
    for rule in rules:
        require(
            isinstance(rule, dict) and isinstance(rule.get("match"), str), "rules に match が必要です。"
        )
        try:
            match = re.compile(rule["match"], re.IGNORECASE)
        except re.error as exc:
            raise Problem("rules の match は正規表現です。") from exc
        if any(match.search(f) for f in changed):
            core.extend(documents(rule, "core"))
            related.extend(documents(rule, "related"))
    core = list(dict.fromkeys(core))
    related.extend(f for f in changed if f.startswith("docs/") and f.endswith(".md"))

    def present(ref):
        file = repo / ref
        return (
            allowed(ref)
            and file.resolve().is_relative_to(repo.resolve())
            and not file.is_symlink()
            and file.is_file()
        )

    return dict(
        project=slug(project),
        intro=intro,
        core=[f for f in core if present(f)],
        missing=[f for f in core if not present(f)],
        related=[f for f in dict.fromkeys(related) if f not in core and present(f)],
        areas=sorted(
            {
                "/".join(Path(f).parts[:2]) if len(Path(f).parts) > 2 else Path(f).parts[0]
                for f in changed
            }
        ),
    )


def guide_text(meta, repo):
    if not meta:
        return "この回に個別のガイドはありません。"
    lines = [meta["project"], meta["intro"], "変更範囲　" + "、".join(meta["areas"])]
    if meta["missing"]:
        lines.append("対象版にない資料　" + "、".join(meta["missing"]) + "。別の版で補わない。")
    if meta["related"]:
        lines.append("必要な節は read で参照")
        lines.extend("repo/" + p for p in meta["related"])
    for p in meta["core"]:
        file = repo / p
        require(
            allowed(p) and file.resolve().is_relative_to(repo.resolve()) and file.is_file(),
            "ガイドの参照先が無効です。",
        )
        lines.append(f"資料　repo/{p}（以下は対象版の文書）")
        lines.extend(f"{i:4} {line}" for i, line in enumerate(file.read_text().splitlines(), 1))
    return "\n".join(lines)
