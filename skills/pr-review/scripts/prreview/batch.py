"""Read and search only the selected text in a review's immutable input."""

from bisect import bisect_left
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from .core import Problem, require
from .snapshot import EXCLUDE, MAX_FILE, MAX_TREE, PRIVATE, SENSITIVE, allowed

MAX_LINES = 100_000
MAX_OUTPUT = 8 * 1024 * 1024
MAX_ENTRIES = 50_000
TOO_LARGE = "読み出す量が上限を超えます。パス、行範囲、検索語を絞ってください。"
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@dataclass
class Search:
    index: int
    pattern: str
    paths: tuple[str, ...]
    context: int
    regex: bool
    scanned: int = 0
    hits: int = 0
    files: int = 0
    failed: bool = False


def _valid(name, *, directory=False):
    if not isinstance(name, str) or len(name) > 4096 or not name.isprintable():
        return False
    if name == "desc.md":
        return True
    side, sep, path = name.partition("/")
    if side not in ("repo", "before"):
        return False
    if not sep:
        return directory
    if not directory:
        return allowed(path)
    return (
        path == path.strip()
        and not any(p in ("", ".", "..") for p in path.split("/"))
        and "\\" not in path
        and ":" not in path
        and not PRIVATE.search(path)
        and not EXCLUDE.search(path)
    )


def _parse(payload, warnings):
    require(
        isinstance(payload, dict) and not payload.keys() - {"read", "search"},
        "read と search のみ指定できます。",
    )
    reads, queries = payload.get("read", []), payload.get("search", [])
    require(
        isinstance(reads, list) and isinstance(queries, list) and (reads or queries),
        "read または search を空でない配列で指定してください。",
    )
    require(len(reads) <= 128 and len(queries) <= 24, "read は128件、search は24件までです。")
    refs, searches = defaultdict(list), []
    for i, ref in enumerate(reads, 1):
        name, sep, spec = ref.partition(":") if isinstance(ref, str) else ("", "", "")
        if not _valid(name):
            warnings.append(f"read {i}　このパスは参照できません。")
            continue
        if sep and not re.fullmatch(r"[0-9]{1,9}(?:-[0-9]{0,9})?", spec):
            warnings.append(f"read {i}　{name} の行指定は :7、:1-45、:5- の形式です。")
            continue
        first, dash, last = spec.partition("-")
        a = int(first or 1)
        b = int(last) if last else (a if sep and not dash else None)
        refs[name].append((i, a, b))
    total = 0
    for i, obj in enumerate(queries, 1):
        if not isinstance(obj, dict) or obj.keys() - {"pattern", "paths", "context", "regex"}:
            warnings.append(
                f"search {i}　pattern、paths、context、regex の指定を確認してください。"
            )
            continue
        pattern, paths = obj.get("pattern"), obj.get("paths", ["repo"])
        context, regex = obj.get("context", 0), obj.get("regex", False)
        if not (
            isinstance(pattern, str)
            and 1 <= len(pattern) <= 1024
            and not re.search(r"[\x00\r\n\ud800-\udfff]", pattern)
            and type(context) is int
            and 0 <= context <= 200
            and isinstance(regex, bool)
            and isinstance(paths, list)
            and paths
        ):
            warnings.append(
                f"search {i}　検索語は1〜1024文字の1行、context は0〜200の整数、"
                "regex は真偽値、paths は空でない配列です。"
            )
            continue
        total += len(paths)
        require(total <= 128, "検索先は合計128件までです。")
        valid = [p for p in paths if _valid(p, directory=True)]
        scopes = tuple(dict.fromkeys(valid))
        if len(valid) != len(paths):
            warnings.append(f"search {i}　参照できないパスがあります。")
        if scopes:
            searches.append(Search(i, pattern, scopes, context, regex))
    return refs, searches


@contextmanager
def _directory(root, path):
    # Resolve one component at a time. O_NOFOLLOW on the leaf alone is insufficient.
    fd = os.dup(root)
    try:
        for part in path.split("/") if path else ():
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _input(run):
    try:
        fd = os.open(run, DIRECTORY)
        try:
            with _directory(fd, "input") as root:
                yield root
        finally:
            os.close(fd)
    except OSError as exc:
        raise Problem("このレビューの資料を開けません。") from exc


def _files(root, searches, warnings):
    pending = {p for q in searches for p in q.paths}
    seen, files = set(), set()
    visited = 0
    while pending:
        name = pending.pop()
        seen.add(name)
        parent, _, leaf = name.rpartition("/")
        try:
            with _directory(root, parent) as fd:
                info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and _valid(name):
                    files.add(name)
                elif stat.S_ISDIR(info.st_mode) and name != "desc.md":
                    with _directory(fd, leaf) as folder, os.scandir(folder) as entries:
                        for entry in entries:
                            child = f"{name}/{entry.name}"
                            visited += 1
                            require(visited <= MAX_ENTRIES, TOO_LARGE)
                            if not _valid(child, directory=True):
                                warnings.append("検索先に対象外のパスがあります。")
                            elif entry.is_file(follow_symlinks=False) and _valid(child):
                                files.add(child)
                            elif child not in seen:
                                pending.add(child)
                else:
                    warnings.append(f"{name}　対象の通常ファイルではありません。")
        except OSError:
            warnings.append(f"{name}　検索先が存在しないか、参照できません。")
    return files


