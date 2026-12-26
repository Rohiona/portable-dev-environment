#!/usr/bin/env python3
"""Inspect TypeScript and JavaScript sources using an explicit local policy."""

from __future__ import annotations

import argparse
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import posixpath
import subprocess
import sys

from baseline import (
    GitSnapshot, check_generation_request, comparison_commit, confirm_generation, counts, fingerprint,
    load_baseline, new_findings, profile_folder, read_record, staged_counts, write_baseline,
)
from policy import DATABASE_RULES, GROUP_NAME, IGNORED_DIRS, SOURCE_EXTENSIONS, Policy
from comparison import read_comparison

EXTRACTOR = Path(__file__).resolve().with_name("extract.mjs")
DRIVERS = ("mysql2", "mysql", "pg", "postgres", "sqlite3", "better-sqlite3", "mariadb", "mssql",
           "oracledb", "@libsql/client", "@neondatabase/serverless", "@planetscale/database", "node:sqlite")
DB_PACKAGES = (*DRIVERS, "kysely", "drizzle-orm", "@prisma/client", "typeorm", "knex", "sequelize",
               "@mikro-orm/core", "mongodb", "mongoose")


def report_missing_sources(root: Path, policy: Policy, snapshot: GitSnapshot | None = None):
    # Older branches can predate a component. Only the as-const rule allows a partial scan.
    if not policy.const_only or len(policy.sources) < 2:
        return []
    missing = []
    for source in policy.sources:
        if snapshot is not None:
            if not any(name.startswith(source + "/") for name in snapshot.blobs):
                missing.append(source)
        else:
            base = root / source
            if not base.exists() and base.resolve() == base:
                missing.append(source)
    if missing:
        print(f"警告  次のディレクトリが見つからないため検査を省略します。{json.dumps(missing, ensure_ascii=False)}",
              file=sys.stderr)
    return missing


def source_files(root: Path, policy: Policy):
    files = []
    missing = report_missing_sources(root, policy)
    for source in policy.sources:
        if source in missing:
            continue
        base = root / source
        if not base.is_dir() or base.resolve() != base:
            raise ValueError(f"実在する検査対象のディレクトリを指定してください: {base}")
        start = len(files)
        for directory, dirs, names in os.walk(base, onerror=raise_walk_error):
            folder = Path(directory)
            dirs[:] = [
                name for name in dirs if name not in IGNORED_DIRS
                and not policy.external((folder / name).relative_to(root).as_posix())
            ]
            for name in dirs:
                if (folder / name).is_symlink():
                    raise ValueError(f"検査範囲にリンクがあります: {folder / name}")
            for name in names:
                file = folder / name
                if not name.endswith(SOURCE_EXTENSIONS) or policy.external(file.relative_to(root).as_posix()):
                    continue
                if file.is_symlink() or not file.is_file():
                    raise ValueError(f"検査できないファイルです: {file}")
                files.append(file.relative_to(root / policy.base).as_posix())
        if len(files) == start:
            raise ValueError(f"検査対象の TypeScript・JavaScript ファイルがありません: {base}")
    if not files:
        raise ValueError("検査対象のファイルがありません。")
    return sorted(files)


def raise_walk_error(error):
    raise error


