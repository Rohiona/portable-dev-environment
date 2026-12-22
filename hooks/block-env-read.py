#!/usr/bin/env python3
"""PreToolUse フック: Read と、シェルのコマンドで .env の中身を出力する操作を止める。

止めるもの
- cat・sed・rg などの中身を出すコマンドで .env / .env.* / .envrc を名指しする（変数・for・xargs・$(...) 経由も）
- rg の --hidden / --no-ignore / -u / -. と、.env まで対象に入る -g（-g は .gitignore より優先される）
- .env を別の場所へ写す・送る（cp で別の名前にする、curl など）、python -c などの中で .env に触る

通すもの
- process.env の検索、.env.example / .sample / .template / .dist
- 中身を出さない操作（ls、test -f、git check-ignore、--env-file .env、cp .env.example .env など）

うっかりを防ぐためのもので、自作のスクリプトの中で .env を読むことまでは防げない。
"""
import fnmatch
import json
import re
import sys

READERS = set(
    "cat bat batcat less more head tail sed gsed awk gawk mawk nawk grep egrep fgrep zgrep ggrep rg ag ack "
    "cut sort uniq tr nl tac rev od xxd hexdump strings base64 openssl jq yq diff colordiff delta cmp comm paste "
    "column fold fmt view vi vim nvim nano emacs pbcopy curl wget nc tar zip gzip dd split tee".split()
)
COPIERS = {"cp", "gcp", "mv", "ln", "install", "rsync", "scp", "ditto"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INTERPRETERS = re.compile(r"^(python[\d.]*|node|deno|bun|ruby|perl|php|osascript)$")
RUNNERS = {"find", "gfind", "fd", "xargs", "gxargs", "parallel", "docker", "docker-compose", "podman", "kubectl", "ssh", "watch"}
PREFIXES = {"sudo", "command", "builtin", "exec", "time", "nohup", "nice", "env", "timeout", "gtimeout", "caffeinate"}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "done", "fi"}
GIT_SHOWS = {"show", "diff", "blame", "grep", "cat-file", "annotate"}

SAFE_SUFFIX = re.compile(r"\.(example|sample|template|dist)$", re.I)
ENV_NAME = re.compile(r"^\.env(rc)?(\..*)?$", re.I)
# 文字列の中の .env（process.env や \.env は当たらない）
ENV_TEXT = re.compile(r"(?<![\w.\\\])$-])\.env(?:rc)?(?![\w-])(?:\.[\w-]+)*", re.I)
# プログラムの中で、.env が文字列まるごとのパスとして書かれている（文章の中の .env は当たらない）
ENV_LITERAL = re.compile(r"""(['"`])[^\s'"`]*\1""")
GLOB_SAMPLES = (".env", ".env.local", ".env.production", ".env.staging", ".env.dev")
ASSIGN = re.compile(r"^([A-Za-z_]\w*)\+?=(.*)$", re.S)

RG_VALUE_SHORT = set("ABCEMTdefgjmrt")
RG_VALUE_LONG = {
    "--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--type-add", "--after-context",
    "--before-context", "--context", "--max-count", "--max-depth", "--max-columns", "--max-filesize", "--threads",
    "--replace", "--encoding", "--sort", "--sortr", "--color", "--colors", "--engine", "--pre", "--pre-glob",
    "--ignore-file", "--context-separator", "--path-separator", "--dfa-size-limit", "--regex-size-limit",
}


class Blocked(Exception):
    pass


def mentions_env(text):
    """プログラムの文字列に .env のパスがあるか。"""
    for literal in ENV_LITERAL.finditer(text):
        for m in ENV_TEXT.finditer(literal.group(0)):
            if not SAFE_SUFFIX.search(m.group(0)):
                return True
    return False


def glob_hits_env(pattern):
    base = pattern.rstrip("/").rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(s, base) for s in GLOB_SAMPLES)


def is_env_path(token):
    """引数が .env のファイルを指すか。"""
    value = token.lstrip("@")
    if value.startswith("-") and "=" in value:
        value = value.split("=", 1)[1]
    value = value.split("=@", 1)[-1]
    for part in re.split(r"[:,{}]", value):
        base = part.rstrip("/").rsplit("/", 1)[-1]
        if ENV_NAME.match(base) and not SAFE_SUFFIX.search(base):
            return True
        if base.startswith(".") and re.search(r"[*?\[]", base) and glob_hits_env(base):
            return True
    return False


