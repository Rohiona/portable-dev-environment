# development-skills

Claude Code の自作スキルと hooks を、ほかの環境へ持ち運ぶためのリポジトリ。`~/.claude` の下にリンクを張って使う。

## 構成

| フォルダ | 中身 | 展開先 |
|---|---|---|
| `skills/codex` | Codex CLI にコード生成・編集・レビューを任せるスキル | `~/.claude/skills/` |
| `skills/graphviz-diagram-drawer` | 設計書に載せる図を、Graphviz の DOT で決まった体裁に描き、SVG にして HTML に埋め込む | `~/.claude/skills/` |
| `skills/local-diff` | push 前の変更を、プルリクエストの差分画面のような見た目でブラウザに出すスキル | `~/.claude/skills/` |
| `skills/memory` | セッションをまたぐ記録と、意味の近さでの検索（SQLite + ChromaDB） | `~/.claude/skills/` |
| `skills/pr-adr-comments` | PR の差分に、変更の理由を説明する ADR インラインコメントを作る・付ける | `~/.claude/skills/`（Codex でも使うなら `~/.codex/skills/` にもリンク） |
| `skills/readme-scope` | README に何を書き、何を書かないかを決める | `~/.claude/skills/` |
| `skills/tsutaeru` | 日本語の文章を、伝わる順に組み立ててから、意味を変えずに自然な言い回しへ整える | `~/.claude/skills/` |
| `skills/worktree` | git のワークツリーの置き場所（`~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>`）と、作り方・片付け方 | `~/.claude/skills/`（Codex でも使うなら `~/.agents/skills/` にもリンク） |
| `hooks/check-worktree-path.py` | `git worktree add` / `move` の作り先が worktree スキルの決まりと違えば、正しいパスを示して止める hook | `~/.claude/hooks/` |
| `hooks/japanese-reply-reminder.py` | 送信のたびに「日本語で、結論から、短く、主語を書いて返答する」という指示を足す hook | `~/.claude/hooks/` |

## 導入手順

```bash
git clone git@github-personal:Rohiona/development-skills.git ~/Projects/development-skills
```

clone したら、Claude Code に「development-skills の SETUP.md の手順で導入して」と頼む。[SETUP.md](SETUP.md) は Claude Code が読んで実行するための手順書。スキル・hook・CLAUDE.md の節を 1 つずつ説明し、入れるかどうかをユーザーが決めながら、次のことを行う。

- 入れると決めたスキルと hook を、`~/.claude` の下へリンクする。
- `~/.claude/settings.json` に hook を配線する。
- `~/.claude/CLAUDE.md` に、返答の書き方と差分の URL の節を足す。
- 前提のツールがそろっているかを確かめる。

決まったスクリプトではなく手順書にしているのは、環境ごとにパスや入っているツールが違い、既存の設定と合わせる判断が要るため。

## 前提ツール

| ツール | 使うもの | ないとき |
|---|---|---|
| Python 3（`python3`） | 2 つの hook、worktree の `status.py` | hook が動かない |
| `uv` | memory（chromadb を uv 経由で動かす） | memory スキルが動かない |
| Node.js（`node`） | local-diff | local-diff スキルが動かない |
| Codex CLI（`codex`） | codex | codex スキルが動かない |
| Graphviz（`dot`）、Noto Sans CJK JP（なくてもよい） | graphviz-diagram-drawer | 図を SVG にできない。フォントだけないときは、ほかの日本語フォントで描かれ、配置が少しずれることがある |

## Memory について

このリポジトリにあるのは仕組みだけで、記録したデータは含めない。データは `~/.claude-mem/` などリポジトリの外に置き、`.gitignore` でも DB のファイルを除外している。
