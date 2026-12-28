"""Isolated bridge to architecture-check. Only the fixed checker is imported."""

from collections import Counter
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT.parents[1] / "architecture-check"
sys.path.insert(0, str(ROOT))
from prreview.core import Problem, load, require
from prreview.evidence import source
from prreview.snapshot import HASH, SENSITIVE

sys.path.insert(0, str(CHECK / "scripts"))
import check
from policy import IMPORT_RULES


class Collected:
    # No Git blob map: read tsconfig, manifests and imports from this side's
    # validated directory. The resolver must never fall back to the checkout.
    blobs = None

    def __init__(self, root, index, policy, scope):
        require(root.is_dir() and not root.is_symlink(), "収録先がありません。")
        seen = set()
        for directory, dirs, names in os.walk(root):
            folder = Path(directory)
            require(not any((folder / d).is_symlink() for d in dirs), "収録先にリンクがあります。")
            seen.update((folder / f).relative_to(root).as_posix() for f in names)
        require(seen == index.keys(), "収録一覧と実際のファイルが異なります。")
        self.contents = {}
        for name in sorted(index):
            # source() checks allowed paths, regular files, size, sensitive data
            # and the Git blob ID. Verify resolver inputs as well as source text.
            text = source(root, index, name)
            if (name.endswith(scope["extensions"])
                    and not name.endswith(scope["skip"])
                    and any(name.startswith(p + "/") for p in policy.sources)
                    and not policy.external(name)
                    and not set(PurePosixPath(name).parts).intersection(check.IGNORED_DIRS)):
                self.contents[PurePosixPath(name).relative_to(policy.base).as_posix()] = text
        self.files = list(self.contents)

    def texts(self, files, base):
        return (self.contents[f] for f in files)


def compare(root, project, meta):
    result = {"status": "error", "warnings": []}
    failure = "元のリポジトリから登録設定を特定できません。"
    try:
        profile = check.profile_folder(project)
        if not profile.exists() and not profile.is_symlink():
            return dict(status="unregistered", warnings=["アーキテクチャの個人設定が未登録です。"])
        failure = "登録した architecture.json がないか、リンクまたは不正な設定です。"
        config = profile / "architecture.json"
        require(config.is_file() and config.resolve() == config, failure)
        policy = check.Policy(config)
        result.update(
            sources=list(policy.sources), layers=len(policy.allowed),
            rules=sorted(rule for rule, level in policy.severity.items() if level != "off"),
            fingerprint=check.fingerprint(policy, False, False),
        )
        if not result["rules"]:
            return dict(result, status="unavailable", warnings=["登録設定に有効な規則がありません。"])
        if not shutil.which("node"):
            return dict(result, status="unavailable", warnings=["Node.js が見つかりません。"])
        failure = "architecture-check の依存が未導入または指定の版と異なります。"
        for name, version in load(CHECK / "package.json")["dependencies"].items():
            path = CHECK / "node_modules" / name / "package.json"
            if not path.is_file() or load(path)["version"] != version:
                return dict(result, status="unavailable", warnings=[failure])

        failure = "収録ファイルの一覧またはコミットの記録がありません。"
        tree, inventory = load(root / "tree-id.json"), load(root / "inventory.json")
        changed = set(meta["changed"])
        scope = dict(
            base=policy.base, ignored=check.IGNORED_DIRS, external=policy.external_paths, config=policy.tsconfig,
            resolve=policy.resolve_imports, importRules=(*IMPORT_RULES, "large-file"),
            extensions=(".ts", ".tsx", ".mts", ".cts") if policy.const_only else check.SOURCE_EXTENSIONS,
            skip=(".d.ts", ".d.mts", ".d.cts") if policy.const_only else (),
        )
        findings = {}
        result["coverage"] = {}
        for side, label, ref in (("before", "変更前", "base"), ("repo", "変更後", "head")):
            failure = f"{label}の収録資料が不足しているか、Git の記録と一致しません。"
            record = inventory[side]
            require(HASH.fullmatch(meta[ref]) and record["commit"] == meta[ref], failure)
            require(len(tree[side]) == record["tree"]["collected"], failure)
            collected = Collected(root / side, tree[side], policy, scope)
            scope[side] = list(tree[side])
            paths = {str(PurePosixPath(policy.base, name)) for name in collected.files}
            missing = [p for p in policy.sources if not any(f.startswith(p + "/") for f in paths)]
            if side == "repo" and missing:
                result["warnings"].append(f"変更後の検査対象がない範囲が {len(missing)} 件あります。")
            failure = f"{label}の解析に失敗しました。構文、参照先、Node.js の版を確認してください。"
            args = SimpleNamespace(all=False, include_tests=False)
            findings[side] = check.inspect(root / side, policy, args, collected, historical=True)
            del collected
            result["coverage"][side] = dict(
                files=len(paths), changed=len(changed & paths), findings=len(findings[side]),
                by_rule=Counter(item["rule"] for item in findings[side]),
                missingSources=missing, excluded=record["tree"]["total"] - len(tree[side]),
            )
        # Compare only this PR. Never load a saved baseline, another branch's
        # exceptions or the usual "all" scopes when subtracting existing keys.
        issues = check.new_findings(findings["repo"], check.counts(findings["before"]), {})
        failure = "検査結果に機密値の可能性があるため保存を中止しました。"
        require(not SENSITIVE.search(json.dumps(issues, ensure_ascii=False).encode()), failure)
        result.update(status="checked", issues=issues, _scope=scope)
    except (Problem, ValueError, OSError, KeyError, TypeError):
        # Do not publish stderr, user paths, configuration contents or code.
        result["warnings"].append(failure)
    return result


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1]), Path(sys.argv[2]), json.load(sys.stdin))))
