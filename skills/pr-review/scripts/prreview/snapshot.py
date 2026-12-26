"""Immutable, selected text blobs from two Git trees. Never checks out the PR."""

from pathlib import Path, PurePosixPath
from contextlib import contextmanager
import json
import os
import re
import subprocess
import tempfile

from .core import Problem, atomic, digest, require, run_child

MAX_FILE = 2 * 1024 * 1024
MAX_TREE = 160 * 1024 * 1024
ALLOWED = set(
    "ts tsx mts cts js jsx mjs cjs json md mdx yml yaml tf sql css scss html toml sh py rb go rs java kt php swift vue svelte graphql gql proto dart cs txt".split()
)
PRIVATE = re.compile(
    r"(?i)(^|/)(?:\.git(?:/|$)|\.env|\.ssh(?:/|$)|\.aws(?:/|$)|\.kube(?:/|$)|\.codex(?:/|$)|\.claude(?:/|$)|\.netrc$|\.npmrc$|\.pypirc$|\.git-credentials$|[^/]*\.env(?:\.|$)|[^/]*\.(?:key|pem|pfx|p12)$|credentials[^/]*\.json$|service-account[^/]*\.json$|application_default_credentials\.json$|(?:auth|tokens?|secrets?|private-key|service_account[^/]*)\.(?:json|ya?ml|toml)$)"
)
EXCLUDE = re.compile(
    r"(?i)(^|/)(node_modules|vendor|\.next|dist|build|coverage|__pycache__)(/|$)|(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lock)$"
)
SENSITIVE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{30,}|(?:sk-proj-|sk-ant-api)[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}"
)
HASH = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")


def allowed(path):
    parts = path.split("/")
    return bool(
        path
        and path.isprintable()
        and path == path.strip()
        and not any(part in (".", "..", "") for part in parts)
        and "\\" not in path
        and ":" not in path
        and not PRIVATE.search(path)
        and not EXCLUDE.search(path)
        and (
            PurePosixPath(path).suffix[1:].lower() in ALLOWED
            or path in ("firebase/firestore.rules", "firebase/storage.rules", ".tflint.hcl")
        )
    )


def check_project(folder):
    folder = folder.expanduser().resolve(strict=True)
    require(folder.is_dir(), "Gitリポジトリの場所を指定してください。")
    rules = Path.home() / ".claude/hooks/private-terms.txt"
    if rules.is_file():
        # Never display this file or put any of its contents in a run.
        blocked = {
            line.strip().casefold()
            for line in rules.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        require(
            not any(part.casefold() in blocked for part in folder.parts),
            "この作業対象は利用できません。",
        )
    return folder


def named_project(value):
    return bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", str(value)))


def project_folder(value):
    # Bare names under ~/Projects work from any directory. Explicit paths keep their meaning.
    if not named_project(value):
        return check_project(Path(value))
    expected = Path.home() / "Projects" / str(value)
    require(
        expected.is_dir(), f"{value} の作業フォルダがありません。--repo にパスを指定してください。"
    )
    return check_project(expected)


def git_cmd(folder, *args):
    return [
        "git",
        "--no-lazy-fetch",
        "--no-replace-objects",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.quotePath=false",
        "-c",
        "diff.external=",
        "-C",
        str(folder),
        *args,
    ]


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_"))}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
    return env


def git(folder, *args):
    return run_child(git_cmd(folder, *args), env=git_env(), seconds=120)


def rev(folder, name):
    require(name and not name.startswith("-") and "\0" not in name, "版の指定が無効です。")
    try:
        oid = (
            git(folder, "rev-parse", "--verify", "--end-of-options", name + "^{commit}")
            .decode()
            .strip()
        )
    except Problem as exc:
        raise Problem(
            "指定したコミットがローカルにありません。PRなら --fetch で隔離取得できます。"
        ) from exc
    require(HASH.fullmatch(oid), "コミットを特定できません。")
    return oid


def github_name(folder):
    try:
        u = git(folder, "remote", "get-url", "origin").decode().strip()
    except Problem as exc:
        raise Problem("GitHub origin を確認できません。ローカル版を指定できます。") from exc
    m = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?",
        u,
    )
    require(
        m and not any(x in (".", "..") for x in m[1].split("/")),
        "GitHub の origin を特定できません。",
    )
    return m[1]


