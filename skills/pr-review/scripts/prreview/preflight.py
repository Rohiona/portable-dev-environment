"""Check one trusted host CLI against its public npm latest tag, without updating it."""

from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .core import Problem, require, stamp


PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
VERSION = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}"
OUTPUT = {
    "claude": rf"({VERSION}) \(Claude Code\)",
    "codex": rf"codex-cli ({VERSION})",
}
MAX_BYTES = 256 * 1024
REMOTE_ERROR = "公開版を確認できません。通信と npm の公開情報を確認してください。"
LOCAL_ERROR = "CLI の版を確認できません。導入状況と PATH を確認してください。"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _unambiguous(items):
    data = dict(items)
    require(len(items) == len(data), REMOTE_ERROR)
    return data


def _latest(package):
    # No npm invocation, repository settings, redirects or local registry tokens.
    url = "https://registry.npmjs.org/" + package.replace("/", "%2f") + "/latest"
    req = Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    with build_opener(_NoRedirect()).open(req, timeout=8) as response:
        require(response.status == 200, REMOTE_ERROR)
        length = response.headers.get("Content-Length")
        require(length is None or 0 < int(length) <= MAX_BYTES, REMOTE_ERROR)
        data = response.read(MAX_BYTES + 1)
        require(len(data) <= MAX_BYTES and (length is None or len(data) == int(length)), REMOTE_ERROR)
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unambiguous)
    require(isinstance(obj, dict) and obj.get("name") == package, REMOTE_ERROR)
    version = obj.get("version")
    require(isinstance(version, str) and re.fullmatch(VERSION, version), REMOTE_ERROR)
    return version


def _installed(provider):
    # Exclude relative lookup (including the process working directory). Give
    # the version command an empty HOME and no loader overrides or API keys.
    path = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    found = shutil.which(provider, path=path)
    require(found and os.path.isabs(found), LOCAL_ERROR)
    exe = str(Path(found).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="check-cli-") as root:
        env = dict(PATH=path, HOME=root, TMPDIR=root, LANG="C", DISABLE_AUTOUPDATER="1",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        result = subprocess.run(
            [exe, "--version"], env=env, cwd=root, timeout=6, check=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    require(result.returncode == 0 and len(result.stdout) <= 128, LOCAL_ERROR)
    matched = re.fullmatch(OUTPUT[provider], result.stdout.decode("ascii").strip())
    require(matched, LOCAL_ERROR)
    return exe, matched[1]


def check(provider):
    require(isinstance(provider, str) and provider in PACKAGES, "対象の CLI を確認してください。")
    try:
        exe, installed = _installed(provider)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        raise Problem(LOCAL_ERROR) from None
    try:
        latest = _latest(PACKAGES[provider])
    except (OSError, HTTPException, RecursionError, ValueError):
        raise Problem(REMOTE_ERROR) from None
    return exe, dict(provider=provider, cli_version=installed, latest_version=latest,
                     checked_at=stamp(), status="current" if installed == latest else "different")
