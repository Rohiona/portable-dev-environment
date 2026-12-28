"""Inspect GitHub Actions lockfile policies without running checkout or workflow code."""

from collections import Counter
import json
from pathlib import PurePosixPath
import re
import time

from .core import ENGINE, Problem, atomic, load, node_env, run_child
from .snapshot import allowed

WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml$")
LOCKS = {"terraform": (".terraform.lock.hcl",), "npm": ("npm-shrinkwrap.json", "package-lock.json")}
LABEL = {"terraform": "terraform init", "npm": "npm install"}
FIXED = {"terraform": "-lockfile=readonly", "npm": "npm ci"}
MODES = {
    "write": "書き換え可",
    "frozen": "更新抑止",
    "guarded": "後続の差分検査あり",
    "disabled": "ロック無効",
    "unknown": "未確認",
}
NPM_KEYS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
    "overrides",
    "workspaces",
)


def parse(text):
    return json.loads(
        run_child(
            ["node", "--max-old-space-size=160", str(ENGINE / "parts/ci-commands.cjs")],
            data=json.dumps({"text": text}, ensure_ascii=False).encode(),
            cwd=ENGINE,
            env=node_env(),
            seconds=4,
        )
    )


def _read(root, index, file):
    if file not in index or not allowed(file):
        return None
    path = root / file
    if not path.is_file() or root.is_symlink() or path.resolve() != root.resolve() / file:
        raise Problem("保存したファイルを直接読み取れません。")
    return path.read_text(encoding="utf8")


def _package(text):
    data = json.loads(text or "{}")
    if not isinstance(data, dict):
        raise ValueError
    return data


def _inputs(root, tree, changes, warnings):
    """Only reconsider unchanged install steps when dependency declarations change."""
    relevant = set()
    for f in changes:
        path = PurePosixPath(f)
        if path.name != "package.json" and path.suffix != ".tf":
            continue
        try:
            pair = [_read(root / side, tree[side], f) for side in ("before", "repo")]
            if path.name == "package.json":
                a, b = map(_package, pair)
                if any(a.get(k) != b.get(k) for k in NPM_KEYS):
                    relevant.add(("npm", str(path.parent)))
            elif any(x and re.search(r"(?m)^\s*required_providers\s*\{", x) for x in pair):
                # A change in the containing file is a prompt to inspect the declaration,
                # never proof that the provider selection itself changed.
                relevant.add(("terraform", str(path.parent)))
        except (ValueError, OSError, RecursionError, Problem):
            warnings.append(f"{f}　依存宣言の比較が未完了")
    return relevant


def _version(root, index, kind, folder):
    p = PurePosixPath(folder)
    if kind == "terraform":
        for d in (p, *p.parents):
            name = str(d / ".terraform-version")
            text = _read(root, index, name)
            if text and re.fullmatch(r"v?\d{1,6}\.\d{1,6}\.\d{1,6}", text.strip()):
                return name, text.strip().lstrip("v")
    else:
        name = str(p / "package.json")
        try:
            value = _package(_read(root, index, name)).get("packageManager")
            m = re.fullmatch(r"npm@(\d{1,6}\.\d{1,6}\.\d{1,6})(?:\+[^ ]+)?", str(value))
            if m:
                return name, m[1]
        except (ValueError, RecursionError):
            pass
    return None, None


def _steps(root, tree, inventory, files, warnings):
    cache = {}
    deadline = time.monotonic() + 12
    for file in files:
        for side in ("before", "repo"):
            sha = tree[side].get(file)
            if not sha:
                continue
            if time.monotonic() > deadline:
                warnings.append("CI の静的解析が時間切れ。残りのワークフローは未確認")
                return
            try:
                if sha not in cache:
                    cache[sha] = parse(_read(root / side, tree[side], file))
                parsed = cache[sha]
                warnings.extend(f"{side}/{file}　{w}" for w in parsed["warnings"])
                for step in parsed["commands"]:
                    kind = step["kind"]
                    locks = []
                    for folder in step["dirs"]:
                        directory = PurePosixPath(folder)
                        for lock in LOCKS[kind]:
                            name = str(directory / lock)
                            if name in inventory[side]["dependencies"]:
                                locks.append(name)
                                break
                    yield dict(**step, side=side, file=file, locks=locks)
            except (Problem, OSError, ValueError, TypeError, KeyError, RecursionError):
                warnings.append(f"{side}/{file}　CI の解析が未完了")


