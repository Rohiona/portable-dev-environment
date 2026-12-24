#!/usr/bin/env python3
"""PreToolUse for Claude Code and Codex. Do not log input or grant permissions.

This catches direct edits and obvious shell commands. It cannot sandbox arbitrary
code. Use read-only filesystem rules and lock the registered files separately.
"""

import ast
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

STORE = (Path.home() / ".config/architecture-check").resolve()
GUARDS = (Path.home() / ".local/share/architecture-check").resolve()
GIT_STORE = (Path.home() / ".config/architecture-check-git").resolve()
GENERATE = "--generate-baseline"
PATCH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.M)
READ_COMMANDS = {"cat", "ls", "stat", "head", "tail", "wc", "shasum", "grep", "rg", "echo", "printf", "diff"}
VAR = re.compile(r"\$\{(\w+)\}|\$(\w+)")
ASSIGNMENT = re.compile(r"^([a-zA-Z_]\w*)=(.*)$", re.S)
SEPARATOR = re.compile(r"[;&|\n]+")
REDIRECT = re.compile(r"[<>]+(?:&|\|)?")
DENIAL = "AI による Git フックの省略や変更、検査設定への書き込みはできません。検査結果を確認してください。"


@lru_cache(maxsize=32)
def git_hooks(cwd):
    """Resolve linked worktrees and custom hooksPath without running a hook."""
    if not any((p / ".git").exists() for p in (cwd, *cwd.parents)):
        return None
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
        capture_output=True, text=True, timeout=2,
    )
    if result.returncode:
        raise ValueError("Git フックの場所を確認できません。")
    return Path(result.stdout.rstrip("\n")).resolve()


def protected(path, cwd):
    if not isinstance(path, str) or not path or len(path) > 4096 or "\0" in path:
        return False
    try:
        name = os.path.expandvars(os.path.expanduser(path))
        target = (cwd / name).resolve()
        if any(target.is_relative_to(p) for p in (STORE, GUARDS, GIT_STORE)):
            return True
        if "/.git/hooks/" in target.as_posix() + "/":
            return True
        hooks = git_hooks(cwd)
        return bool(hooks and target.is_relative_to(hooks))
    except (OSError, RuntimeError, ValueError):
        return False


def strings(data):
    if isinstance(data, str):
        yield data
    elif isinstance(data, list):
        for item in data:
            yield from strings(item)
    elif isinstance(data, dict):
        for value in data.values():
            yield from strings(value)


def generation(text):
    # Restrict this checker's flag without disabling other tools with a same-named option.
    return GENERATE in text and ("check.py" in text or "architecture-check" in text)


def git_blocked(args, variables):
    """Remove data arguments before looking for Git options."""
    while args and args[0].startswith("-"):
        flag, *args = args
        if flag in ("-c", "--config-env", "-C", "--git-dir", "--work-tree", "--namespace"):
            if not args:
                return True
            value, *args = args
            if flag not in ("-c", "--config-env"):
                continue
        elif flag.startswith("-c"):
            value = flag[2:]
        elif flag.startswith("--config-env="):
            value = flag.partition("=")[2]
        else:
            continue
        if value.partition("=")[0].casefold() == "core.hookspath":
            return True
    if not args:
        return False
    action, *args = args
    if action == "config":
        lower = [s.casefold() for s in args]
        if "core" in lower and set(lower) & {"--remove-section", "--rename-section", "remove-section", "rename-section"}:
            return True
        if "core.hookspath" not in lower:
            return False
        index = lower.index("core.hookspath")
        before = set(lower[:index])
        if before & {"--get", "--get-all", "--get-regexp", "get", "--get-urlmatch"}:
            return False
        return index + 1 < len(args) or bool(before & {"set", "unset", "--unset", "--unset-all", "--replace-all", "--add"})
    if action not in ("commit", "push", "merge"):
        return False
    if "HOME" in variables or any(k.startswith("GIT_CONFIG") for k in variables):
        return True
    options = iter(args)
    for word in options:
        if word == "--":
            break
        if word in ("-m", "--message", "-F", "--file", "-C", "-c", "--reuse-message", "--reedit-message") and action != "push":
            next(options, None)
            continue
        if word.startswith("--no-ver") and "--no-verify".startswith(word):
            return True
        if action == "commit" and word.startswith("-") and not word.startswith("--"):
            for letter in word[1:]:
                if letter in "mFcCt":
                    break
                if letter == "n":
                    return True
    return False


def strip_cat_documents(command):
    """Only treat a simple cat heredoc as text, never shell or interpreter input."""
    lines = iter(command.splitlines(keepends=True))
    kept = []
    for line in lines:
        kept.append(line)
        match = re.fullmatch(r"\s*cat(?:\s+[^;&|<\n]+)?\s*<<\s*(['\"]?)(\w+)\1[ \t]*\n", line)
        if match:
            for body in lines:
                if body.rstrip("\n") == match[2]:
                    break
                if match[1] != "'" and ("$(" in body or "\x60" in body):
                    kept.append(body)
    return "".join(kept)