def parse(root, policy, files, excluded, snapshot=None):
    # Read test declarations without opting their dependencies into other checks.
    check_constants = policy.severity["as-const"] != "off"
    only_constants = {p for p in files if check_constants and (policy.const_only or p in excluded)
                      and p.endswith((".ts", ".tsx", ".mts", ".cts")) and not p.endswith((".d.ts", ".d.mts", ".d.cts"))}
    skipped = (set(files) if policy.const_only else excluded) - only_constants
    targets = [path for path in files if path not in skipped]
    if snapshot is None:
        contents = ((root / policy.base / path).read_text(encoding="utf-8") for path in targets)
    else:
        contents = snapshot.texts(targets, policy.base)
    inputs = [
        {"path": path, "skip": True} if path in skipped
        else {"path": path, "text": next(contents), "constantsOnly": path in only_constants}
        for path in files
    ]
    payload = {
        "root": str(root), "base": policy.base, "inputs": inputs,
        "tsconfig": policy.tsconfig, "ignoredDirs": IGNORED_DIRS,
        "resolveImports": policy.resolve_imports, "checkConstants": check_constants,
        "snapshot": snapshot.blobs if snapshot and policy.resolve_imports else None,
        "externalPaths": policy.external_paths, "extensions": SOURCE_EXTENSIONS,
    }
    if policy.database and any(policy.severity[rule] != "off" for rule in DATABASE_RULES):
        # Reuse the same longest-prefix classification for the working tree, index and Git blobs.
        payload["database"] = {
            "adapters": [p for p in files if policy.layer(p) in policy.database["infrastructure"]],
            "packages": DB_PACKAGES,
        }
    result = subprocess.run(
        ["node", str(EXTRACTOR)], input=json.dumps(payload, ensure_ascii=False),
        capture_output=True, encoding="utf-8",
    )
    if result.returncode:
        raise ValueError(f"解析を完了できませんでした。{result.stderr.strip()}")
    rows = json.loads(result.stdout)
    if [row["path"] for row in rows] != targets:
        raise ValueError("解析結果と対象ファイルが一致しません。")
    if check_constants and any("constants" not in row for row in rows):
        raise ValueError("定数の解析結果がありません。")
    if "database" in payload and any("database" not in row for row in rows if row["path"] not in only_constants):
        raise ValueError("DB 操作の解析結果がありません。")
    return rows


