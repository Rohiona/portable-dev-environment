"""Resolve one locked npm package to local declaration text, without loading its code."""

from collections import deque
from itertools import chain
import json
import os
from pathlib import Path, PurePosixPath
import re

from . import batch, react_locks, snapshot
from .core import Problem, require

MAX_FILES = 256
MAX_TOTAL = 8 * 1024 * 1024
MAX_REFERENCES = 8192
DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")
JS = {".js": ".d.ts", ".mjs": ".d.mts", ".cjs": ".d.cts"}
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
                     r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
PACKAGE = re.compile(r"(?:@[A-Za-z0-9~-][\w.~\-]*/)?[A-Za-z0-9~-][\w.~\-]*", re.ASCII)
UNSAFE = "パッケージの参照先が範囲外か、保護対象です。"
BAD_LOCK = "npm のロック形式 v2 または v3 を確認できません。"
UNREADABLE = "リンクや通常ファイル以外、サイズ超過、保護対象の依存資料は読めません。"
LIMIT = "型宣言の読み取り量が上限を超えました。"


def _valid_part(part):
    return (re.fullmatch(r"[\w$@~+\-][\w.$@~+\-]*", part)
            and part.casefold() != "node_modules" and not snapshot.PRIVATE.search(part))


def _module(specifier):
    require(isinstance(specifier, str) and len(specifier) <= 1024, UNSAFE)
    parts = specifier.split("/")
    count = 2 if specifier.startswith("@") else 1
    name = "/".join(parts[:count])
    require(len(name) <= 214 and PACKAGE.fullmatch(name)
            and all(map(_valid_part, parts)) and not snapshot.SENSITIVE.search(specifier.encode()),
            "外部 npm パッケージの指定を確認してください。")
    return name, "/".join(parts[count:])


def _locked(repo, commit, consumer, name):
    """An unusable nearest lock or nearer installation must not select a parent copy."""
    parents = PurePosixPath(consumer).parents
    paths = [str(parent / lock) for parent in parents for lock in sorted(react_locks.LOCKS)]
    try:
        top = snapshot.git(repo, "rev-parse", "--show-toplevel").rstrip(b"\n")
        require(os.fsencode(repo.resolve()) == top, "リポジトリのルートを指定してください。")
        tree = snapshot.git(repo, "--literal-pathspecs", "ls-tree", "-lz", "--full-tree",
                            commit + "^{commit}", "--", consumer, *paths)
    except Problem:
        raise Problem("対象リポジトリで指定した版を確認できません。") from None
    entries = {}
    for record in tree.split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            entries[os.fsdecode(path)] = meta.split()
    regular = (b"100644", b"100755")
    require(consumer in entries and entries[consumer][0] in regular, "指定した版に利用元の通常ファイルがありません。")
    for root in parents:
        locks = [str(root / f) for f in react_locks.LOCKS if str(root / f) in entries]
        if locks:
            break
    else:
        raise Problem("指定した版の利用元にロックファイルがありません。")
    require(len(locks) == 1, "同じ階層にロックファイルが複数あります。")
    lock = locks[0]
    require(PurePosixPath(lock).name in react_locks.NPM, BAD_LOCK)
    mode, kind, sha, size = entries[lock]
    require(mode in regular and kind == b"blob", "ロックファイルが通常ファイルではありません。")
    require(int(size) <= react_locks.MAX_LOCK, "ロックファイルが上限を超えました。")
    packages = react_locks._packages(snapshot.git(repo, "cat-file", "blob", sha.decode("ascii")))
    require(packages is not None, BAD_LOCK)
    locations = []
    for directory in parents:
        location = directory / "node_modules" / name
        locations.append(str(location))
        key = str(location.relative_to(root))
        if key in packages:
            record = packages[key]
            require(isinstance(record, dict) and not record.get("link")
                    and record.get("name", name) == name
                    and ("resolved" not in record or isinstance(record["resolved"], str)
                         and re.fullmatch(r"https://[^/\s]+/\S+", record["resolved"])),
                    "ロックされた依存の取得元やパッケージ名を確認できません。")
            version = record.get("version")
            require(isinstance(version, str) and len(version) <= 128 and VERSION.fullmatch(version),
                    "ロックされた依存の固定版を確認できません。")
            return lock, version, locations
        if directory == root:
            break
    raise Problem("利用元のロックに対象パッケージの配置がありません。")


