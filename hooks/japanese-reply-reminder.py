#!/usr/bin/env python3
"""送信のたびに「日本語で返答する」を追加のコンテキストとして入れる（UserPromptSubmit フック）。

会話が長くなって前半が英語で要約されると、返答が英語に引っ張られる。
いちばん新しい位置に日本語の指示を置き、言語がずれないようにする。
あわせて、CLAUDE.md の「返答の書き方」を守らせるため、短く書く念押しも1行入れる。
"""

import json
import sys

# 入力は読まない（使わない）。読み捨てて、パイプを閉じたまま終わらないようにする。
try:
    sys.stdin.read()
except Exception:
    pass

print(
    json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": (
                    "返答は必ず日本語で書く（要約や過去のやり取りが英語でも同じ）。"
                    "英語にしてよいのは、コード・コマンド・識別子・git のコミットメッセージだけ。"
                    "結論を最初に書き、できるだけ5行以内で、主語を書く。"
                ),
            }
        },
        ensure_ascii=False,
    )
)