class Inspector:
    def __init__(self, policy: Policy, show_single: bool):
        self.policy = policy
        self.show_single = show_single
        self.results = []

    def report(self, rule, path, line, message, *identity, owner=None):
        level = self.policy.severity[rule]
        if level == "off":
            return
        file = posixpath.join(self.policy.base, path)
        hint = self.policy.hints.get(rule, "")
        self.results.append({
            "rule": rule, "file": file, "line": line, "severity": level,
            "message": (message + " " + hint).strip(),
            "key": [rule, file, *identity],
            **({"owner": owner} if owner is not None else {}),
        })

    def placement(self, path, layer):
        if layer is None:
            self.report("unknown-layer", path, 1, "どの層にも属していません。配置と層の定義を確認してください。")
        elif layer in self.policy.groups:
            parts = path.removeprefix(layer + "/").split("/")
            if len(parts) != 2 or not GROUP_NAME.fullmatch(parts[0]):
                self.report("placement", path, 1, f"{layer}/<英小文字・数字をハイフンでつないだ名前>/<ファイル> に置いてください。")

    def check_edge(self, path, layer, item, testing):
        spec = item["spec"]
        line = item["line"]
        if spec is None:
            self.report("dynamic-import", path, line, "import や require の参照先を文字列で明示してください。", item["expression"])
            return None
        if spec.startswith(("/", "\\")) or ntpath.isabs(spec) or spec.lower().startswith("file:"):
            self.report("absolute-import", path, line, "絶対パスを使わず、相対パスで参照してください。", spec)
            return None
        if item.get("skip"):
            return None
        target = item.get("resolved")
        if spec.startswith("."):
            request = spec.partition("?")[0].replace("\\", "/")
            if target is None:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), request))
            # Keep rejecting .js spellings that actually point to a .ts file.
            explicit = request.endswith((".ts", ".tsx", ".mts", ".cts"))
            if request.endswith((".js", ".jsx", ".mjs", ".cjs")):
                explicit = "resolved" in item and target.endswith((".js", ".jsx", ".mjs", ".cjs"))
            if not explicit:
                self.report("extension", path, line, f"相対参照 {spec} にソースの拡張子を明記してください。", spec)
                if self.policy.severity["extension"] == "error":
                    return None
        elif target is None:
            # Package specifier without a matching paths entry.
            return None
        if not self.policy.in_scope(target):
            self.report("outside-source", path, line, f"検査範囲の外を参照しています。{spec} → {target}", target)
            return None
        dest = self.policy.layer(target)
        if layer is None:
            if dest in self.policy.database["infrastructure"]:
                self.report("dependency", path, line, f"未分類のファイルから DB 基盤を参照しています。{target}", target)
            return None
        if dest is None:
            self.report("unknown-layer", path, line, f"参照先の層を確認してください。{target}", target)
            return None
        if not testing and self.policy.is_test(target):
            self.report("test-dependency", path, line, f"テスト用の実装 {target} を本番から参照しています。", target)
            if self.policy.severity["test-dependency"] == "error":
                return dest, target
        if self.crosses_group(path, layer, target, dest):
            self.report("group-boundary", path, line, f"別のグループの {target} を参照しています。共有範囲を確認してください。", target)
            if self.policy.severity["group-boundary"] == "error":
                return dest, target
        if dest not in self.policy.allowed[layer] and not (testing and layer == dest):
            self.report("dependency", path, line, f"{layer} から {dest} への依存は許可されていません。{target}", target)
        return dest, target

    def crosses_group(self, path, layer, target, dest):
        group = self.policy.groups.get(layer)
        if not group or dest not in group.layers:
            return False
        left = path.removeprefix(layer + "/").split("/")
        right = target.removeprefix(dest + "/").split("/")
        if len(left) < 2 or len(right) < 2:
            return False
        return left[0] != right[0] and f"{dest}/{right[0]}" not in group.shared

    def database(self, row, layer):
        path = row["path"]
        roles = self.policy.database
        repository = layer in roles["repositories"]
        if layer not in roles["infrastructure"]:
            for item in row["imports"]:
                spec = item.get("dbPackage")
                if spec and (not repository or item["dbRoot"] in DRIVERS):
                    self.report("db-package", path, item["line"],
                                f"DB パッケージ {spec} の直接参照はこの層で許可されていません。", spec)
            for item in row["database"]["exports"]:
                self.report("db-export", path, item["line"],
                            f'接続や DB 操作を公開しています。{item["name"]} の公開範囲を確認してください。',
                            item["name"])
        if not repository:
            for item in row["database"]["operations"]:
                owner, op, table = item["owner"], item["op"], item["table"]
                action = {"PASS": "接続の引き渡し", "TRANSACTION": "トランザクション開始"}.get(op, f"{op}（{table}）")
                self.report("db-operation", path, item["line"],
                            f"{owner} の {action}を Repository に移してください。", op, table, owner=owner)

    def inspect(self, row):
        path = row["path"]
        for item in row.get("constants", []):
            if item["state"] == "missing":
                self.report("as-const", path, item["line"],
                            f'定数 {item["name"]} のリテラルに as const を付けてください。', item["name"])
        if row.get("constantsOnly"):
            return
        layer = self.policy.layer(path)
        if "database" in row:
            self.database(row, layer)
        if layer is None and not self.policy.database:
            return
        testing = self.policy.is_test(path)
        ports = set()
        domain_values = 0
        roles = self.policy.roles
        for item in row["imports"]:
            edge = self.check_edge(path, layer, item, testing)
            if not edge:
                continue
            dest, target = edge
            if dest in roles["domain"]:
                domain_values += item["values"]
            group = self.policy.groups.get(dest)
            if dest in roles["ports"] and not (group and str(PurePosixPath(target).parent) in group.shared):
                ports.add(target)
        if testing or layer is None:
            return
        if layer in self.policy.no_await:
            for loop in row["loops"]:
                self.report("await-in-loop", path, loop["line"],
                            f'{loop["kind"]} の反復で await しています。繰り返し処理を置く層を確認してください。',
                            *loop["owner"])
        self.responsibility(row, layer, len(ports), domain_values)

    def responsibility(self, row, layer, ports, domain_values):
        policy = self.policy
        path = row["path"]
        roles = policy.roles
        limits = policy.limits
        file_signals = []
        if row["lines"] > limits["fileLines"]:
            file_signals.append(f'ファイル {row["lines"]} 行')
        if layer in roles["portUsers"] and ports > limits["ports"]:
            file_signals.append(f"参照する契約 {ports} ファイル")
        if layer in roles["infrastructure"] and domain_values > limits["domainValues"]:
            file_signals.append(f"業務層から取り込む値 {domain_values} 個")
        minimum = 1 if self.show_single else 2
        if len(file_signals) >= minimum:
            self.report("large-file", path, 1, "、".join(file_signals))
        for fn in row["functions"]:
            name, line, owner = fn["name"], fn["line"], fn["owner"]
            signals = []
            if fn["lines"] > limits["lines"]:
                signals.append(f'{fn["lines"]} 行')
            if fn["branches"] > limits["branches"]:
                signals.append(f'分岐 {fn["branches"]} 個')
            if fn["nesting"] > limits["nesting"]:
                signals.append(f'入れ子 {fn["nesting"]} 段')
            if len(signals) >= minimum:
                self.report("complex-function", path, line, name + "　" + "、".join(signals), *owner)
            if layer in roles["entry"] and path not in policy.ignore_branches and fn["branches"]:
                self.report("entry-branch", path, line, f"{name} に分岐があります。起動時に必要な処理か確認してください。", *owner)
            if layer in roles["clock"] and fn["clockReads"] > 1:
                self.report("clock-read", path, line, f'{name} に時刻を読む箇所が {fn["clockReads"]} 個あります。', *owner)


