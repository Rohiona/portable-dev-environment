"""Locate storage documentation in the reviewed snapshot. Never classify a defect."""

from collections import defaultdict
from pathlib import Path
import re

from .snapshot import allowed


def sources(repo):
    for path in sorted([repo / "README.md", *(repo / "docs").rglob("*.md")]):
        name = path.relative_to(repo).as_posix()
        if (
            allowed(name)
            and path.resolve().is_relative_to(repo.resolve())
            and not path.is_symlink()
            and path.is_file()
        ):
            yield name, path.read_text(encoding="utf-8").splitlines()


def sections(files, name):
    # Keep a bounded section for each mention. An occurrence in a link or a
    # neighbouring section shouldn't make a document look like a schema.
    pattern = re.compile(r"(?<![a-zA-Z0-9_-])" + re.escape(name) + r"(?![a-zA-Z0-9_-])")
    for f, lines in files:
        for i, line in enumerate(lines):
            if pattern.search(line):
                region = [line]
                for s in lines[i + 1 : i + 16]:
                    if re.match(r"^#{1,6}\s", s):
                        break
                    region.append(s)
                yield f"repo/{f}:{i + 1}", "\n".join(region)


def documented(text, fields):
    types = re.search(
        r"(?i)\b(?:string|timestamp|number|boolean|integer|map|date|array|int64)\b|文字列|日時|真偽値|整数|数値",
        text,
    )
    if not types:
        return False
    if fields:
        return all(re.search(r"(?<![\w$])" + re.escape(f) + r"(?![\w$])", text) for f in fields)
    return bool(
        re.search(r"(?i)\b(?:fields?|schema|id)\b|項目|フィールド|データ構造|スキーマ", text)
    )


def questions(repo: Path, stores: list):
    """One question per collection, retaining every observed write."""
    if not stores:
        return []
    files = list(sources(repo))
    by_collection = defaultdict(list)
    for row in stores:
        by_collection[row["collection"]].append(row)
    result = []
    for name, group in sorted(by_collection.items()):
        fields = sorted({field for r in group for field in r["fields"]})
        matches = list(sections(files, name))
        if any(documented(text, fields) for _, text in matches):
            continue
        refs = [ref for ref, _ in matches]
        context = "、".join(refs[:3]) if refs else "該当名の記載を確認できず"
        locations = sorted({r["ref"] for r in group})
        evidence = "、".join(locations)
        details = "。書き込む項目の候補　" + "、".join(fields) if fields else ""
        result.append(
            dict(
                kind="保存仕様",
                focus=True,
                title=f"Firestore の {name} に書くデータの説明",
                fact=f"書き込み　{evidence}{details}。README・docs 内の同名の記載　{context}。近くに項目と型がそろった記載を機械では確認できません。",
                ask="設計書や別の資料から、保存先・文書ID・項目・型を特定できますか。すでに説明があれば場所を示し、不足するなら誰が何に困るかを確かめてください。",
                sites=[dict(ref=loc) for loc in locations],
                peers=refs,
            )
        )
    return result