def python_read_document(command, cwd):
    """Recover from shell quoting errors only for a single, simple Python read."""
    header, _, body = command.partition("\n")
    match = re.fullmatch(r"[ \t]*python3(?:[ \t]+-B)?(?:[ \t]+-)?[ \t]*<<[ \t]*(['\"])(\w+)\1[ \t]*", header)
    lines = body.removesuffix("\n").split("\n")
    if not match or lines[-1] != match[2] or match[2] in lines[:-1]:
        return False
    # ast.parse(str) ignores the encoding declaration used by Python on stdin.
    first_lines = re.split(r"\r\n?|\n", body, maxsplit=2)[:2]
    if any(re.match(r"[ \t\f]*#.*coding[:=]", line) for line in first_lines):
        return False
    if any(tag in body for tag in (".git/hooks", ".config/architecture-check", ".local/share/architecture-check")):
        return False
    try:
        statements = ast.parse("\n".join(lines[:-1])).body
    except (SyntaxError, ValueError, RecursionError):
        return False
    names = {"json", "re", "pathlib"}
    attrs = {"read_text", "loads", "dumps", "compile", "search", "match", "findall", "finditer", "group"}
    for stmt in statements:
        if isinstance(stmt, ast.Import) and all(
                a.name in ("json", "re", "pathlib") and not a.asname for a in stmt.names):
            continue
        if isinstance(stmt, ast.ImportFrom) and not stmt.level and stmt.module == "pathlib" and all(
                a.name == "Path" and not a.asname for a in stmt.names):
            continue
        if not isinstance(stmt, (ast.Expr, ast.Assign)):
            return False
        pending = [stmt.value]
        while pending:
            node = pending.pop()
            if isinstance(node, ast.Constant) and not protected(node.value, cwd):
                continue
            if isinstance(node, ast.Name) and node.id in names:
                continue
            if not isinstance(node, ast.Call):
                return False
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in attrs:
                pending.append(func.value)
            elif (isinstance(func, ast.Name) and func.id == "Path") or (
                    isinstance(func, ast.Attribute) and func.attr == "Path"
                    and isinstance(func.value, ast.Name) and func.value.id == "pathlib"):
                if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant) or node.keywords:
                    return False
            elif not (isinstance(func, ast.Name) and func.id in ("print", "len", "str")):
                return False
            pending.extend(node.args)
            pending.extend(k.value for k in node.keywords)
        if isinstance(stmt, ast.Assign):
            if not all(isinstance(t, ast.Name) for t in stmt.targets):
                return False
            names.update(t.id for t in stmt.targets)
    return True