def closing(text, start):
    """text[start] から始まる $( の中身の終わりを返す。"""
    depth, i, quote = 1, start, None
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text)


def split(text):
    """コマンドごとの引数の一覧、< の読み込み元、$(...) の中身に分ける。"""
    segments, inputs, nested = [], [], []
    words, buf, started = [], [], False
    redirect = None
    i, n = 0, len(text)

    def end_word():
        nonlocal buf, started, redirect
        if started:
            word = "".join(buf)
            if redirect == "<":
                inputs.append(word)
            elif redirect is None:
                words.append(word)
            redirect = None
        buf, started = [], False

    def end_segment():
        nonlocal words, redirect
        end_word()
        redirect = None
        if words:
            segments.append(words)
        words = []

    def substitution(pos):
        """$( か ` を読み、次の位置を返す。"""
        if text[pos] == "`":
            end = text.find("`", pos + 1)
            end = n if end < 0 else end
            nested.append(text[pos + 1:end])
        else:
            end = closing(text, pos + 2)
            nested.append(text[pos + 2:end])
        buf.append("$()")
        return end + 1

    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            if text[i + 1] != "\n":
                buf.append(text[i + 1])
                started = True
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            buf.append(text[i + 1:end])
            started = True
            i = end + 1
        elif c == '"':
            started = True
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i + 1] if text[i + 1] in '"\\$`' else text[i:i + 2])
                    i += 2
                elif text[i] == "`" or text.startswith("$(", i):
                    i = substitution(i)
                else:
                    buf.append(text[i])
                    i += 1
            i += 1
        elif c == "`" or text.startswith("$(", i):
            started = True
            i = substitution(i)
        elif c == "#" and not started:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif c in " \t":
            end_word()
            i += 1
        elif c in "<>":
            if started and "".join(buf).isdigit():
                buf, started = [], False
            end_word()
            if text.startswith(("<(", ">("), i):
                end = closing(text, i + 2)
                nested.append(text[i + 2:end])
                i = end + 1
                continue
            while i < n and text[i] in "<>&|":
                i += 1
            redirect = c
        elif c in "\n;|&()":
            end_segment()
            i += 1
        else:
            buf.append(c)
            started = True
            i += 1
    end_segment()
    return segments, inputs, nested


HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:^[ \t]*\2[ \t]*$|\Z)", re.S | re.M)


def strip_heredocs(text):
    """ヒアドキュメントの本文を外す。シェルや言語に渡す本文だけは中身も調べる。"""
    def repl(m):
        line = text[text.rfind("\n", 0, m.start()) + 1:m.start()] + m.group(3)
        body = m.group(4)
        names = [w.rsplit("/", 1)[-1] for w in re.findall(r"[\w./-]+", line)]
        if any(w in SHELLS for w in names):
            check(body)
        elif any(INTERPRETERS.match(w) for w in names) and mentions_env(body):
            raise Blocked("プログラムの中で .env に触っています")
        elif not m.group(1):
            for sub in split('"' + body.replace('"', "") + '"')[2]:
                check(sub)
        return m.group(3) + "\n"
    return HEREDOC.sub(repl, text)


def unwrap(words):
    """代入・キーワード・sudo などを外して、実際のコマンドから始まる一覧にする。"""
    words = list(words)
    while words:
        head = words[0].rsplit("/", 1)[-1]
        if head in KEYWORDS or ASSIGN.match(words[0]):
            words.pop(0)
        elif head in PREFIXES:
            words.pop(0)
            while words and (words[0].startswith("-") or re.match(r"^\d+[smhd]?$", words[0])):
                words.pop(0)
        else:
            break
    return words


