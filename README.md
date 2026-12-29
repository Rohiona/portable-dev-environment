# portable-dev-environment

Claude Code の自作スキルと hooks、zsh と Zed の設定など、自分の開発環境を、ほかの Mac へ持ち運ぶためのリポジトリ。`~/.claude` の下にリンクを張って使う。

## 構成

| フォルダ | 中身 | 展開先 |
|---|---|---|
| `skills/architecture-check` | TypeScript・JavaScript の依存方向・配置・責務を検査し、ベースラインや Git の分岐点から増えた違反を報告する | `~/.claude/skills/`（Codex でも使うなら `~/.agents/skills/` にもリンク） |
| `skills/codex` | Codex CLI にコード生成・編集・レビューを任せるスキル | `~/.claude/skills/` |
| `skills/graphviz-diagram-drawer` | 設計書に載せる図を、Graphviz の DOT で決まった体裁に描き、SVG にして HTML に埋め込む | `~/.claude/skills/` |
| `skills/pr-review` | 他の人の PR やローカルの差分を調べ、実害と修正の手間を一問ずつ確認して下書きに残す。[設計と仕組みの図解](skills/pr-review/README.md) | [導入方法](skills/pr-review/references/setup.md) |
| `skills/local-diff` | push 前の変更を、プルリクエストの差分画面のような見た目でブラウザに出すスキル | `~/.claude/skills/` |
| `skills/memory` | セッションをまたぐ記録と、意味の近さでの検索（SQLite + ChromaDB） | `~/.claude/skills/` |
| `skills/pr-adr-comments` | PR の差分に、変更の理由を説明する ADR インラインコメントを作る・付ける | `~/.claude/skills/`（Codex でも使うなら `~/.codex/skills/` にもリンク） |
| `skills/readme-scope` | README に何を書き、何を書かないかを決める | `~/.claude/skills/` |
| `skills/tsutaeru` | 日本語の文章を、伝わる順に組み立ててから、意味を変えずに自然な言い回しへ整える | `~/.claude/skills/` |
| `skills/worktree` | git のワークツリーの置き場所（`~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>`）と、作り方・片付け方 | `~/.claude/skills/`（Codex でも使うなら `~/.agents/skills/` にもリンク） |
| `hooks/block-env-read.py` | `.env` の中身を出す操作（Read、`cat`・`rg` など）を止める hook。`.env.example` や、中身を出さない操作は通す | `~/.claude/hooks/` |
| `hooks/check-worktree-path.py` | `git worktree add` / `move` の作り先が worktree スキルの決まりと違えば、正しいパスを示して止める hook | `~/.claude/hooks/` |
| `hooks/japanese-reply-reminder.py` | 送信のたびに「日本語で、結論から、短く、主語を書き、次の判断に必要な情報だけで返答する」という指示を足す hook。`skills/tsutaeru` が入っていれば、返答を出す前にその手順で文章を整える指示も足す | `~/.claude/hooks/` |
| `local-tools/shell/*.zsh` | zsh の設定（シェルの基本・git の短縮・プロンプト・peco）。まとまりごとに選んで `~/.zshrc` から読み込む | `~/.zshrc` から `source` |
| `local-tools/zed/` | Zed の設定（settings・keymap・tasks、HTML プレビュー、AI 用のコピー） | `~/.config/zed` をフォルダごとリンク |

## 導入手順

```bash
git clone git@github-personal:Rohiona/portable-dev-environment.git ~/Projects/portable-dev-environment
```

clone したら、Claude Code に「portable-dev-environment の SETUP.md の手順で導入して」と頼む。[SETUP.md](SETUP.md) は Claude Code が読んで実行するための手順書。スキル・hook・CLAUDE.md の節・zsh と Zed の設定を 1 つずつ説明し、入れるかどうかをユーザーが決めながら、次のことを行う。

- 入れると決めたスキルと hook を、`~/.claude` の下へリンクする。
- `~/.claude/settings.json` に hook を配線し、statusLine（画面の下の表示）を足す。
- `~/.claude/CLAUDE.md` に、検索のルール・返答の書き方・差分の URL の節を足す。
- `~/.config/zed` を、リポジトリの Zed の設定へのリンクにする。
- `~/.zshrc` から、選んだ zsh の設定を読み込む。peco などの前提のツールは、Homebrew から入れる。
- 前提のツールがそろっているかを確かめる。

決まったスクリプトではなく手順書にしているのは、環境ごとにパスや入っているツールが違い、既存の設定と合わせる判断が要るため。

## 前提ツール

| ツール | 使うもの | ないとき |
|---|---|---|
| Python 3（`python3`） | 3 つの hook、worktree の `status.py`、architecture-check（3.10 以上） | 対象のスクリプトが動かない |
| ripgrep（`rg`） | CLAUDE.md の「文字列の検索は rg を使う」の節 | 検索が動かない |
| `uv` | memory（chromadb を uv 経由で動かす） | memory スキルが動かない |
| Node.js（`node`） | local-diff、architecture-check（22.5 以上、初回は npm も使用） | 対象のスキルが動かない |
| Codex CLI（`codex`） | codex | codex スキルが動かない |
| Graphviz（`dot`）、Noto Sans CJK JP（なくてもよい） | graphviz-diagram-drawer | 図を SVG にできない。フォントだけないときは、ほかの日本語フォントで描かれ、配置が少しずれることがある |
| Homebrew、`peco`、coreutils（`tac`） | `local-tools/shell/peco.zsh` | peco での選択が動かない |
| Zed、Node.js、Google Chrome | `local-tools/zed/`（HTML プレビューに Node.js と Chrome が要る） | HTML プレビューが動かない |

## Memory について

このリポジトリにあるのは仕組みだけで、記録したデータは含めない。データは `~/.claude-mem/` などリポジトリの外に置き、`.gitignore` でも DB のファイルを除外している。
