#!/usr/bin/python3
"""Copy an absolute reference using Zed's native selection range."""
import os
import re
import subprocess
import sys
from pathlib import Path


def check_allowed(path):
    terms_file = Path.home() / ".claude/hooks/private-terms.txt"
    if not terms_file.exists():
        return
    projects = (Path.home() / "Projects").resolve()
    resolved = Path(path).resolve()
    try:
        relative = resolved.relative_to(projects)
    except ValueError:
        return
    terms = [s.strip() for s in terms_file.read_text().splitlines()
             if s.strip() and not s.lstrip().startswith("#")]
    if any(t in relative.parts or t in str(relative) for t in terms):
        raise ValueError("この場所では受け渡し機能を利用できません。")


def reference(env, clipboard):
    absolute = env.get("ZED_FILE", "")
    relative = env.get("ZED_RELATIVE_FILE", "")
    if not absolute or not Path(absolute).is_absolute() or not relative:
        raise ValueError("保存済みのファイルを選択してください。")
    check_allowed(absolute)
    match = re.fullmatch(re.escape(relative) + r":([1-9][0-9]*)(?:-([1-9][0-9]*))?", clipboard)
    if not match:
        raise ValueError("行情報を取得できませんでした。エディタでショートカットを押し直してください。")
    if match[2] and int(match[2]) < int(match[1]):
        raise ValueError("行範囲が正しくありません。")
    if env.get("ZED_ROW") and env["ZED_ROW"] != match[1]:
        raise ValueError("選択位置が変わりました。ショートカットを押し直してください。")
    return absolute + ":" + match[1] + ("-" + match[2] if match[2] else "")


def make_context(env, clipboard, include_code=False):
    result = reference(env, clipboard)
    selected = env.get("ZED_SELECTED_TEXT", "")
    if include_code and selected:
        longest = max((len(m[0]) for m in re.finditer(r"`+", selected)), default=0)
        fence = "`" * max(3, longest + 1)
        extension = Path(env["ZED_FILE"]).suffix.lstrip(".")
        language = extension if re.fullmatch(r"[a-zA-Z0-9]+", extension) else ""
        result += "\n\n" + fence + language + "\n" + selected
        if not selected.endswith("\n"):
            result += "\n"
        result += fence
    return result


def main():
    try:
        original = subprocess.run(["/usr/bin/pbpaste"], check=True, stdout=subprocess.PIPE).stdout.decode("utf-8")
        output = make_context(os.environ, original, "--with-code" in sys.argv[1:])
        subprocess.run(["/usr/bin/pbcopy"], input=output.encode("utf-8"), check=True)
    except (ValueError, OSError, subprocess.CalledProcessError, UnicodeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
