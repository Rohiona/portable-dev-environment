#!/usr/bin/env python3
"""Check the proposed Git ref tips, even when HEAD or working files differ."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from baseline import COMMIT, GitSnapshot, fingerprint, git, load_baseline, new_findings
from check import fork_counts, inspect, select_settings
from comparison import read_comparison
from policy import Policy


def tips(root, lines):
    seen = set()
    for line in lines:
        fields = line.split()
        if len(fields) != 4:
            raise ValueError("Git が送る参照の一覧を読み取れません。")
        _, local_id, remote_ref, remote_id = fields
        if not (COMMIT.fullmatch(local_id) and COMMIT.fullmatch(remote_id) and len(local_id) == len(remote_id)):
            raise ValueError(f"送信対象のオブジェクト ID が不正です。{remote_ref}")
        if not local_id.strip("0"):
            continue  # A deletion has no new tree.
        commit = git(root, "rev-parse", "--verify", "--end-of-options", local_id + "^{commit}").decode().strip()
        if commit not in seen:
            seen.add(commit)
            yield remote_ref, commit


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description="送信する各参照の先端を共有の基準と照合します。")
    cli.add_argument("--require-shared", action="store_true", required=True)
    cli.set_defaults(config=None, baseline=None, include_tests=False, all=False)
    args = cli.parse_args()
    root = Path.cwd().resolve()
    updates = list(tips(root, sys.stdin))
    if not updates:
        return 0

    select_settings(root, args)
    policy = Policy(args.config)
    comparison = read_comparison(root, args, policy)
    cache = {}
    if not comparison:
        existing = load_baseline(args.baseline, fingerprint(policy, args.include_tests, args.all), shared=True)
    failed = False
    for ref, commit in updates:
        version = GitSnapshot(root, policy, commit)
        if not version.files:
            raise ValueError(f"{ref} {commit[:12]} に検査対象がありません。")
        if comparison:
            existing = fork_counts(root, policy, args, comparison, commit, cache)
        rows = new_findings(inspect(root, policy, args, version), existing, policy.scope)
        if rows:
            print(f"送信対象 {ref}  {commit[:12]}", file=sys.stderr)
        for row in rows:
            print(f'{row["file"]}:{row["line"]} [{row["severity"]}/{row["rule"]}] {row["message"]}', file=sys.stderr)
            if row["severity"] == "error":
                failed = True
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"送信前の検査を完了できませんでした。{error}", file=sys.stderr)
        sys.exit(2)