def scan(root, meta):
    result = dict(commands=[], issues=[], warnings=[])
    if not (root / "inventory.json").is_file() or not (root / "tree-id.json").is_file():
        return result
    changes = set(meta["changed"])
    if not any(
        WORKFLOW.fullmatch(f)
        or PurePosixPath(f).name in ("package.json", ".terraform-version")
        or f.endswith(".tf")
        for f in changes
    ):
        return result
    tree = load(root / "tree-id.json")
    inventory = load(root / "inventory.json")
    touched = _inputs(root, tree, changes, result["warnings"])
    workflow_files = sorted(
        f
        for f in set(tree["repo"]) | set(tree["before"])
        if WORKFLOW.fullmatch(f) and (f in changes or touched)
    )
    previous = Counter()
    for row in _steps(root, tree, inventory, workflow_files, result["warnings"]):
        side = row["side"]
        kind = row["kind"]
        signature = (
            row["file"],
            row["job"],
            kind,
            row["mode"],
            tuple(sorted(row["dirs"])),
            tuple(sorted(row["locks"])),
        )
        if side == "before":
            previous[signature] += 1
            continue
        existed = previous[signature] > 0
        if existed:
            previous[signature] -= 1
        impacted = [d for d in row["dirs"] if (kind, d) in touched]
        if row["file"] not in changes and not impacted:
            continue
        row["existed"] = existed
        result["commands"].append(row)
        if row["mode"] != "write":
            continue
        if not row["locks"]:
            result["warnings"].append(
                f"repo/{row['file']}:{row['line']}　対象のロックファイルを特定できません"
            )
            continue
        matches = {}
        for lock in row["locks"]:
            folder = str(PurePosixPath(lock).parent)
            if existed and (
                folder not in impacted
                or inventory["before"]["dependencies"].get(lock)
                != inventory["repo"]["dependencies"][lock]
            ):
                continue
            key = _version(root / "repo", tree["repo"], kind, folder)
            matches.setdefault(key, []).append(lock)
        for (version_file, version), locks in matches.items():
            result["issues"].append(
                dict(
                    **{k: row[k] for k in ("file", "job", "line", "kind", "mode", "existed")},
                    locks=locks,
                    version_file=version_file,
                    version=version,
                )
            )
    result["warnings"] = list(dict.fromkeys(result["warnings"]))
    return result


def analyze(root, meta):
    try:
        data = scan(root, meta)
    except (ValueError, OSError, Problem, RecursionError, TypeError, KeyError):
        data = dict(
            commands=[],
            issues=[],
            warnings=["CI の依存検査が未完了。差分と実行条件を確認してください。"],
        )
    atomic(root / "ci.json", data)
    return data


def describe(i, row):
    names = "、".join(row["locks"][:3])
    if len(row["locks"]) > 3:
        names += f" ほか{len(row['locks']) - 3}件"
    change = (
        "既存の導入手順、依存宣言を含むファイルが変更されロックは同じ"
        if row["existed"]
        else "変更後の導入手順"
    )
    version = f"・版の候補 {row['version']}" if row["version"] else ""
    return (
        f"C{i} repo/{row['file']}:{row['line']}（{row['job']}）{change}。"
        f"{LABEL[row['kind']]}（{names}{version}）。"
    )


def questions(data):
    for i, row in enumerate(data["issues"], 1):
        yield dict(
            kind="CI依存",
            focus=True,
            title=f"C{i} 依存追加時のロック更新漏れ",
            fact=describe(i, row),
            ask=(
                f"導入時にロックを更新して通過しないか。{FIXED[row['kind']]} や後続の差分検査、"
                f"環境変数、意図を確認。候補なら probe の ci=C{i} で対照実験する。"
            ),
            sites=[dict(ref=f"repo/{row['file']}:{row['line']}")],
        )


def overview(root, key):
    path = root / "ci.json"
    if not path.is_file():
        return ""
    data = load(path)
    if not any(data.values()):
        return ""
    return (
        f"CI の依存導入 {len(data['commands'])}件、確認候補 {len(data['issues'])}件、"
        f"未確認 {len(data['warnings'])}件。詳細は context {key} ci。"
    )


def report(root):
    if not (root / "ci.json").is_file():
        return "CI の依存検査は未収録です。"
    data = load(root / "ci.json")
    lines = ["GitHub Actions の依存導入を静的に確認。外部設定や別ジョブの検査は未確認。"]
    for row in data["commands"]:
        lines.append(
            f"repo/{row['file']}:{row['line']} {row['job']} {row['kind']}　"
            f"{MODES[row['mode']]}　対応するロック {len(row['locks'])}件"
        )
    for i, row in enumerate(data["issues"], 1):
        lines.append(describe(i, row))
        if row["version_file"]:
            lines.append(
                f"版の候補　repo/{row['version_file']}　実際のCIで使用されるか確認してください。"
            )
    lines.extend("未確認　" + w for w in data["warnings"])
    if not any(data.values()):
        lines.append("今回の対象となる導入処理は検出されませんでした。")
    return "\n".join(lines)
