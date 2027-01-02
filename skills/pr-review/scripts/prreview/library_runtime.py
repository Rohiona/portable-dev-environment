"""Read a bounded runtime entry of a locked npm installation, without executing it."""

from collections import deque
import json
import os
from pathlib import Path, PurePosixPath
import re

from . import batch, library_files as lib, react_locks, snapshot
from .core import Problem, require

MAX_FILES = 32
MAX_TOTAL = 4 * 1024 * 1024
MAX_REFERENCES = 256
_JS = tuple(lib.JS)
_LIMIT = "外部実装の解析上限に達しました。"
_EXPORT = "指定した形式で exports の公開先を一意に特定できません。"
_MAP = "ソースマップから元の実装を一意に取得できません。配布コードを参照してください。"
_REF = "パッケージ内の一部の相対参照を追跡できません。"
_END_CALL = re.compile(r"\s*\)")
_DIRECTIVE = re.compile(r"(?://[#@]|/\*[#@])\s*sourceMappingURL\s*=\s*(\S+?)\s*(?:\*/)?$")


def _path(base, value):
    require(isinstance(value, str) and 0 < len(value) <= 1024
            and not snapshot.SENSITIVE.search(value.encode()), lib.UNSAFE)
    parts = base.split("/") if base else []
    for part in value.split("/"):
        if part == ".":
            continue
        if part == "..":
            require(parts, lib.UNSAFE)
            parts.pop()
        else:
            require(lib._valid_part(part), lib.UNSAFE)
            parts.append(part)
    require(0 < len(parts) <= 64, lib.UNSAFE)
    return "/".join(parts)


def _entry(manifest, subpath, commonjs, gaps):
    """Respect the package boundary and declaration order of matching conditions."""
    if "browser" in manifest:
        gaps.add("ブラウザ用の参照先はビルド設定により異なる可能性があります。")
    if "exports" not in manifest:
        if subpath:
            return subpath
        if not commonjs and "module" in manifest:
            return manifest["module"]
        return manifest.get("main", "index.js")

    target, wildcard = manifest["exports"], None
    key = "./" + subpath if subpath else "."
    if isinstance(target, dict) and any(k.startswith(".") for k in target):
        require(all(k.startswith(".") for k in target), _EXPORT)
        if key in target:
            target = target[key]
        else:
            matches = []
            for k in target:
                start, star, end = k.partition("*")
                if star and key.startswith(start) and key.endswith(end) and len(key) >= len(k):
                    matches.append((len(start), len(k), k))
            require(matches, _EXPORT)
            _, _, k = max(matches)
            start, _, end = k.partition("*")
            wildcard = key[len(start):len(key) - len(end)]
            target = target[k]
    else:
        require(not subpath, _EXPORT)
    mode, other = ("require", "import") if commonjs else ("import", "require")
    while isinstance(target, dict):
        for condition, item in target.items():
            if condition in (mode, "default"):
                target = item
                break
            if condition not in ("types", other):
                gaps.add("環境に依存する exports の分岐があります。実際の公開先は未確認です。")
        else:
            raise Problem(_EXPORT)
    require(isinstance(target, str) and target.startswith("./") and ".." not in target.split("/")
            and len(target) <= 1024 and target.count("*") <= 1, _EXPORT)
    if wildcard is not None:
        target = target.replace("*", wildcard)
    require(target.endswith(_JS), _EXPORT)
    return target


def _links(text):
    """Return relative literal imports and a unique source-map directive if present."""
    refs, directive = [], None
    previous = last = ""
    for match in lib.TOKEN.finditer(text):
        token = match[0]
        if token.startswith(("//", "/*")):
            if token.startswith(("//#", "//@", "/*#", "/*@")) and "sourceMappingURL" in token:
                directive = token if directive is None else ""
            continue
        if (token[0] in "'\"" and token.endswith(token[0]) and token[1:].startswith(("./", "../"))
                and (last in ("from", "import") or last == "(" and previous in ("require", "import")
                     and _END_CALL.match(text, match.end()))):
            refs.append(token[1:-1])
            if len(refs) > MAX_REFERENCES:
                break
        previous, last = last, token
    return refs, directive


def _json(data, error):
    try:
        result = json.loads(data, object_pairs_hook=react_locks._unique)
    except (ValueError, RecursionError, TypeError):
        raise Problem(error) from None
    require(isinstance(result, dict), error)
    return result