def check_rg(args):
    """rg の引数を調べ、検索の語を除いた対象のパスを返す。"""
    paths, has_pattern, i = [], False, 0

    def check_glob(g):
        if not g.startswith("!") and glob_hits_env(g):
            raise Blocked(f"rg の -g '{g}' は .gitignore より優先され、.env も対象に入ります。フォルダは引数で、種類は -t か '*.ts' の形で絞ってください")

    while i < len(args):
        a = args[i]
        if a == "--":
            paths += args[i + 1:]
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if name == "--hidden" or name.startswith("--no-ignore") or name == "--unrestricted":
                raise Blocked(f"rg の {name} は .env も検索の対象に入れます")
            if name in RG_VALUE_LONG and not eq:
                i += 1
                value = args[i] if i < len(args) else ""
            if name in ("--glob", "--iglob"):
                check_glob(value)
            if name in ("--regexp", "--file", "--files", "--type-list"):
                has_pattern = True
        elif a.startswith("-") and len(a) > 1:
            for j, c in enumerate(a[1:], 1):
                if c in "u.":
                    raise Blocked(f"rg の -{c} は .env も検索の対象に入れます")
                if c in RG_VALUE_SHORT:
                    value = a[j + 1:]
                    if not value:
                        i += 1
                        value = args[i] if i < len(args) else ""
                    if c == "g":
                        check_glob(value)
                    if c in "ef":
                        has_pattern = True
                    break
        else:
            paths.append(a)
        i += 1
    return paths if has_pattern else paths[1:]


def check(text):
    text = strip_heredocs(text)
    segments, inputs, nested = split(text)
    for sub in nested:
        check(sub)
    if any(is_env_path(p) for p in inputs):
        raise Blocked(".env を読み込んでいます")

    tainted, env_seen = set(), False
    for raw in segments:
        # 変数に .env が入る経路を覚える
        for w in raw:
            m = ASSIGN.match(w)
            if not m:
                break
            if is_env_path(m.group(2)):
                tainted.add(m.group(1))
        words = unwrap(raw)
        if not words:
            continue
        cmd = words[0].rsplit("/", 1)[-1]
        args = words[1:]

        def is_env(token):
            return is_env_path(token) or any(re.search(r"\$\{?" + v + r"\b", token) for v in tainted)

        if cmd == "for" and "in" in args:
            if any(is_env(a) for a in args[args.index("in") + 1:]):
                tainted.add(args[0])
                env_seen = True
            continue
        if cmd == "read" and env_seen:
            tainted.update(a for a in args if re.match(r"^[A-Za-z_]\w*$", a))
            continue

        env_args = [a for a in args if is_env(a)]
        if cmd == "rg":
            env_args = [a for a in check_rg(args) if is_env(a)]
        elif cmd in ("grep", "egrep", "fgrep", "ggrep", "ag", "ack") and not any(re.match(r"^(-\w*[ef]$|--(regexp|file)\b)", a) for a in args):
            positional = [a for a in args if not a.startswith("-")]
            env_args = [a for a in positional[1:] if is_env(a)]

        if cmd in READERS and env_args:
            raise Blocked(f"{cmd} で .env の中身が出力されます")
        # .env の名前のまま写すのは、新しいワークツリーの準備に要るので通す
        if cmd in COPIERS and any(is_env(a) for a in args[:-1]) and not is_env_path(args[-1]):
            raise Blocked(f"{cmd} で .env を別の場所に写そうとしています")
        if cmd in SHELLS or cmd == "eval":
            for a in args:
                if " " in a:
                    check(a)
        if INTERPRETERS.match(cmd) and any(re.match(r"^-\w*[cep]$|^--(eval|print)$", a) for a in args):
            if any(mentions_env(a) for a in args):
                raise Blocked("プログラムの中で .env に触っています")
        if cmd == "git":
            sub = next((a for a in args if a in GIT_SHOWS or a == "log"), None)
            if sub and env_args and (sub != "log" or any(a in ("-p", "--patch") for a in args)):
                raise Blocked(f"git {sub} で .env の中身が出力されます")
        if cmd in RUNNERS and (env_args or env_seen):
            if any(a.rsplit("/", 1)[-1] in READERS for a in args):
                raise Blocked(f"{cmd} 経由で .env の中身が出力されます")
        env_seen = env_seen or bool(env_args)


def main():
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError):
        return 0
    tool_input = data.get("tool_input") or {}
    if data.get("tool_name") == "Read":
        if is_env_path(str(tool_input.get("file_path") or "")):
            print("BLOCKED: .env の中身は読まない。キーの名前だけを知りたいときは .env.example を見る。値が要るときはユーザーに頼む。", file=sys.stderr)
            return 2
        return 0
    for key in ("command", "cmd", "text", "input"):
        command = tool_input.get(key)
        if not isinstance(command, str):
            continue
        try:
            check(command)
        except Blocked as e:
            print(
                f"BLOCKED: {e}。.env の中身は読まない。キーの名前だけを知りたいときは .env.example を見る。"
                "値が要るときはユーザーに頼む。別の手段で迂回しないこと。",
                file=sys.stderr,
            )
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
