"""Run reviewed tests in a disposable copy with an explicitly selected local Jest.

Only for trusted code. Node's permission model and offline guards reduce accidental
side effects, but do not make Node an isolation boundary for hostile programs.
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile

from . import evidence as ev, library_files, snapshot
from .core import ENGINE, node_env, require, run_child

TOOLS = ("jest", "jest-environment-node", "ts-jest", "typescript")
RESOLVE = """const fs = require('node:fs');
const names = JSON.parse(process.argv[1]);
console.log(JSON.stringify(names.map(x=>fs.realpathSync(require.resolve(x)))))"""
OFFLINE = """const deny = () => { throw new Error("offline test") }
globalThis.fetch = deny
for (const name of ["node:http", "node:https"]) {
  const mod = require(name)
  mod.get = mod.request = deny
}
require("node:net").Socket.prototype.connect = deny
require("node:dgram").createSocket = deny
"""


def environment(repo, commit, target, modules):
    """Reject missing, shadowed or mismatched packages. Never install anything."""
    require(snapshot.HASH.fullmatch(commit), "対象版の指定が無効です。")
    repo = snapshot.project_folder(repo)
    pins = {}
    deps = None
    for name in dict.fromkeys([*TOOLS, *(library_files._module(m)[0] for m in modules)]):
        lock, version, locations = library_files._locked(repo, commit, target, name)
        base = repo / Path(lock).parent / "node_modules"
        require(deps is None or deps == base, "複数の依存フォルダには対応していません。")
        deps = base
        path = deps / name
        first = next((repo / p for p in locations if os.path.lexists(repo / p)), None)
        require(first == path and path.resolve() == path and path.is_dir(),
                f"{name} が未導入か、ロックと異なる配置です。")
        manifest = path / "package.json"
        require(manifest.resolve() == manifest and manifest.is_file() and manifest.stat().st_size < 524288,
                f"{name} の版を確認できません。")
        doc = json.loads(manifest.read_bytes())
        require(doc.get("version") == version and doc.get("name") == name,
                f"{name} の導入版がロックと一致しません。")
        pins[name] = version
    require(pins["jest"].split(".")[0] == "29", "検証済みの Jest 29 が必要です。")
    node = run_child(["node", "-p", "JSON.stringify([process.execPath,process.versions.node])"],
                     cwd=ENGINE, env=node_env(), seconds=5)
    binary, version = json.loads(node)
    require(tuple(int(x) for x in version.split(".")[:2]) >= (22, 13),
            "制限付き実行に Node.js 22.13 以降が必要です。")
    return Path(binary), deps, dict(node=version, packages=pins, lock=lock)


def _process(args, root, env, seconds, *, resolve=False):
    stream = subprocess.PIPE if resolve else subprocess.DEVNULL
    with subprocess.Popen(args, cwd=root, env=env, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.DEVNULL) as p:
        try:
            stdout, _ = p.communicate(timeout=seconds)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise ev.Unavailable("Jest の処理が時間切れです。テストの待機条件を確認してください。") from exc
    return p.returncode, stdout


def _config(base, root, deps, args, env, plan):
    names = plan.get("modules", [])
    code, raw = _process([*args, "-e", RESOLVE, json.dumps(names)], root, env, 5, resolve=True)
    if code:
        raise ev.Unavailable("指定したモジュールを解決できません。パッケージ名と公開先を確認してください。")
    paths = json.loads(raw)
    mapping = {}
    for name, path in zip(names, paths, strict=True):
        package, _ = library_files._module(name)
        require(Path(path).is_relative_to(deps / package), "外部依存の解決先が不正です。")
        mapping["^" + re.escape(name) + "$"] = path
    for name, file in plan.get("aliases", {}).items():
        mapping["^" + re.escape(name) + "$"] = "<rootDir>/" + file
    config = base / "jest.json"
    config.write_text(json.dumps(dict(
        rootDir=str(root), testEnvironment=str(deps / "jest-environment-node/build/index.js"),
        cacheDirectory=str(base / "tmp/cache"), watchman=False, moduleNameMapper=mapping,
        setupFiles=[str(base / "offline.cjs")], coverageProvider="babel",
        coverageDirectory=str(base / "tmp/coverage"), coverageReporters=[],
        transform={r"^.+\.[jt]sx?$": [str(deps / "ts-jest/dist/index.js"), dict(
            isolatedModules=True, diagnostics=False, babelConfig=False,
            tsconfig=dict(target="ES2022", module="CommonJS", jsx="react",
                          esModuleInterop=True, allowJs=True))]},
    )))
    return config


def _diagnostic(data):
    # Do not copy raw exception text, paths, captured values or console output into the journal.
    message = " ".join(str(t.get("message", ""))[:3000] for t in data.get("testResults", []))
    missing = re.search(r"Cannot find module '([@\w./-]{1,120})'", message)
    if missing and not missing[1].startswith("/") and not snapshot.PRIVATE.search(missing[1]):
        return f"依存が見つかりません（{missing[1]}）。files、modules、aliases を確認してください。"
    return "Jest の起動・変換・テスト準備が失敗しました。依存や模擬の準備を確認してください。"


def execute(runtime, files, plan, *, focus=False):
    binary, deps, _ = runtime
    with tempfile.TemporaryDirectory(prefix="pr-jest-") as folder:
        base = Path(folder).resolve()
        root = base / "work"
        for path in [root, base / "tmp", base / "home"]:
            path.mkdir(mode=0o700)
        for name, content in files.items():
            dst = root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("x", encoding="utf-8") as f:
                f.write(content)
        (base / "package.json").write_text('{"private":true,"browserslist":["node 22"]}')
        (root / "package.json").write_text('{"private":true,"browserslist":["node 22"]}')
        (root / "browserslist-stats.json").write_text("{}")
        (base / "offline.cjs").write_text(OFFLINE)
        env = dict(HOME=str(base / "home"), TMPDIR=str(base / "tmp"), PATH=str(binary.parent),
                   NODE_PATH=str(deps), NODE_NO_WARNINGS="1", NODE_ENV="test",
                   CI="1", TZ="UTC", FORCE_COLOR="0")
        args = [str(binary), "--permission", "--no-addons", "--max-old-space-size=512",
                "--allow-fs-read=" + str(base), "--allow-fs-read=" + str(deps),
                "--allow-fs-write=" + str(base / "tmp"), "--require", str(base / "offline.cjs")]
        config = _config(base, root, deps, args, env, plan)
        output = base / "tmp/result.json"
        cmd = [*args, str(deps / "jest/bin/jest.js"), "--config", str(config), "--ci", "--no-cache",
               "--no-watchman", "--runInBand", "--json", "--outputFile", str(output)]
        if focus:
            cmd += ["--coverage", "--testNamePattern=^" + re.escape(plan["name"]) + "$"]
        code, _ = _process([*cmd, "--runTestsByPath", str(root / plan["test"])], root, env, 25)
        if (code not in (0, 1) or output.resolve() != output or not output.is_file()
                or output.stat().st_size > 8 * 1024 * 1024):
            raise ev.Unavailable("Jest の実行結果を取得できません。実行環境・設定・出力量を確認してください。")
        data = json.loads(output.read_bytes())
        suites = data.get("testResults", [])
        if (len(suites) != 1 or data.get("numRuntimeErrorTestSuites") != 0
                or suites[0].get("name") != str(root / plan["test"]) or not suites[0].get("assertionResults")
                or data.get("success") is not (code == 0)):
            raise ev.Unavailable(_diagnostic(data))
        hits = data.get("coverageMap", {}).get(str(root / plan["target"]), {})
        return suites[0]["assertionResults"], code, hits
