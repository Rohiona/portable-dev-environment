"""Read Git objects without checking them out. Compare finding keys as a multiset."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile

from policy import IGNORED_DIRS, SOURCE_EXTENSIONS

VERSION = 1
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def git(root, *args, data=None):
    result = subprocess.run(
        ["git", "-C", str(root), *args], input=data, capture_output=True,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"git {args[0]} に失敗しました。{detail}")
    return result.stdout


def comparison_commit(root, ref=None):
    top = git(root, "rev-parse", "--show-toplevel").decode().rstrip("\n")
    if Path(top).resolve() != root:
        raise ValueError("比較には Git リポジトリのルートを指定してください。")
    head = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if not ref:
        return head
    other = git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    return merge_base(root, head, other, ref)


def merge_base(root, head, other, ref):
    bases = git(root, "merge-base", "--all", head, other).decode().splitlines()
    if len(bases) != 1:
        raise ValueError(f"{ref} との分岐点を一つに特定できません。")
    return bases[0]


def merge_heads(root, head):
    """Read the current worktree's MERGE_HEAD, including all octopus parents."""
    path = root / os.fsdecode(git(root, "rev-parse", "--git-path", "MERGE_HEAD")).removesuffix("\n")
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(mode):
        raise ValueError(f"MERGE_HEAD が通常のファイルではありません。{path}")
    parents = path.read_text(encoding="ascii").removesuffix("\n").split("\n")
    if any(len(oid) != len(head) or not COMMIT.fullmatch(oid) for oid in parents):
        raise ValueError(f"MERGE_HEAD のオブジェクト ID が不正です。{path}")
    return parents


def staged_counts(root, head, head_counts, inspect_commit):
    parents = merge_heads(root, head)
    if not parents:
        return head_counts
    cache = {head: head_counts}

    def at(commit):
        if commit not in cache:
            cache[commit] = counts(inspect_commit(commit))
        return cache[commit]

    existing = head_counts.copy()
    seen = set()
    for oid in parents:
        # MERGE_HEAD can name an annotated tag. Count its commit only once.
        parent = git(root, "rev-parse", "--verify", "--end-of-options", oid + "^{commit}").decode().strip()
        if parent in seen:
            raise ValueError(f"MERGE_HEAD に同じコミットが複数あります。{parent}")
        seen.add(parent)
        bases = git(root, "merge-base", "--all", head, parent).decode().splitlines()
        if not bases or any(not COMMIT.fullmatch(base) for base in bases):
            raise ValueError("MERGE_HEAD との分岐点を取得できません。")
        # In a criss-cross merge each key may peak at a different common ancestor.
        # Counter union takes that maximum. Subtraction keeps only positive increments.
        maxima = Counter()
        for base in bases:
            maxima |= at(base)
        existing.update(at(parent) - maxima)
    return existing


def profile_folder(root):
    """Use Git's common directory, shared by linked worktrees but not by clones."""
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().rstrip("\n")
    directory = Path(common).resolve(strict=True)
    label = directory.parent.name if directory.name == ".git" else directory.name
    slug = re.sub(r"[^a-zA-Z0-9._-]", "-", label)[:48] or "repo"
    key = hashlib.sha256(os.fsencode(directory)).hexdigest()[:20]
    return Path.home() / ".config/architecture-check" / f"{slug}-{key}"


def check_generation_request():
    if any(k in os.environ for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SANDBOX",
                                     "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")):
        raise ValueError("AI セッションではベースラインを生成できません。更新は利用者の端末で行ってください。")


def confirm_generation(path, commit, total):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("共有するベースラインは利用者の端末からのみ更新できます。")
    print(f"保存先 {path}\n基準 {commit}（{total} 件）\n保存する場合はコミット ID 全体を入力してください。", file=sys.stderr)
    if sys.stdin.readline().strip() != commit:
        raise ValueError("コミット ID が一致しないため保存を中止しました。")