def inspect(root, policy, args, snapshot=None, *, historical=False):
    checker = Inspector(policy, args.all)
    if snapshot is not None and not historical:
        report_missing_sources(root, policy, snapshot)
    files = snapshot.files if snapshot else source_files(root, policy)
    if not files:
        return []
    for path in files:
        checker.placement(path, policy.layer(path))
    excluded = set() if args.include_tests else {p for p in files if policy.is_test(p)}
    for row in parse(root, policy, files, excluded, snapshot):
        checker.inspect(row)
    return sorted(checker.results, key=lambda item: (item["file"], item["line"], item["rule"]))


def fork_counts(root, policy, args, comparison, tip, cache):
    fork = comparison.fork(root, tip)
    if fork not in cache:
        before = GitSnapshot(root, policy, fork)
        cache[fork] = counts(inspect(root, policy, args, before, historical=True)) + comparison.exceptions
    return cache[fork]


def run(root, policy, args):
    baseline = args.baseline
    existing = None
    comparison = None if args.full or args.staged else read_comparison(root, args, policy)
    uses_baseline = any(scope == "new" and policy.severity[rule] != "off" for rule, scope in policy.scope.items())
    if args.status:
        missing = report_missing_sources(root, policy)
        status = policy.severity
        if args.json:
            default = "new" if uses_baseline or comparison else "all"
            status = {
                "severity": policy.severity,
                "missingSources": missing,
                "database": policy.database,
                "scope": {name: policy.scope.get(name, default) for name in policy.severity},
                "config": str(args.config),
                "shared": args.shared,
                "baseline": None,
            }
            if comparison:
                status["comparison"] = {
                    "path": str(comparison.path), "baseRef": comparison.ref,
                    "baseCommit": comparison.target,
                    "mergeBase": comparison.fork(root, comparison_commit(root)),
                    "exceptionCount": sum(comparison.exceptions.values()),
                }
            elif baseline.is_file() or baseline.is_symlink():
                info, _ = read_record(baseline, shared=args.shared)
                status["baseline"] = {
                    "path": str(baseline),
                    "commit": info.get("commit"),
                    "compatible": info.get("fingerprint") == fingerprint(policy, args.include_tests, args.all),
                }
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0
    snapshot = None
    if comparison:
        existing = fork_counts(root, policy, args, comparison, comparison_commit(root), {})
    elif args.staged or args.base or args.generate_baseline:
        commit = comparison_commit(root, args.base)
        original = GitSnapshot(root, policy, commit)
        existing = counts(inspect(root, policy, args, original, historical=True))
        if args.generate_baseline:
            if not original.files:
                raise ValueError("基準コミットに検査対象がありません。")
            if args.shared:
                confirm_generation(baseline, commit, sum(existing.values()))
            write_baseline(baseline, commit, fingerprint(policy, args.include_tests, args.all), existing)
            if args.json:
                print(json.dumps({"path": str(baseline), "commit": commit, "count": sum(existing.values())}))
            else:
                print(f"{baseline}  {commit}  {sum(existing.values())} 件")
            return 0
        if args.staged:
            snapshot = GitSnapshot(root, policy, None)
            if not original.files and not snapshot.files:
                raise ValueError("HEAD とステージ済みの内容に検査対象がありません。")

            def inspect_commit(oid):
                return inspect(root, policy, args, GitSnapshot(root, policy, oid), historical=True)

            existing = staged_counts(root, commit, existing, inspect_commit)
    elif not args.full and (args.explicit_baseline or uses_baseline):
        existing = load_baseline(baseline, fingerprint(policy, args.include_tests, args.all), shared=args.shared)

    results = inspect(root, policy, args, snapshot)
    if existing is not None:
        results = new_findings(results, existing, policy.scope)
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    else:
        for item in results:
            print(f'{item["file"]}:{item["line"]} [{item["severity"]}/{item["rule"]}] {item["message"]}')
    return int(any(item["severity"] == "error" for item in results))