def _content(root, name):
    parent, _, leaf = name.rpartition("/")
    with _directory(root, parent) as fd:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if not stat.S_ISREG(os.stat(leaf, dir_fd=fd, follow_symlinks=False).st_mode):
            raise OSError
        with os.fdopen(os.open(leaf, flags, dir_fd=fd), "rb") as src:
            info = os.fstat(src.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
                raise OSError
            data = src.read(MAX_FILE + 1)
    if len(data) != info.st_size or b"\0" in data or SENSITIVE.search(data):
        raise OSError
    data.decode("utf8")  # Validate the entire file, including unselected lines.
    data = data.replace(b"\r\n", b"\n")
    return data if not data or data.endswith(b"\n") else data + b"\n"


def _chunks(root, names, warnings):
    total, size, chunk = 0, 0, {}
    for name in sorted(names):
        try:
            data = _content(root, name)
        except (OSError, UnicodeError):
            warnings.append(f"{name}　ファイルが存在しないか、参照できません。")
            continue
        if chunk and (size + len(data) > MAX_FILE or len(chunk) >= 1024):
            yield chunk
            size, chunk = 0, {}
        chunk[name] = data
        size += len(data)
        total += len(data)
        require(total <= 2 * MAX_TREE + MAX_FILE + MAX_ENTRIES, TOO_LARGE)
    if chunk:
        yield chunk


def _numbers(query, data, deadline):
    if not query.regex:
        term = query.pattern.encode()
        start = number = 0
        while (at := data.find(term, start)) >= 0:
            number += data.count(b"\n", start, at) + 1
            yield number
            start = data.index(b"\n", at) + 1
        return
    # rg only sees a bounded block of validated lines on stdin. No path discovery,
    # ignore files, user config, plugins, multiline or backtracking engine.
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired("rg", 0)
    path = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p)) or os.defpath
    result = subprocess.run(
        [
            "rg",
            "--no-config",
            "--engine",
            "default",
            "--threads",
            "1",
            "--text",
            "--regex-size-limit",
            "4M",
            "--dfa-size-limit",
            "4M",
            "--encoding",
            "none",
            "--color",
            "never",
            "--no-heading",
            "--no-filename",
            "--line-number",
            "-e",
            query.pattern,
            "--",
            "-",
        ],
        env={"PATH": path},
        timeout=min(3, remaining),
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise ValueError
    for line in BytesIO(result.stdout):
        yield int(line.partition(b":")[0])


def _search(query, chunk, counts, ranges, warnings, deadline):
    prefixes = tuple(p + "/" for p in query.paths)
    names = [p for p in chunk if p in query.paths or p.startswith(prefixes)]
    if not names or query.failed:
        return
    # Every file has a final LF. Map block line numbers back to their own file
    # before expanding context so context never crosses a file boundary.
    ends = []
    total = 0
    for name in names:
        total += counts[name]
        ends.append(total)
    data = b"".join(chunk[name] for name in names)
    previous = None
    try:
        for n in _numbers(query, data, deadline):
            i = bisect_left(ends, n)
            name = names[i]
            local = n - (ends[i - 1] if i else 0)
            ranges[name].append(
                (max(1, local - query.context), min(counts[name], local + query.context))
            )
            query.hits += 1
            query.files += name != previous
            previous = name
            require(query.hits <= MAX_LINES, TOO_LARGE)
        query.scanned += len(names)
        # Repeated searches must not multiply retained ranges for the same source.
        for name in names:
            if name in ranges:
                ranges[name] = _merged(ranges[name])
        require(sum(map(len, ranges.values())) <= MAX_LINES, TOO_LARGE)
        return
    except subprocess.TimeoutExpired:
        reason = "正規表現の検索が時間切れになりました。"
    except OSError:
        reason = "正規表現の検索には rg が必要です。"
    except ValueError:
        reason = "正規表現を処理できません。rg の通常の構文とサイズを確認してください。"
    query.failed = True
    warnings.append(f"search {query.index}　{reason}")


def _merged(spans):
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def _evidence(chunk, refs, searches, warnings, deadline):
    counts = {p: data.count(b"\n") for p, data in chunk.items()}
    ranges = defaultdict(list)
    for q in searches:
        _search(q, chunk, counts, ranges, warnings, deadline)
    for name, data in chunk.items():
        count = counts[name]
        for i, a, b in refs.get(name, ()):
            if not count:
                warnings.append(f"read {i}　{name} は空のファイルです（全0行）。")
                continue
            if not 1 <= a <= count or (b is not None and b < a):
                warnings.append(f"read {i}　{name} は全{count}行です。範囲外です。")
                continue
            if b is not None and b > count:
                warnings.append(
                    f"read {i}　{name} は全{count}行です。終了行を{b}から{count}に短縮しました。"
                )
            ranges[name].append((a, min(b or count, count)))
        if name not in ranges:
            continue
        stream = enumerate(BytesIO(data), 1)
        for a, b in _merged(ranges[name]):
            yield f"===== {name}:{a}-{b}"
            for n, line in stream:
                if n >= a:
                    yield f"{n} {line[:-1].decode()}"
                if n == b:
                    break


def collect(run: Path, payload: dict) -> tuple[list[str], list[str]]:
    """Return unpaginated logical lines and separate diagnostics, without writing."""
    warnings, output = [], []
    refs, searches = _parse(payload, warnings)
    size = 0
    with _input(run) as root:
        names = _files(root, searches, warnings) | refs.keys()
        deadline = time.monotonic() + 30
        for chunk in _chunks(root, names, warnings):
            for line in _evidence(chunk, refs, searches, warnings, deadline):
                size += len(line.encode()) + 1
                output.append(line)
                require(size <= MAX_OUTPUT and len(output) <= MAX_LINES, TOO_LARGE)
    summary = []
    for q in searches:
        label = json.dumps(q.pattern, ensure_ascii=False)
        status = "（未完了）" if q.failed else ""
        summary.append(
            f"検索 {q.index} {label}　{q.hits}行一致、{q.files}/{q.scanned}ファイル{status}"
        )
    return summary + output, sorted(set(warnings))
