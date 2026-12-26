"""Load an explicit, project-local architecture policy."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
import json
from pathlib import Path, PurePosixPath
import re

GROUP_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SOURCE_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
IGNORED_DIRS = (".git", "node_modules", ".cache", ".next")
TEST_MARKERS = (".fake", ".test", ".spec")
BOUNDARIES = (
    "unknown-layer", "placement", "dynamic-import", "absolute-import", "extension", "outside-source",
    "test-dependency", "group-boundary", "dependency", "await-in-loop",
)
ADVISORIES = ("complex-function", "large-file", "clock-read", "entry-branch")
DATABASE_RULES = ("db-package", "db-operation", "db-export")
IMPORT_RULES = ("unknown-layer", "dynamic-import", "absolute-import", "extension", "outside-source",
                "test-dependency", "group-boundary", "dependency", *DATABASE_RULES)
LIMITS = {
    "lines": 40, "branches": 8, "nesting": 3,
    "fileLines": 250, "ports": 3, "domainValues": 3,
}
ROLES = ("entry", "clock", "portUsers", "ports", "domain", "infrastructure")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"設定キー {key!r} が重複しています。")
        result[key] = value
    return result


def _fields(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} はオブジェクトで指定してください。")
    extra = value.keys() - set(allowed)
    if extra:
        raise ValueError(f"{label} に未定義のキーがあります: {sorted(extra)}")
    return value


def _path(value, label):
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise ValueError(f"{label} には相対パスを指定してください。")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"{label} はルート配下の正規化した相対パスで指定してください: {value}")
    return value


def _strings(value, label):
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ValueError(f"{label} には文字列の配列を指定してください。")
    return frozenset(value)


@dataclass(frozen=True)
class Group:
    layers: frozenset[str]
    shared: frozenset[str]


def database_boundary(raw, allowed, layer_set):
    """Use explicit roles or the closed repository/adapter boundary in older policies."""
    if "database" in raw:
        value = raw["database"]
        if value is False:
            return None
        _fields(value, ("repositories", "infrastructure"), "database")
        repositories = layer_set(value.get("repositories"), "database.repositories")
        adapters = layer_set(value.get("infrastructure"), "database.infrastructure")
        if not repositories or not adapters or repositories & adapters:
            raise ValueError("database の各役割に重複しない層を指定してください。")
        return {"mode": "explicit", "repositories": sorted(repositories), "infrastructure": sorted(adapters)}

    # Match declared layer permissions only. Creating a folder in source cannot turn this on or off.
    repositories, adapters = [], []
    for layer, targets in allowed.items():
        name = PurePosixPath(layer)
        if name.name != "repository":
            continue
        pair = {str(name.with_name(s)) for s in ("kysely", "drizzle")}
        if pair <= targets and not any(other not in pair and other != layer and pair & deps
                                       for other, deps in allowed.items()):
            repositories.append(layer)
            adapters.extend(pair)
    if repositories:
        return {"mode": "layers", "repositories": sorted(repositories), "infrastructure": sorted(adapters)}
    return None


class Policy:
    def __init__(self, filename: Path):
        raw = json.loads(filename.read_text(encoding="utf-8"), object_pairs_hook=_object)
        _fields(raw, ("source", "sources", "tsconfig", "externalPaths", "layers", "groups", "testPatterns", "noAwaitIn",
                      "database", "responsibility", "severity", "scope", "hints"), "設定")
        self.signature = {k: v for k, v in raw.items() if k not in ("scope", "hints")}
        self.tsconfig = _path(raw["tsconfig"], "tsconfig") if "tsconfig" in raw else None
        if self.tsconfig and not self.tsconfig.endswith(".json"):
            raise ValueError("tsconfig には設定ファイルの相対パス（.json）を指定してください。")
        if ("source" in raw) == ("sources" in raw):
            raise ValueError("source または sources のどちらか一方を指定してください。")
        # Preserve source-relative layers and finding keys for existing configurations.
        if "source" in raw:
            self.base = _path(raw["source"], "source")
            self.sources = (self.base,)
        else:
            self.base = ""
            sources = _strings(raw["sources"], "sources")
            if not sources or len(sources) != len(raw["sources"]):
                raise ValueError("sources に重複しないディレクトリを一つ以上指定してください。")
            self.sources = tuple(sorted(_path(p, "sources") for p in sources))
            for source in self.sources:
                if any(str(parent) in sources for parent in PurePosixPath(source).parents):
                    raise ValueError(f"sources に親子のディレクトリが混在しています: {source}")
        self.external_paths = sorted(
            _path(p, "externalPaths") for p in _strings(raw.get("externalPaths", []), "externalPaths")
        )
        if any(set(PurePosixPath(s).parts).intersection(IGNORED_DIRS) for s in self.sources):
            raise ValueError("キャッシュや依存のディレクトリを検査範囲には指定できません。")
        if any(self.external(s) for s in self.sources):
            raise ValueError("検査対象のディレクトリ全体を externalPaths に含めることはできません。")
        self.test_patterns = [
            _path(pattern, "testPatterns") for pattern in _strings(raw.get("testPatterns", []), "testPatterns")
        ]
        layers = raw.get("layers", {})
        if not isinstance(layers, dict) or ("layers" in raw and not layers):
            raise ValueError("layers に層ごとの依存先を定義してください。")
        for name in layers:
            _path(name, "layers")
        self.prefixes = sorted(layers, key=len, reverse=True)

        def layer_set(value, label):
            names = _strings(value, label)
            unknown = names - layers.keys()
            if unknown:
                raise ValueError(f"{label} に未定義の層があります: {sorted(unknown)}")
            return names

        self.allowed = {k: layer_set(v, k) for k, v in layers.items()}
        self.database = database_boundary(raw, self.allowed, layer_set)
        self.no_await = layer_set(raw.get("noAwaitIn", []), "noAwaitIn")
        self.groups: dict[str, Group] = {}
        groups = raw.get("groups", [])
        if not isinstance(groups, list):
            raise ValueError("groups は配列で指定してください。")
        for item in groups:
            _fields(item, ("layers", "shared"), "groups")
            names = layer_set(item.get("layers"), "groups.layers")
            if not names or names & self.groups.keys():
                raise ValueError("groups.layers は空にせず、各層を一度だけ指定してください。")
            shared = _strings(item.get("shared", []), "groups.shared")
            for folder in shared:
                p = PurePosixPath(_path(folder, "groups.shared"))
                if str(p.parent) not in names or not GROUP_NAME.fullmatch(p.name):
                    raise ValueError(f"共有先には同じグループ内の層とフォルダ名が必要です: {folder}")
            group = Group(names, shared)
            self.groups.update(dict.fromkeys(names, group))

        options = _fields(raw.get("responsibility", {}), (*ROLES, "limits", "ignoreBranches"), "responsibility")
        self.roles = {role: layer_set(options.get(role, []), role) for role in ROLES}
        self.ignore_branches = {
            _path(p, "ignoreBranches") for p in _strings(options.get("ignoreBranches", []), "ignoreBranches")
        }
        self.limits = LIMITS | _fields(options.get("limits", {}), LIMITS, "limits")
        for k, v in self.limits.items():
            if type(v) is not int or v < 0:
                raise ValueError(f"limits.{k} は 0 以上の整数で指定してください。")

        self.severity = dict.fromkeys(BOUNDARIES + DATABASE_RULES, "error")
        self.severity.update(dict.fromkeys(ADVISORIES, "warn" if "responsibility" in raw else "off"))
        self.severity["as-const"] = "off"
        overrides = _fields(raw.get("severity", {}), self.severity, "severity")
        if not layers:
            if overrides.get("as-const") not in ("warn", "error") or any(
                    k != "as-const" and v != "off" for k, v in overrides.items()):
                raise ValueError("as-const だけを有効にする場合を除き layers が必要です。")
            self.severity = dict.fromkeys(self.severity, "off")
        applicability = {
            **dict.fromkeys(DATABASE_RULES, self.database),
            "placement": self.groups,
            "group-boundary": self.groups,
            "await-in-loop": self.no_await,
            "entry-branch": self.roles["entry"],
            "clock-read": self.roles["clock"],
        }
        for rule, targets in applicability.items():
            if not targets:
                if overrides.get(rule, "off") != "off":
                    raise ValueError(f"{rule} を有効にするには対象の層の指定が必要です。")
                self.severity[rule] = "off"
        self.severity.update(overrides)
        for k, v in self.severity.items():
            if v not in ("off", "warn", "error"):
                raise ValueError(f"severity.{k} は error、warn、off から選んでください。")
        active = {k for k, v in self.severity.items() if v != "off"}
        self.const_only = active == {"as-const"}
        self.resolve_imports = bool(active.intersection(IMPORT_RULES) or (
            "large-file" in active and (
                (self.roles["portUsers"] and self.roles["ports"]) or
                (self.roles["infrastructure"] and self.roles["domain"]))))
        self.hints = _fields(raw.get("hints", {}), self.severity, "hints")
        self.scope = _fields(raw.get("scope", {}), self.severity, "scope")
        for rule, scope in self.scope.items():
            if scope not in ("all", "new"):
                raise ValueError(f"scope.{rule} は all または new を指定してください。")
        if any(not isinstance(s, str) for s in self.hints.values()):
            raise ValueError("hints は規則ごとに文字列で指定してください。")

    def layer(self, path: str) -> str | None:
        return next((p for p in self.prefixes if path.startswith(p + "/")), None)

    def external(self, path: str) -> bool:
        return any(path == p or path.startswith(p + "/") for p in self.external_paths)

    def in_scope(self, path: str) -> bool:
        if self.base:
            return path != ".." and not path.startswith("../")
        return any(path.startswith(p + "/") for p in self.sources)

    def is_test(self, path: str) -> bool:
        # Use the same classification for a source file and a resolved dependency.
        parts = PurePosixPath(path).parts
        if any(part.endswith(TEST_MARKERS) for part in parts[:-1]):
            return True
        name = parts[-1]
        if name.endswith(SOURCE_EXTENSIONS):
            name = name.rsplit(".", 1)[0].removesuffix(".d")
        return name.endswith(TEST_MARKERS) or any(fnmatchcase(path, p) for p in self.test_patterns)
