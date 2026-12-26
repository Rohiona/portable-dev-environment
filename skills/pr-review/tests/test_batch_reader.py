"""Offline, synthetic checks for the read-only batch collector."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import batch
from prreview.core import Problem


def assert_rejected(run, request):
    try:
        batch.collect(run, request)
    except Problem:
        return
    raise AssertionError("invalid or oversized batch accepted")


def write(root, name, data):
    f = root / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    return f


def reading(run):
    root = run / "input"
    source = write(root, "repo/src/a.ts", b"1st\r\n\tfoo  \r\n\r\nfoo foo\nlast\nother\nend")
    write(root, "before/src/a.ts", "変更前\nfoo\n末尾\n".encode())
    write(root, "repo/src/b.ts", b"foo\n\tbar\n")
    write(root, "repo/src/empty.ts", b"")
    write(root, "repo/app.ts", b"foo|bar\n")
    write(root, "desc.md", b"hello\nfoo\n")
    request = {
        "read": [
            "repo/src/a.ts:1",
            "repo/src/a.ts:2-3",
            "repo/src/a.ts:7-",
            "desc.md",
            "before/src/a.ts:2-",
            "repo/src/a.ts:1-3",
        ],
        "search": [
            {"pattern": "foo", "paths": ["repo/src", "repo/src/a.ts", "before"], "context": 1}
        ],
    }
    before = source.stat()
    expected = [
        '検索 1 "foo"　4行一致、3/4ファイル',
        "===== before/src/a.ts:1-3",
        "1 変更前",
        "2 foo",
        "3 末尾",
        "===== desc.md:1-2",
        "1 hello",
        "2 foo",
        "===== repo/src/a.ts:1-5",
        "1 1st",
        "2 \tfoo  ",
        "3 ",
        "4 foo foo",
        "5 last",
        "===== repo/src/a.ts:7-7",
        "7 end",
        "===== repo/src/b.ts:1-2",
        "1 foo",
        "2 \tbar",
    ]
    for _ in range(2):
        assert batch.collect(run, request) == (expected, [])
    # Splitting the same files into smaller blocks must not change the result.
    with patch.object(batch, "MAX_FILE", 38):
        assert batch.collect(run, request) == (expected, [])
    assert source.stat().st_mtime_ns == before.st_mtime_ns
    lines, warnings = batch.collect(
        run,
        {
            "read": ["repo/src/a.ts:1"],
            "search": [
                {"pattern": "1st", "paths": ["repo/src/a.ts"], "context": 1},
                {"pattern": "foo", "paths": ["repo/src/a.ts"], "context": 1},
            ],
        },
    )
    assert not warnings and lines[2:] == expected[8:14], lines
    lines, warnings = batch.collect(
        run,
        {
            "search": [
                {"pattern": "foo|bar"},
                {"pattern": "NO MATCH"},
                {"pattern": "hello", "paths": ["desc.md"]},
            ],
        },
    )
    assert not warnings
    assert lines == [
        '検索 1 "foo|bar"　1行一致、1/4ファイル',
        '検索 2 "NO MATCH"　0行一致、0/4ファイル',
        '検索 3 "hello"　1行一致、1/1ファイル',
        "===== desc.md:1-1",
        "1 hello",
        "===== repo/app.ts:1-1",
        "1 foo|bar",
    ]
    long = "あ" * 20_000 + "   "
    write(root, "repo/long.txt", long.encode())
    assert batch.collect(run, {"read": ["repo/long.txt"]}) == (
        ["===== repo/long.txt:1-1", "1 " + long],
        [],
    )


def diagnostics(run):
    lines, warnings = batch.collect(
        run,
        {
            "read": [
                "repo/src/a.ts:5-99",
                "repo/src/a.ts:0",
                "repo/src/a.ts:12-",
                "repo/src/a.ts:6-5",
                "repo/src/empty.ts",
                "before/no.ts",
                "repo/src/a.ts:abc",
                None,
                "repo/src/a.ts:" + "9" * 5000,
            ],
            "search": [
                {"pattern": "z", "paths": ["repo/missing"]},
                {"pattern": ""},
                {"pattern": "bad", "context": True},
                {"pattern": "x", "paths": "repo"},
                {"pattern": "x", "regex": 1},
                None,
                {"pattern": "x", "shell": "y"},
                {"pattern": "\n"},
                {"pattern": "x" * 1025},
                {"pattern": "x", "context": 201},
            ],
        },
    )
    assert lines == [
        '検索 1 "z"　0行一致、0/0ファイル',
        "===== repo/src/a.ts:5-7",
        "5 last",
        "6 other",
        "7 end",
    ]
    assert len(warnings) == 19, warnings
    assert any("99" in w and "全7行" in w for w in warnings)
    assert any("全0行" in w for w in warnings)
    assert any("before/no.ts" in w for w in warnings)
    for request in (
        None,
        [],
        {},
        {"read": True},
        {"search": {}},
        {"read": [], "search": []},
        {"write": ["repo/src/a.ts"]},
        {"read": ["repo/app.ts"] * 129},
        {"search": [{"pattern": "x"}] * 25},
        {"search": [{"pattern": "x", "paths": ["repo"] * 129}]},
    ):
        assert_rejected(run, request)
    with patch.object(batch, "MAX_OUTPUT", 12):
        assert_rejected(run, {"read": ["repo/app.ts"]})
    with patch.object(batch, "MAX_LINES", 1):
        assert_rejected(run, {"search": [{"pattern": "foo"}]})
    with patch.object(batch, "MAX_ENTRIES", 1):
        assert_rejected(run, {"search": [{"pattern": "foo"}]})


def regex(run):
    q = {"pattern": "^foo|^\\tbar$", "regex": True, "paths": ["repo/src"]}
    req = {
        "search": [q, {"pattern": "[", "regex": True}, {"pattern": "hello", "paths": ["desc.md"]}]
    }
    if shutil.which("rg"):
        lines, warnings = batch.collect(run, req)
        assert len(warnings) == 1 and "search 2" in warnings[0], warnings
        assert "3行一致、2/3ファイル" in lines[0] and "未完了" in lines[1], lines
        assert lines[3:] == [
            "===== desc.md:1-1",
            "1 hello",
            "===== repo/src/a.ts:4-4",
            "4 foo foo",
            "===== repo/src/b.ts:1-2",
            "1 foo",
            "2 \tbar",
        ]
        lines, warnings = batch.collect(
            run, {"search": [{"pattern": "^$", "regex": True, "paths": ["repo/src"]}]}
        )
        assert not warnings and lines[1:] == ["===== repo/src/a.ts:3-3", "3 "]
    for reason in [FileNotFoundError(), subprocess.TimeoutExpired("rg", 3)]:
        with patch.object(batch.subprocess, "run", side_effect=reason) as child:
            lines, warnings = batch.collect(run, req)
            assert len(warnings) == 2 and "1 hello" in lines
            args, kwargs = child.call_args
            assert "--no-config" in args[0] and args[0][-2:] == ["--", "-"]
            assert not kwargs.get("shell") and kwargs["timeout"] <= 3
            assert "RIPGREP_CONFIG_PATH" not in kwargs["env"]


def safety(run):
    root = run / "input"
    outside = write(run, "outside/leaf.ts", b"FORBIDDEN\n")
    (root / "repo/linked.ts").symlink_to(outside)
    (root / "repo/tree").symlink_to(outside.parent, target_is_directory=True)
    (root / "repo/inside.ts").symlink_to(root / "repo/app.ts")
    os.link(outside, root / "repo/hard.ts")
    os.mkfifo(root / "repo/pipe.ts")
    for name in ["repo/vendor/leaf.ts", "repo/dist/x.ts", "repo/bad.bin", "meta.json"]:
        write(root, name, b"FORBIDDEN\n")
    write(root, "repo/nul.ts", b"FORBIDDEN\0")
    write(root, "repo/invalid.ts", b"FORBIDDEN\n\xff")
    write(root, "repo/big.ts", b"FORBIDDEN" + b"A" * batch.MAX_FILE)
    paths = [
        "repo/linked.ts",
        "repo/inside.ts",
        "repo/tree/leaf.ts",
        "repo/hard.ts",
        "repo/pipe.ts",
        "repo/vendor/leaf.ts",
        "repo/dist/x.ts",
        "repo/bad.bin",
        "repo/nul.ts",
        "repo/invalid.ts",
        "repo/big.ts",
        "repo/../../outside/leaf.ts",
        str(outside),
        "repo//app.ts",
        "repo/./app.ts",
        "repo/../meta.json",
        "repo/\\app.ts",
        "repo/\x00.txt",
        "meta.json",
        "repo/.git/a.ts",
        "repo/.env.sample",
        "repo/auth.json",
        "repo/credentials.json",
    ]
    for path in paths:
        lines, warnings = batch.collect(run, {"read": [path]})
        assert not lines and warnings, (path, lines, warnings)
    lines, warnings = batch.collect(
        run,
        {
            "search": [{"pattern": "FORBIDDEN", "paths": [*paths, "repo"]}],
            "read": ["repo/app.ts"],
        },
    )
    assert warnings and "0行一致" in lines[0]
    assert lines[1:] == ["===== repo/app.ts:1-1", "1 foo|bar"]
    (root / "desc.md").unlink()
    (root / "desc.md").symlink_to(outside)
    lines, warnings = batch.collect(run, {"read": ["desc.md", "repo/app.ts"]})
    assert warnings and lines == ["===== repo/app.ts:1-1", "1 foo|bar"]
    nested = run / "nested"
    (nested / "input").mkdir(parents=True)
    (nested / "input/repo").symlink_to(outside.parent, target_is_directory=True)
    lines, warnings = batch.collect(
        nested,
        {
            "read": ["repo/leaf.ts"],
            "search": [{"pattern": "FORBIDDEN"}],
        },
    )
    assert warnings and "0行一致" in lines[0] and len(lines) == 1
    linked = run / "linked"
    linked.mkdir()
    (linked / "input").symlink_to(root, target_is_directory=True)
    assert_rejected(linked, {"read": ["repo/app.ts"]})


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run = Path(tmp)
        reading(run)
        diagnostics(run)
        regex(run)
        safety(run)
    print("OK")