def select_settings(root, args):
    profile = profile_folder(root) if (root / ".git").exists() or args.require_shared else None
    args.shared = profile is not None and (profile.exists() or profile.is_symlink())
    args.explicit_baseline = args.baseline is not None
    if args.require_shared and not args.shared:
        raise ValueError("共有設定がありません。--profile-dir で登録先を確認してください。")
    if args.shared:
        if args.config or args.baseline:
            raise ValueError("登録済みの共有設定や基準は引数で差し替えられません。")
        args.config = profile / "architecture.json"
        if not args.config.is_file() or args.config.resolve() != args.config:
            raise ValueError(f"共有設定がないか、リンクになっています: {args.config}")
        args.baseline = profile / "architecture-baseline.json"
    else:
        local = root / ".local-tools"
        args.config = args.config or local / "architecture.json"
        args.baseline = args.baseline or local / "architecture-baseline.json"
        if args.generate_baseline and any(args.baseline.resolve().is_relative_to(Path.home() / ".config" / folder)
                                          for folder in ("architecture-check", "architecture-check-git")):
            raise ValueError("別の登録先にはベースラインを保存できません。")


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description="個人設定に従って TypeScript・JavaScript の依存・配置・責務を検査します。")
    cli.add_argument("root", type=Path, nargs="?", default=Path.cwd(), help="検査対象のルート（既定は現在地）")
    cli.add_argument("--config", type=Path, help="共有設定の未登録時に使う個人設定のパス")
    cli.add_argument("--require-shared", action="store_true", help="共有の個人設定が未登録なら停止する")
    cli.add_argument("--include-tests", action="store_true", help="テストや fake からの依存も調べる")
    cli.add_argument("--all", action="store_true", help="責務の目安を一つだけ超える箇所も表示する")
    cli.add_argument("--json", action="store_true", help="違反を JSON 配列で表示する")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--profile-dir", action="store_true", help="全ワークツリーで共有する個人設定の置き場所を表示")
    mode.add_argument("--status", action="store_true", help="検査せず規則ごとの設定を表示する")
    mode.add_argument("--base", metavar="REF", help="HEAD と REF の分岐点から作業コピーまでを比較する")
    mode.add_argument("--staged", action="store_true", help="HEAD とステージ済みの内容を比較する")
    mode.add_argument("--full", action="store_true", help="有効な規則の指摘をすべて表示する")
    cli.add_argument("--baseline", type=Path, help="保存済みの基準を使う。生成時は保存先を指定する")
    cli.add_argument("--generate-baseline", action="store_true", help="HEAD または --base の分岐点を基準として保存する")
    args = cli.parse_args()
    if args.base == "":
        cli.error("--base の比較元を指定してください。")
    if (args.staged or args.full or args.status or args.profile_dir) and (args.baseline or args.generate_baseline):
        cli.error("指定されたモードとベースラインの保存・読み込みは併用できません。")
    if args.base and args.baseline and not args.generate_baseline:
        cli.error("--base と --baseline は同時に比較元にできません。")
    root = args.root.resolve()
    if args.profile_dir:
        print(profile_folder(root))
        return 0
    if args.generate_baseline:
        check_generation_request()
    select_settings(root, args)
    policy = Policy(args.config)
    return run(root, policy, args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"検査を完了できませんでした。{error}", file=sys.stderr)
        sys.exit(2)