def commands(text):
    """Split simple lists and pipelines without evaluating the command."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for token in lexer:
        if SEPARATOR.fullmatch(token):
            if words:
                yield words
                words = []
        else:
            words.append(token)
    if words:
        yield words


def shell_blocked(command, cwd, depth=0):
    if depth > 6 or not isinstance(command, str) or not command.strip():
        return True
    original = command
    if "<<" in command:
        command = strip_cat_documents(command)
    variables = {}
    try:
        parts = list(commands(command))
    except ValueError:
        # Quoting in here-documents may not be shell quoting. Only reject a
        # parse failure when there is evidence of a protected operation.
        return (protected(".", cwd) or generation(command)
                or "--no-ver" in command or "core.hookspath" in command.casefold()
                or ("architecture-check" in command and not python_read_document(original, cwd))
                or any(protected(word.lstrip("<>"), cwd) for word in command.split()))
    if "xargs" in command and ("architecture-check" in command or ".git/hooks" in command):
        if re.search(r"\bxargs\b.*\b(rm|mv|chmod|chflags|tee)\b", command):
            return True
    for part in parts:
        words = []
        redirect = None
        for token in part:
            word = VAR.sub(lambda m: variables.get(m[1] or m[2], m[0]), token)
            if redirect:
                if ">" in redirect and protected(word, cwd):
                    return True
                redirect = None
            elif REDIRECT.fullmatch(word):
                redirect = word
            elif not words and (match := ASSIGNMENT.fullmatch(word)):
                variables[match[1]] = os.path.expandvars(os.path.expanduser(match[2]))
            else:
                words.append(word)
        while words and Path(words[0]).name in ("env", "command", "sudo", "exec", "xargs"):
            words.pop(0)
            while words and (words[0].startswith("-") or ASSIGNMENT.fullmatch(words[0])):
                wrapper = words.pop(0)
                if wrapper in ("-u", "--unset") and words:
                    variables[words.pop(0)] = ""
                elif "=" in wrapper:
                    key, value = wrapper.split("=", 1)
                    variables[key] = value
        if not words:
            continue
        name = Path(words[0].lstrip("(")).name
        if name in ("cd", "pushd") and len(words) > 1:
            cwd = (cwd / os.path.expandvars(os.path.expanduser(words[-1]))).resolve()
            continue
        if name in ("sh", "bash", "zsh", "dash") and len(words) > 2 and words[1].startswith("-") and "c" in words[1]:
            if shell_blocked(words[2], cwd, depth + 1):
                return True
        sed_print = (words[0] in ("sed", "/usr/bin/sed", "/bin/sed") and part == words
                     and len(words) == 4 and words[1] == "-n"
                     and re.fullmatch(r"(?:[0-9]+(?:,(?:[0-9]+|\$))?|\$)?p", words[2])
                     and re.fullmatch(r"[\w~./][\w .~/-]*", words[3]))
        if (name in READ_COMMANDS or sed_print) and not any("$(" in w or "\x60" in w for w in words):
            # A read in a pipeline doesn't grant permission to its next command.
            if not (name == "rg" and any(w.startswith("--pre") for w in words)):
                continue
        if "$(" in command or "\x60" in command:
            for inner in re.findall(r"\$\(([^()]*)\)|\x60([^\x60]+)\x60", command):
                if shell_blocked(inner[0] or inner[1], cwd, depth + 1):
                    return True
            if "--generate" in command and "baseline" in command and "check.py" in command:
                return True
            if re.search(r"rev-parse\s+[^)\n]*--git-path(?:=|\s+)['\"]?hooks\b", command):
                if name not in READ_COMMANDS and name != "git":
                    return True
        if name == "git" and git_blocked(words[1:], variables):
            return True
        if name == "git" and len(words) > 1 and words[1] in ("grep", "diff", "show", "log") and not any(
                w.startswith(("--output", "--ext-diff", "--open-files-in-pager")) for w in words):
            continue
        if name == "git" and words[1:2] == ["commit"]:
            # The message itself is prose. Keep checking other arguments.
            args = iter(words[2:])
            other = []
            for word in args:
                if word in ("-m", "--message"):
                    next(args, None)
                elif not word.startswith(("--message=", "-m")):
                    other.append(word)
            words = words[:2] + other
        if name == "cp" and len(words) >= 3 and not any(
                word.startswith(("-t", "--target-directory")) for word in words[1:]):
            words = [words[0], words[-1]]
        if generation(" ".join(words)) or protected(".", cwd):
            return True
        if name == "find" and "-delete" in words and any(
                target in words for target in ("architecture-baseline.json", "architecture.json", "architecture-check")):
            return True
        for word in words:
            value = word.partition("=")[2] if "=" in word else word
            if protected(value, cwd):
                return True
            # Script fragments, e.g. python -c, are not necessarily path tokens.
            if any(tag in word for tag in (".config/architecture-check/", ".config/architecture-check-git/",
                                           ".local/share/architecture-check/", ".git/hooks/")):
                return True
    return False


def tool_blocked(data, cwd):
    """Inspect structured paths and commands, leaving chat/document text alone."""
    if isinstance(data, list):
        return any(protected(item, cwd) if isinstance(item, str) else tool_blocked(item, cwd) for item in data)
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key in ("command", "cmd", "script", "code") and isinstance(value, str):
            if shell_blocked(value, cwd):
                return True
        elif key in ("args", "argv", "command") and isinstance(value, list):
            args = list(strings(value))
            if args and Path(args[0]).name in ("git", "sh", "bash", "zsh") and shell_blocked(shlex.join(args), cwd):
                return True
            if generation(" ".join(args)) or any(protected(arg, cwd) for arg in args):
                return True
        elif key in ("text", "message", "body", "content", "description", "query"):
            continue
        elif isinstance(value, str) and protected(value, cwd):
            return True
        elif isinstance(value, (list, dict)) and tool_blocked(value, cwd):
            return True
    return False


def blocked(event):
    tool = event["tool_name"]
    data = event["tool_input"]
    cwd = Path(event.get("cwd") or os.getcwd())
    if isinstance(data, dict) and isinstance(data.get("workdir"), str):
        cwd = (cwd / data["workdir"]).resolve()
    if tool in ("Read", "Grep", "Glob", "LS"):
        return False
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return protected(data.get("file_path") or data.get("notebook_path"), cwd)
    if tool == "apply_patch":
        return any(protected(name, cwd) for text in strings(data) for name in PATCH.findall(text))
    if tool == "Bash":
        return shell_blocked(data["command"], cwd)
    return tool_blocked(data, cwd)


if __name__ == "__main__":
    try:
        deny = blocked(json.load(sys.stdin))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError):
        deny = True
    if deny:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": DENIAL,
        }}, ensure_ascii=False))