def _targets(manifest, subpath, commonjs):
    types = [manifest[k] for k in ("types", "typings") if k in manifest][:1]
    if "exports" not in manifest:
        if subpath:
            return [subpath]
        return types or [manifest.get("main", "index.d.ts")]

    # An exports map is a boundary: never fall back to private package paths.
    error = "指定した公開先の型宣言を exports から特定できません。"
    target = manifest["exports"]
    key = "./" + subpath if subpath else "."
    wildcard = None
    if isinstance(target, dict) and any(k.startswith(".") for k in target):
        require(all(k.startswith(".") for k in target), error)
        if key in target:
            target = target[key]
        else:
            matches = []
            for pattern in target:
                left, star, right = pattern.partition("*")
                if star and key.startswith(left) and key.endswith(right) and len(key) >= len(pattern):
                    matches.append((len(left), len(pattern), pattern))
            require(matches, error)
            _, _, pattern = max(matches)
            left, _, right = pattern.partition("*")
            wildcard = key[len(left):len(key) - len(right)]
            target = target[pattern]
    else:
        require(not subpath, error)
    preferred, other = ("require", "import") if commonjs else ("import", "require")
    while isinstance(target, dict):
        target = next((target[k] for k in ("types", preferred, "default", other) if k in target), None)
    require(isinstance(target, str) and target.startswith("./"), error)
    if wildcard is not None:
        require(len(target) <= 1024 and target.count("*") <= 1, error)
        target = target.replace("*", wildcard)
    # Some packages publish a JS-only export and keep declarations in a
    # separate tree. A root declaration must never substitute for a subpath.
    if not subpath and target.endswith(tuple(JS)):
        return [target, *types]
    return [target]


def _candidates(base, target):
    require(isinstance(target, str) and 0 < len(target) <= 1024, UNSAFE)
    parts = base.split("/") if base else []
    for part in target.removesuffix("/").split("/"):
        if part == ".":
            continue
        if part == "..":
            require(parts, UNSAFE)
            parts.pop()
        else:
            require(_valid_part(part), UNSAFE)
            parts.append(part)
    require(len(parts) <= 64 and not snapshot.SENSITIVE.search(target.encode()), UNSAFE)
    path = "/".join(parts)
    if path.endswith(DECLARATIONS):
        return (path,)
    for suffix, declaration in JS.items():
        if path.endswith(suffix):
            stem = path[:-len(suffix)]
            return (stem + declaration,) if suffix == ".js" else (stem + declaration, stem + ".d.ts")
    if not path:
        return ("index.d.ts",)
    return path + ".d.ts", path + "/index.d.ts"


# Skip comments and other string literals. Only follow package-relative declaration
# edges, never sibling packages, compiler plugins, or arbitrary triple-slash types.
TOKEN = re.compile(
    r'//[^\r\n]*|/\*.*?(?:\*/|\Z)|'
    # Consume even an unterminated literal once, including escaped quotes.
    r'"[^"\\\r\n]*(?:\\.[^"\\\r\n]*)*"?|'
    r"'[^'\\\r\n]*(?:\\.[^'\\\r\n]*)*'?|"
    r'`[^`\\]*(?:\\.[^`\\]*)*`?|'
    r'[\w$]+|\S', re.DOTALL
)
REFERENCE = re.compile(r"""///\s*<reference\s+path\s*=\s*["']([^"']+)["']""")


def _references(text):
    before = previous = ""
    for match in TOKEN.finditer(text):
        token = match[0]
        if token.startswith(("//", "/*")):
            if reference := REFERENCE.match(token):
                yield reference[1]
            continue
        if token[0] in "'\"`":
            require(len(token) > 1 and token[-1] == token[0], "型宣言の文字列を確認できません。")
        if (token[0] in "'\"" and (token[1:].startswith(("./", "../")) or token[1:-1] in (".", ".."))
                and (previous in ("from", "import", "module")
                     or previous == "(" and before in ("import", "require"))):
            yield token[1:-1]
        before, previous = previous, token