def _source_map(path, directive, read):
    # Read only the referenced local map. Never open any of its source paths.
    match = _DIRECTIVE.fullmatch(directive)
    require(match and match[1].endswith(".map"), _MAP)
    where = _path(path.rpartition("/")[0], match[1])
    data = _json(read(where), _MAP)
    require(data.get("version") == 3 and not data.get("sections")
            and isinstance(data.get("mappings"), str)
            and re.fullmatch("[a-zA-Z0-9+/,;]+", data["mappings"]), _MAP)
    if "file" in data:
        require(_path(where.rpartition("/")[0], data["file"]) == path, _MAP)
    sources, content = data.get("sources"), data.get("sourcesContent")
    require(isinstance(sources, list) and isinstance(content, list)
            and len(sources) == len(content) == 1, _MAP)
    name, text = sources[0], content[0]
    root = data.get("sourceRoot", "")
    require(isinstance(root, str) and isinstance(name, str) and not root.startswith("/")
            and not name.startswith("/"), _MAP)
    source = _path(where.rpartition("/")[0], root.rstrip("/") + "/" + name if root else name)
    require(source.endswith(react_locks.SOURCE) and not source.endswith(lib.DECLARATIONS)
            and isinstance(text, str) and text.strip() and "\0" not in text
            and len(text.encode()) <= batch.MAX_FILE and not snapshot.SENSITIVE.search(text.encode()), _MAP)
    return dict(source=source, text=text)


def _collect(folder, entry, gaps):
    files, mapping = {}, {}
    total, attempts = 0, 0

    def read(path):
        nonlocal total
        value = lib._read(folder, path)
        if value is not None:
            total += len(value.encode())
            require(total <= MAX_TOTAL, _LIMIT)
        return value

    pending, seen = deque([("", entry)]), set()
    while pending:
        base, value = pending.popleft()
        try:
            path = _path(base, value)
            candidates = (path,) if path.endswith(_JS) else (path + ".js", path + "/index.js")
            for candidate in candidates:
                if candidate in files:
                    break
                if candidate in seen:
                    continue
                seen.add(candidate)
                require(len(files) < MAX_FILES, _LIMIT)
                js = read(candidate)
                if js is not None:
                    files[candidate] = js
                    refs, directive = _links(js)
                    if directive is not None:
                        try:
                            mapping[candidate] = _source_map(candidate, directive, read)
                        except (Problem, UnicodeError):
                            gaps.add(f"{candidate}　{_MAP}")
                            require(total <= MAX_TOTAL, _LIMIT)
                    for ref in refs:
                        attempts += 1
                        require(attempts <= MAX_REFERENCES, _LIMIT)
                        pending.append((candidate.rpartition("/")[0], ref))
                    break
            else:
                raise Problem("公開された JavaScript のファイルが見つかりません。")
        except Problem as exc:
            if not files:
                raise
            if str(exc) == _LIMIT:
                gaps.add(_LIMIT)
                break
            gaps.add(_REF)

    return files, mapping


def resolve(repo: Path, commit: str, consumer: str, specifier: str, *, commonjs: bool = False) -> dict:
    """Resolve a runtime import against the consumer's own immutable npm lock."""
    require(isinstance(repo, Path) and "\0" not in str(repo), "対象リポジトリの指定が無効です。")
    require(isinstance(commit, str) and snapshot.HASH.fullmatch(commit), "コミットの指定が無効です。")
    require(isinstance(consumer, str) and len(consumer) <= 1024 and consumer.count("/") <= 64
            and snapshot.allowed(consumer) and consumer.endswith(react_locks.SOURCE),
            "利用元のパスを確認してください。")
    name, subpath = lib._module(specifier)
    gaps = set()
    try:
        snapshot.check_project(repo)
        root = os.open(repo, batch.DIRECTORY)
        try:
            lock, version, locations = lib._locked(repo, commit, consumer, name)
            for location in locations:
                try:
                    with batch._directory(root, location) as folder:
                        require(location == locations[-1], "手元の依存の配置がロックと一致しません。")
                        manifest = _json(lib._read(folder, "package.json"), "依存の package.json を確認できません。")
                        require(manifest.get("name") == name and manifest.get("version") == version,
                                "手元の依存の名前または版がロックと一致しません。")
                        target = _entry(manifest, subpath, commonjs, gaps)
                        files, mapping = _collect(folder, target, gaps)
                        return dict(name=name, version=version, lock=lock, entry=next(iter(files)),
                                    files=files, mapping=mapping, gaps=sorted(gaps))
                except FileNotFoundError:
                    continue
        finally:
            os.close(root)
    except (OSError, UnicodeError):
        raise Problem(lib.UNREADABLE) from None
    raise Problem("ロックされた配置に依存が導入されていません。")