class GitSnapshot:
    """An immutable list of blob IDs from a commit or the current index."""

    def __init__(self, root: Path, policy, commit: str | None):
        self.root = root
        self.blobs = {}
        self.files = []
        listing = (git(root, "ls-tree", "--full-tree", "-rz", commit) if commit
                   else git(root, "ls-files", "--stage", "-z"))
        for record in listing.split(b"\0"):
            if not record:
                continue
            metadata, filename = record.split(b"\t", 1)
            mode, second, third = metadata.decode().split()
            if commit is None and third != "0":
                raise ValueError("競合が残っているため、ステージ済みの内容を確定できません。")
            name = filename.decode()
            path = PurePosixPath(name)
            if set(path.parts).intersection(IGNORED_DIRS):
                continue
            inside = any(name.startswith(folder + "/") for folder in policy.sources)
            if mode not in ("100644", "100755"):
                if inside and not policy.external(name):
                    raise ValueError(f"検査範囲にリンクまたはサブモジュールがあります: {name}")
                continue
            self.blobs[name] = third if commit else second
            if inside and name.endswith(SOURCE_EXTENSIONS) and not policy.external(name):
                self.files.append(path.relative_to(policy.base).as_posix())
        self.files.sort()

    def texts(self, files, base):
        # Only read source contents here. Configs are loaded on demand by the resolver.
        ids = [self.blobs[str(PurePosixPath(base, file))] for file in files]
        if not ids:
            return
        data = git(self.root, "cat-file", "--batch", data="".join(oid + "\n" for oid in ids).encode())
        offset = 0
        for oid in ids:
            stop = data.index(b"\n", offset)
            actual, kind, size = data[offset:stop].decode().split()
            if actual != oid or kind != "blob":
                raise ValueError(f"Git のオブジェクトを読み取れません: {oid}")
            start = stop + 1
            end = start + int(size)
            if data[end:end + 1] != b"\n":
                raise ValueError(f"Git の読み取りが途中で終わりました: {oid}")
            yield data[start:end].decode("utf-8")
            offset = end + 1


def new_findings(results, existing, scopes):
    remaining = existing.copy()
    selected = []
    for item in results:
        key = tuple(item["key"])
        if scopes.get(item["rule"], "new") == "new" and remaining[key] > 0:
            remaining[key] -= 1
        else:
            selected.append(item)
    return selected


def counts(results):
    return Counter(tuple(item["key"]) for item in results)


def checksum(data):
    # Detect accidental changes. File write protection is a separate control.
    payload = {k: v for k, v in data.items() if k != "checksum"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def write_baseline(path, commit, fingerprint, existing):
    if path.is_symlink():
        raise ValueError(f"リンク先への書き込みはできません: {path}")
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(old, dict) or old.get("format") != "architecture-check":
            raise ValueError(f"既存ファイルがベースライン形式ではありません: {path}")
    entries = [{"key": list(key), "count": n} for key, n in sorted(existing.items())]
    data = {
        "format": "architecture-check", "version": VERSION,
        "commit": commit, "fingerprint": fingerprint, "entries": entries,
    }
    data["checksum"] = checksum(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def fingerprint(policy, include_tests, show_single):
    digest = hashlib.sha256()
    digest.update(json.dumps([policy.signature, include_tests, show_single], sort_keys=True).encode())
    scripts = Path(__file__).resolve().parent
    for file in sorted(scripts.iterdir()):
        if file.suffix in (".py", ".mjs"):
            digest.update(file.read_bytes())
    digest.update((scripts.parent / "package-lock.json").read_bytes())
    return digest.hexdigest()


def read_record(path, *, shared=False):
    if shared and (path.is_symlink() or path.resolve() != path or not path.is_file()):
        raise ValueError(f"共有のベースラインがないか、リンクになっています: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    invalid = ValueError(f"ベースラインを確認してください: {path}")
    if (not isinstance(data, dict) or data.get("format") != "architecture-check"
            or type(data.get("version")) is not int or data["version"] != VERSION
            or not isinstance(data.get("entries"), list) or not isinstance(data.get("fingerprint"), str)
            or not isinstance(data.get("commit"), str) or not COMMIT.fullmatch(data["commit"])):
        raise invalid
    if (shared or "checksum" in data) and data.get("checksum") != checksum(data):
        raise ValueError(f"ベースラインの内容が保存時と一致しません: {path}")
    result = Counter()
    for item in data["entries"]:
        if not isinstance(item, dict):
            raise invalid
        key, count = item.get("key"), item.get("count")
        if (not isinstance(key, list) or len(key) < 2 or not all(isinstance(k, str) for k in key)
                or type(count) is not int or count <= 0 or tuple(key) in result):
            raise invalid
        result[tuple(key)] = count
    return data, result


def load_baseline(path, fingerprint, *, shared=False):
    data, result = read_record(path, shared=shared)
    if data.get("fingerprint") != fingerprint:
        raise ValueError("検査本体、規則、または検査オプションが異なります。利用者に基準の確認を依頼してください。")
    return result