def _read(folder, path):
    # batch opens each component with O_NOFOLLOW, checks regular files and hard
    # links, caps size before reading, and rejects sensitive and non-text data.
    try:
        return batch._content(folder, path).decode("utf-8-sig")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise Problem(UNREADABLE) from None


class _NoEntry(Problem):
    """Only a missing public root declaration may look up a separate type package."""


def _declarations(folder, targets):
    files = {}
    pending = deque([chain.from_iterable(_candidates("", target) for target in targets)])
    total = references = 0
    while pending:
        for path in pending.popleft():
            if path in files:
                break
            data = _read(folder, path)
            if data is not None:
                total += len(data.encode())
                require(len(files) < MAX_FILES and total <= MAX_TOTAL, LIMIT)
                files[path] = data
                for ref in _references(data):
                    references += 1
                    require(references <= MAX_REFERENCES, LIMIT)
                    pending.append(_candidates(path.rpartition("/")[0], ref))
                break
        else:
            if not files:
                raise _NoEntry("公開先に型宣言がありません。")
            raise Problem("パッケージ内の型宣言の相対参照先が見つかりません。")
    return next(iter(files)), files


def _installed(root, locations, name, version, subpath, commonjs):
    for location in locations:
        try:
            with batch._directory(root, location) as folder:
                require(location == locations[-1], "手元の依存の配置がロックと一致しません。")
                data = _read(folder, "package.json")
                require(data is not None, "手元の依存に package.json がありません。")
                try:
                    manifest = json.loads(data, object_pairs_hook=react_locks._unique)
                except (ValueError, RecursionError):
                    raise Problem("手元の依存の package.json を確認できません。") from None
                require(isinstance(manifest, dict) and manifest.get("name") == name
                        and manifest.get("version") == version,
                        "手元の依存の名前または版がロックと一致しません。")
                targets = _targets(manifest, subpath, commonjs)
                try:
                    return _declarations(folder, targets)
                except _NoEntry:
                    if (subpath or "types" in manifest or "typings" in manifest
                            or any(t.endswith(DECLARATIONS) for t in targets if isinstance(t, str))
                            and ("main" in manifest or "exports" in manifest)):
                        raise Problem("指定された型宣言が見つかりません。") from None
                    raise
        except FileNotFoundError:
            continue
    raise Problem("ロックされた配置に依存が導入されていません。")


def resolve(repo: Path, commit: str, consumer: str, specifier: str) -> dict:
    """Return a locked entry and its reachable local declarations, relative to the package."""
    require(isinstance(repo, Path) and "\0" not in str(repo), "対象リポジトリの指定が無効です。")
    require(isinstance(commit, str) and snapshot.HASH.fullmatch(commit), "コミットの指定が無効です。")
    require(isinstance(consumer, str) and len(consumer) <= 1024 and consumer.count("/") <= 64
            and snapshot.allowed(consumer) and consumer.endswith(react_locks.SOURCE),
            "利用元のパスを確認してください。")
    name, subpath = _module(specifier)
    try:
        root = os.open(repo, batch.DIRECTORY)
        try:
            lock, version, locations = _locked(repo, commit, consumer, name)
            commonjs = consumer.endswith((".cts", ".cjs"))
            types = None
            try:
                entry, files = _installed(root, locations, name, version, subpath, commonjs)
            except _NoEntry:
                # Resolve the ambient types independently, never on version mismatches
                # or missing relative references inside the package.
                require(not name.startswith("@types/"), "型宣言の入口がありません。")
                type_name = "@types/" + name.lstrip("@").replace("/", "__")
                _, pin, dirs = _locked(repo, commit, consumer, type_name)
                entry, files = _installed(root, dirs, type_name, pin, "", commonjs)
                types = dict(name=type_name, version=pin)
        finally:
            os.close(root)
    except OSError:
        raise Problem("依存の配置を確認できません。リンクは利用できません。") from None
    return dict(name=name, version=version, entry=entry, files=files, lock=lock,
                **({"types": types} if types else {}))
