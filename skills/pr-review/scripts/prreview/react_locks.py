"""Extract only the React resolution for source scopes from the two Git trees."""

from pathlib import PurePosixPath
from functools import lru_cache
import json
import re

NPM = {"package-lock.json", "npm-shrinkwrap.json"}
LOCKS = NPM | {"pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb"}
MODULES = ("react", "react-dom")
SOURCE = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs", ".mts", ".cts")
MAX_LOCK = 8 * 1024 * 1024
MAX_TOTAL = 48 * 1024 * 1024
EXACT = re.compile(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _packages(data):
    try:
        lock = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
        if isinstance(lock, dict) and lock.get("lockfileVersion") in (2, 3):
            packages = lock.get("packages")
            if isinstance(packages, dict) and isinstance(packages.get(""), dict):
                return packages
    except (ValueError, RecursionError):
        pass
    return None


def _pin(item, name):
    if not isinstance(item, dict) or item.get("link") or item.get("name", name) != name:
        return None
    version = item.get("version")
    if not isinstance(version, str) or not EXACT.fullmatch(version):
        return None
    # A fork, local directory or Git archive need not be the published build.
    if "resolved" in item and item["resolved"] != f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz":
        return None
    return version


def _declarations(obj):
    if not isinstance(obj, dict):
        raise ValueError("manifest")
    pins = {}
    for group in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        deps = obj.get(group, {})
        if not isinstance(deps, dict):
            raise ValueError("dependencies")
        for name in MODULES:
            if name in deps:
                if not isinstance(deps[name], str):
                    raise ValueError("dependency")
                pins[group, name] = deps[name]
    return pins


def _resolve(packages, root, directory, items, declarations):
    """Look up both packages independently, from the consumer towards its lock."""
    locations, versions = {}, {}
    declared = None
    for parent in (directory, *directory.parents):
        local = parent.relative_to(root).as_posix()
        prefix = "" if local == "." else local + "/"
        manifest = str(parent / "package.json")
        if declared is None and manifest in items:
            record = packages.get(prefix[:-1])
            if not isinstance(record, dict) or record.get("link"):
                return dict(error="パッケージとロックファイルの対応を特定できません。")
            try:
                declared = declarations(manifest)
                if declared != _declarations(record):
                    return dict(error="React の依存宣言がロックファイルと一致しません。")
            except (ValueError, RecursionError):
                return dict(error="React の依存宣言を確認できません。")
        for name in MODULES:
            key = prefix + "node_modules/" + name
            if name not in versions and key in packages:
                versions[name] = _pin(packages[key], name)
                locations[name] = prefix
        if parent == root:
            break
    if not all(versions.get(name) for name in MODULES):
        return dict(error="React または React DOM の固定版を特定できません。")
    for (group, name), request in (declared or {}).items():
        if group != "peerDependencies" and EXACT.fullmatch(request) and request != versions[name]:
            return dict(error="React の指定版と解決された版が一致しません。")
    # A single in-memory renderer cannot represent multiple React instances.
    dom = locations["react-dom"] + "node_modules/react-dom/node_modules/react"
    if dom in packages or locations["react"] != locations["react-dom"]:
        return dict(error="React と React DOM の参照先が分かれています。")
    return dict(versions=versions, directory=str(root / locations["react"]))


def collect(items, copied, read, *, jest=None):
    """Only consider lock roots above real, already-filtered source files.

    'read' is a bounded Git blob reader. Never export arbitrary keys or values
    from a lock, not even in error messages. An unusable inner lock shadows
    outer locks just like a usable one.
    """
    @lru_cache(maxsize=512)
    def declarations(path):
        if path not in copied:
            raise ValueError("manifest unavailable")
        sha, _, size = items[path]
        data = read(sha, size).decode("utf-8-sig")
        return _declarations(json.loads(data, object_pairs_hook=_unique))

    roots = {}
    for path in items:
        name = path.rsplit("/", 1)[-1]
        if name in LOCKS:
            roots.setdefault(PurePosixPath(path).parent, []).append(path)
    groups = {}
    for path in copied:
        if path.endswith(SOURCE):
            for parent in PurePosixPath(path).parents:
                if parent in roots:
                    groups.setdefault(parent, set()).add(PurePosixPath(path).parent)
                    break
    scopes = {}
    remaining = MAX_TOTAL
    for root, directories in sorted(groups.items()):
        locks = roots[root]
        lock = locks[0]
        sha, mode, size = items[lock]
        if len(locks) != 1:
            entry = dict(error="同じ階層にロックファイルが複数あります。")
        elif mode not in (b"100644", b"100755"):
            entry = dict(error="ロックファイルが通常ファイルではありません。")
        elif PurePosixPath(lock).name not in NPM:
            entry = dict(error="このロック形式には対応していません。")
        elif size > min(remaining, MAX_LOCK):
            entry = dict(error="ロックファイルの解析量が上限を超えました。")
        else:
            remaining -= size
            packages = _packages(read(sha, size))
            if packages is not None:
                # Reuse the bounded read. Record only presence at the lock root,
                # the only installation layout supported by jest_runner.
                if jest is not None:
                    jest[lock] = "node_modules/jest" in packages
                for directory in sorted(directories):
                    info = _resolve(packages, root, directory, items, declarations)
                    scopes[str(directory)] = dict(lock=lock, **info)
                continue
            entry = dict(error="npm のロック形式 v2 または v3 を確認できません。")
        for directory in sorted(directories):
            scopes[str(directory)] = entry
    return scopes
