"""Disposable lockfile controls. No project paths, commands, credentials or URLs are accepted."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

VERSION = re.compile(r"v?([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6})")
NATIVE = {
    b"\x7fELF",
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xca\xfe\xba\xbe",
    b"\xca\xfe\xba\xbf",
}
CASES = (
    ("baseline", False, False),
    ("unchanged", False, True),
    ("write", True, False),
    ("frozen", True, True),
)


def _parse(value):
    match = VERSION.fullmatch(value.strip()) if isinstance(value, str) else None
    return match[1] if match else None


def _installed(root):
    if root.is_dir():
        versions = [p for p in root.iterdir() if _parse(p.name)]
        yield from sorted(
            versions, key=lambda p: tuple(map(int, _parse(p.name).split("."))), reverse=True
        )


def _candidates(kind, version):
    # Never invoke a version-manager shim or search the target's PATH.
    home = Path.home()
    local = home / ".local/share/mise/installs"
    system = [Path("/opt/homebrew"), Path("/usr/local"), Path("/usr")]
    if kind == "terraform":
        for root in (
            home / ".config/tfenv/versions",
            home / ".tfenv/versions",
            local / "terraform",
        ):
            for prefix in _installed(root):
                if not version or _parse(prefix.name) == version:
                    yield (prefix / "terraform",)
                    yield (prefix / "bin/terraform",)
        for prefix in system:
            yield (prefix / "bin/terraform",)
    else:
        for root in (local / "node", home / ".nvm/versions/node"):
            for prefix in _installed(root):
                yield (prefix / "bin/node", prefix / "lib/node_modules/npm/bin/npm-cli.js")
        for prefix in system:
            yield (prefix / "bin/node", prefix / "lib/node_modules/npm/bin/npm-cli.js")
        yield (Path("/usr/bin/node"), Path("/usr/share/nodejs/npm/bin/npm-cli.js"))


def _run(executable, args, cwd, env):
    p = subprocess.run(
        [*executable, *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=5,
    )
    # No process output is persisted. Keep locale-dependent text out of comparisons.
    return (
        p.returncode,
        p.stdout[:16384].decode("utf8", "replace"),
        p.stderr[:4096].decode("utf8", "replace"),
    )


def _identify(kind, required, root, env):
    for command in _candidates(kind, required):
        if not all(p.is_file() for p in command) or not os.access(command[0], os.X_OK):
            continue
        with command[0].open("rb") as binary:
            if binary.read(4) not in NATIVE:
                continue
        if kind == "terraform":
            code, text, _ = _run(command, ["version", "-json"], root, env)
            meta = json.loads(text)
            version = _parse(meta["terraform_version"])
            platform = meta["platform"]
            if not re.fullmatch(r"[a-z0-9]+_[a-z0-9]+", platform):
                continue
            detail = {"platform": platform}
        else:
            code, text, _ = _run(command, ["--version"], root, env)
            version = _parse(text)
            node_code, node, _ = _run(command[:1], ["--version"], root, env)
            if node_code or not _parse(node):
                continue
            detail = {"node_version": _parse(node)}
        if not code and version:
            return command, version, detail
    return None, None, {}


def _terraform(root, dest, names, frozen, detail):
    mirror = root / "mirror"
    declarations = []
    for name in names:
        address = "localhost.localdomain/sample/" + name
        directory = mirror / address / "1.0.0" / detail["platform"]
        directory.mkdir(parents=True, exist_ok=True)
        # 'init' needs only the package layout. No executable provider is present.
        (directory / f"terraform-provider-{name}_v1.0.0").touch(mode=0o600)
        declarations.append(f'    {name} = {{ source = "{address}", version = "=1.0.0" }}')
    text = "terraform {\n  required_providers {\n" + "\n".join(declarations) + "\n  }\n}\n"
    (dest / "main.tf").write_text(text)
    args = ["init", "-backend=false", "-input=false", "-no-color", f"-plugin-dir={mirror}"]
    if frozen:
        args.append("-lockfile=readonly")
    return dest / ".terraform.lock.hcl", args


def _npm(root, dest, names, frozen, detail):
    deps = {}
    for name in names:
        package = root / name
        package.mkdir(exist_ok=True)
        (package / "package.json").write_text(json.dumps(dict(name=name, version="1.0.0")))
        deps[name] = "file:../" + name
    manifest = dict(name="fixture", version="1.0.0", private=True, dependencies=deps)
    (dest / "package.json").write_text(json.dumps(manifest))
    return dest / "package-lock.json", [
        "ci" if frozen else "install",
        "--offline",
        "--ignore-scripts",
        "--no-fund",
        "--no-audit",
        "--workspaces=false",
    ]


def _trial(kind, command, root, env, result):
    baseline = b""
    records = result["observations"]
    setup = _terraform if kind == "terraform" else _npm
    for label, changed, frozen in CASES:
        dest = root / label
        dest.mkdir()
        names = ["first", "second"] if changed else ["first"]
        lock, args = setup(root, dest, names, frozen, result)
        if baseline:
            lock.write_bytes(baseline)
        code, _, error = _run(command, args, dest, env)
        after = lock.read_bytes() if lock.is_file() else b""
        if kind == "terraform":
            added = b'provider "localhost.localdomain/sample/second"' in after
            reject = "Provider dependency changes detected" in error and "read-only" in error
        else:
            packages = json.loads(after)["packages"] if after else {}
            added = "node_modules/second" in packages
            reject = "EUSAGE" in error and "Missing: second@" in error
        records[label] = dict(
            exit=code, modified=after != baseline, added=added, rejected=bool(code and reject)
        )
        if label == "baseline":
            if code or not after or added:
                return False
            baseline = after
    return (
        records["unchanged"] == dict(exit=0, modified=False, added=False, rejected=False)
        and records["write"] == dict(exit=0, modified=True, added=True, rejected=False)
        and records["frozen"] == dict(exit=1, modified=False, added=False, rejected=True)
    )


def check(kind, version=None):
    """Check tool semantics only. A passing control never proves the full CI result."""
    result = dict(confirmed=False, version=None, reason="未対応の検証です。", observations={})
    if kind not in ("terraform", "npm"):
        return result
    required = _parse(version)
    if version is not None and not required:
        result["reason"] = "対象のバージョンを特定できません。"
        return result
    try:
        with tempfile.TemporaryDirectory(prefix="lock-control-") as scratch:
            root = Path(scratch)
            env = dict(
                HOME=scratch,
                TMPDIR=scratch,
                PATH="/usr/bin:/bin",
                LANG="C",
                CHECKPOINT_DISABLE="1",
                TF_IN_AUTOMATION="1",
                TF_CLI_CONFIG_FILE=str(root / "empty.tfrc"),
                npm_config_userconfig=str(root / "user"),
                npm_config_globalconfig=str(root / "global"),
                npm_config_cache=str(root / "cache"),
                npm_config_offline="true",
                npm_config_update_notifier="false",
                npm_config_ignore_scripts="true",
                npm_config_fund="false",
                npm_config_audit="false",
            )
            (root / "empty.tfrc").touch()
            command, actual, detail = _identify(kind, required, root, env)
            result.update(version=actual, **detail)
            if not command or (required and actual != required):
                result["reason"] = "条件に合う導入済みの検証ツールがありません。"
                return result
            ok = _trial(kind, command, root, env, result)
        result["confirmed"] = ok
        result["reason"] = (
            "架空の依存を追加すると通常の導入はロックを書き換えて成功し、固定時は更新漏れを検出しました。"
            if ok
            else "対照ケースか更新漏れの検出を確認できません。"
        )
    except subprocess.TimeoutExpired:
        result["reason"] = "検証ツールの実行が時間切れになりました。"
    except (OSError, ValueError, TypeError, KeyError):
        result["reason"] = "隔離環境または検証ツールの結果を確認できません。"
    return result