def pr_info(folder, number, expected_name=None):
    require(number > 0, "正のPR番号が必要です。")
    name = github_name(folder)
    if expected_name is not None:
        require(name.rsplit("/", 1)[-1] == expected_name, "リポジトリ名と origin が一致しません。")
    try:
        pr = json.loads(
            run_child(
                [
                    "gh",
                    "pr",
                    "view",
                    str(number),
                    "--repo",
                    name,
                    "--json",
                    "title,body,number,baseRefOid,headRefOid,baseRefName",
                ],
                cwd=folder,
                env={
                    **os.environ,
                    "GH_PROMPT_DISABLED": "1",
                    "GH_HOST": "github.com",
                    "GH_NO_UPDATE_NOTIFIER": "1",
                },
            )
        )
    except Problem as exc:
        raise Problem("PR情報を取得できません。接続・閲覧権限・番号を確認してください。") from exc
    require(
        pr.get("number") == number
        and all(HASH.fullmatch(pr[k]) for k in ("baseRefOid", "headRefOid")),
        "PRの番号または版を確認できません。",
    )
    return {**pr, "name": name}


@contextmanager
def resolve_source(args):
    folder = project_folder(args.repo)
    top = Path(git(folder, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    require(
        folder == top,
        "作業フォルダの直下から、または --repo でリポジトリのルートを指定してください。",
    )
    if args.pr is not None:
        require(
            not any([args.base, args.head, args.title, args.description]),
            "PRとローカルの版・説明は同時に指定できません。",
        )
        pr = pr_info(folder, args.pr, args.repo if named_project(args.repo) else None)
        info = dict(
            number=args.pr,
            project=pr["name"],
            title=pr["title"],
            base_tip=pr["baseRefOid"],
            head=pr["headRefOid"],
            description=pr.get("body") or "",
        )
    else:
        require(args.base and not args.fetch, "ローカルの比較には --base が必要です。")
        info = dict(
            number=None,
            project=folder.name,
            title=args.title or "ローカルの変更",
            base_tip=rev(folder, args.base),
            head=rev(folder, args.head or "HEAD"),
            description=args.description or "",
        )
    require(
        not SENSITIVE.search((info["title"] + info["description"]).encode()),
        "説明に機密値の可能性のある内容があります。取り込みを中止しました。",
    )
    with tempfile.TemporaryDirectory(prefix="pr-objects-") as tmp:
        src = folder
        try:
            for k in ("base_tip", "head"):
                rev(folder, info[k])
            base = git(folder, "merge-base", info["base_tip"], info["head"]).decode().strip()
        except Problem:
            require(
                args.pr and args.fetch,
                "比較に必要な履歴がありません。GitHub PR では --fetch で元のリポジトリを変えずに取得できます。",
            )
            src = Path(tmp)
            git(src, "init", "--quiet", "--bare")
            # Use existing objects without writing to the working repository.
            objects = (
                git(folder, "rev-parse", "--path-format=absolute", "--git-path", "objects")
                .decode()
                .strip()
            )
            require("\n" not in objects, "Gitの保存先を特定できません。")
            (src / "objects/info/alternates").write_text(objects + "\n")
            git(
                src,
                "fetch",
                "--no-recurse-submodules",
                "--no-tags",
                "--no-write-fetch-head",
                "https://github.com/" + info["project"] + ".git",
                info["base_tip"],
                info["head"],
            )
            base = git(src, "merge-base", info["base_tip"], info["head"]).decode().strip()
        require(HASH.fullmatch(base), "共通の起点がありません。")
        info["base"] = base
        yield src, info


def entries(folder, oid):
    out = {}
    for item in git(folder, "ls-tree", "-rlz", "--full-tree", oid).split(b"\0"):
        if not item:
            continue
        desc, bname = item.split(b"\t", 1)
        mode, kind, sha, n = desc.split()
        name = bname.decode("utf-8", "surrogateescape")
        size = int(n) if n.isdigit() else 0
        out[name] = (sha, mode, size)
    return out


def copy_blobs(folder, items, dst):
    good = {}
    total = 0
    dst.mkdir(parents=True)
    with subprocess.Popen(
        git_cmd(folder, "cat-file", "--batch"),
        env=git_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as g:
        try:
            for f, (sha, mode, n) in items.items():
                if not allowed(f) or mode not in (b"100644", b"100755") or n > MAX_FILE:
                    continue
                total += n
                require(total <= MAX_TREE, "資料の合計が上限を超えました。範囲を絞ってください。")
                g.stdin.write(sha + b"\n")
                g.stdin.flush()
                require(
                    g.stdout.readline().strip().split() == [sha, b"blob", str(n).encode()],
                    "必要なファイルを Git オブジェクトから読み出せません。",
                )
                data = g.stdout.read(n)
                require(
                    len(data) == n and g.stdout.read(1) == b"\n",
                    "ファイルの取得が途中で終わりました。",
                )
                if b"\0" in data or SENSITIVE.search(data):
                    continue
                try:
                    data.decode("utf8")
                except UnicodeDecodeError:
                    continue
                target = dst / f
                target.parent.mkdir(parents=True, exist_ok=True)
                require(not target.exists(), "同じファイル名が複数あります。")
                target.write_bytes(data)
                good[f] = sha.decode()
        finally:
            g.stdin.close()
            g.stdout.close()
            g.wait(timeout=5)
    require(g.returncode == 0, "Gitの読み取り中にエラーがありました。")
    return good


def snapshot(folder, info, out):
    """Compare whole commits, leaving untracked and dirty changes untouched."""
    a, b = entries(folder, info["base"]), entries(folder, info["head"])
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    require(changed, "指定範囲に変更がありません。")
    before = copy_blobs(folder, a, out / "before")
    after = copy_blobs(folder, b, out / "repo")
    files = [f for f in changed if (f not in a or f in before) and (f not in b or f in after)]
    require(files, "対象の変更に、レビュー可能なテキストファイルがありません。")
    ancestors = {str(parent) for f in changed for parent in PurePosixPath(f).parents}
    # Git accepts a file path as a directory pathspec on the other side. Exclude such
    # ambiguous transitions so an excluded child cannot accidentally enter a patch.
    files = [f for f in files if f not in ancestors]
    require(files, "ファイルとディレクトリの入れ替えのみで、単独に扱える差分がありません。")
    # Produce patches only for paths that passed the same checks on both revisions.
    pieces = []
    for i in range(0, len(files), 128):
        piece = git(
            folder,
            "--literal-pathspecs",
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--ignore-submodules=all",
            "--unified=6",
            info["base"],
            info["head"],
            "--",
            *files[i : i + 128],
        )
        pieces.append(piece)
    patch = b"".join(pieces)
    require(not SENSITIVE.search(patch), "差分に機密値の可能性のある内容があるため停止しました。")
    (out / "diff.patch").write_bytes(patch)
    (out / "desc.md").write_text(info["description"], encoding="utf-8")
    meta = {k: v for k, v in info.items() if k != "description"}
    meta.update(
        {
            "changed": files,
            "excluded": len(changed) - len(files),
            "description_sha256": digest(info["description"].encode()),
            "patch_sha256": digest(patch),
        }
    )
    atomic(out / "meta.json", meta)
    return meta
