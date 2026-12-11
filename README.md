# development-skills

Claude Code の自作スキルと hooks を、ほかの環境へ持ち運ぶためのリポジトリ。`~/.claude` の下にリンクを張って使う。

## 構成

| フォルダ | 中身 | 展開先 |
|---|---|---|
| `skills/codex` | Codex CLI にコード生成・編集・レビューを任せるスキル | `~/.claude/skills/` |
| `skills/local-diff` | push 前の変更を、プルリクエストの差分画面のような見た目でブラウザに出すスキル | `~/.claude/skills/` |
| `skills/memory` | セッションをまたぐ記録と、意味の近さでの検索（SQLite + ChromaDB） | `~/.claude/skills/` |
| `skills/tsutaeru` | 日本語の文章を、伝わる順に組み立ててから、意味を変えずに自然な言い回しへ整える | `~/.claude/skills/` |
| `hooks/memory-recall-detect.py` | 「思い出して」などの発言を見つけて、memory スキルを使うよう促す hook | `~/.claude/hooks/` |

## 導入手順

```bash
git clone git@github-personal:Rohiona/development-skills.git && cd development-skills
./install.sh          # ~/.claude へリンクを張る（同じ名前のものがあれば飛ばす。置き換えるときは --force）
```

`install.sh` は、フォルダ丸ごとではなく、スキルや hook を 1 つずつ `~/.claude` の下へリンクする。

- 導入先に元からあるスキルや hooks と共存できる。
- このリポジトリを `git pull` すれば、リンク先も新しくなる。
- 導入先でスキルを直すと、このリポジトリの `git diff` に出るので、そのままコミットできる。
- アンインストールは、`install.sh` の最後に表示される `find` のコマンドで、このリポジトリを指すリンクだけを外す。

### hooks の配線

`install.sh` は `~/.claude/settings.json` を書き換えない。memory-recall-detect を使うときは、次を `hooks` に足す。

```json
"UserPromptSubmit": [
  { "hooks": [ { "type": "command", "command": "python3 ~/.claude/hooks/memory-recall-detect.py" } ] }
]
```

## 前提ツール

| ツール | 使うスキル | 無い場合 |
|---|---|---|
| Codex CLI（`codex`） | codex | codex スキルが動かない |
| `uv` + Python 3 | memory（chromadb を uv 経由で動かす）、memory-recall-detect | memory スキルが動かない |
| Node.js | local-diff | local-diff が動かない |

## Memory について

このリポジトリにあるのは仕組みだけで、記録したデータは含めない。データは `~/.claude-mem/` などリポジトリの外に置き、`.gitignore` でも DB のファイルを除外している。
