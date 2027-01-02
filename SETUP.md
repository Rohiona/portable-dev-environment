# 導入手順（Claude Code が読んで実行する）

この手順は、Claude Code などの LLM が読んで、その環境に合わせて実行するためのもの。人は、このリポジトリを clone してから「portable-dev-environment の SETUP.md の手順で導入して」と頼む。

スキル・hook・CLAUDE.md の節・zsh の設定・Zed の設定は、全部をまとめて入れない。1 つずつ説明し、入れるかどうかをユーザーに決めてもらいながら入れる。環境や仕事によって要るものが違い、使わないスキルが入っていると、関係のない依頼でそのスキルが動いてしまうため。

## 守ること

- 導入先に元からあるスキル・hook・設定を、確かめずに消したり上書きしたりしない。同じ名前のものがあれば中身を比べ、違いをユーザーに見せて、置き換えるかを聞く。置き換えるときは、元のものをゴミ箱に移す。
- `~/.claude/settings.json`・`~/.claude/CLAUDE.md`・`~/.zshrc` は、ファイル全体を書き換えず、必要な箇所だけを足す。足す前に、足す内容をユーザーに見せる。
- 環境によって、パス・使っているエージェント・入っているツールが違う。この手順が合わないところは、ユーザーに聞いて合わせる。

以下、このリポジトリの場所を `<repo>` と書く（おすすめは `~/Projects/portable-dev-environment`）。

## 進め方

1. **全体を見せる。** 下の「入れられるもの」の一覧を、名前と一言の説明だけで見せる。あわせて、Codex も使っているかを聞く（Codex 用のリンクを作るかが決まる）。
2. **1 つずつ説明して、入れるかを聞く。** 一覧の順に、1 回の質問で 1 つだけ扱う。説明には次の 3 つを入れる。
   - 何をするか。どんな場面で動くか。
   - 前提のツールがこの環境にあるか。その場で確かめ、なければ「入れても動かない」と伝える。
   - 一緒に入れたほうがよいもの（一覧の「組み合わせ」の欄）。片方だけ入れると効き目が落ちるものは、そう伝える。
3. **入れると決まったものだけを入れる。** 入れ方は下の「入れ方」に従う。入れたらすぐ次へ進み、最後にまとめて確かめる。
4. ユーザーが「全部入れて」「残りは全部入れないで」などとまとめて答えたら、それに従う。

## 入れられるもの

| 名前 | 種類 | 何をするか | 前提のツール | 組み合わせ |
|---|---|---|---|---|
| `architecture-check` | スキル | TypeScript・JavaScript の依存・配置・責務を検査し、新しく増えた違反を調べる | Python 3.10 以上、Node.js 22.5 以上、npm、Git | なし |
| `codex` | スキル | Codex CLI にコード生成・編集・レビューを任せる | `codex` | なし |
| `pr-review` | スキルと CLI | 変更と関連箇所をたどり、10観点で確認した結果を一覧にする | CPython 3.11〜3.15、Node.js 20 以上、npm、uv または pip、Git、rg、LadybugDB、GitHub なら gh | [専用の導入手順](skills/pr-review/references/setup.md)を使う |
| `local-diff` | スキル | push 前の変更を、プルリクエストの差分画面のような見た目でブラウザに出す | `node` | CLAUDE.md の「差分の URL」の節を入れると、ファイルを変えるたびに使われる |
| `memory` | スキル | セッションをまたいで記録し、意味の近さで探す（SQLite + ChromaDB） | `uv`、`python3` | なし |
| `pr-adr-comments` | スキル | PR の差分に、変更の理由を説明する ADR インラインコメントを作る・付ける | `gh` | なし |
| `readme-scope` | スキル | README に何を書き、何を書かないかを決める | なし | 言い回しを整えるところは `tsutaeru` に任せる |
| `tsutaeru` | スキル | 日本語の文章を、伝わる順に組み立ててから、意味を変えずに自然な言い回しへ整える | なし | CLAUDE.md の「返答の書き方」の節と、hook の `japanese-reply-reminder.py` から、返答のたびに呼ばれる |
| `worktree` | スキル | git のワークツリーの置き場所（`~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>`）と、作り方・片付け方を決める | `python3`（一覧を出すスクリプト） | hook の `check-worktree-path.py` と対。スキルだけだと、置き場所を読み落としたときに止まらない |
| `graphviz-diagram-drawer` | スキル | 設計書に載せる図を、Graphviz の DOT で決まった体裁に描き、SVG にして HTML に埋め込む | `dot`、Noto Sans CJK JP（なくてもよい） | なし |
| `japanese-reply-reminder.py` | hook | 送信のたびに「日本語で、結論から、短く、主語を書き、次の判断に必要な情報だけで返答する」という指示を足す。スキルの `tsutaeru` が入っていれば、返答を出す前にその手順で文章を整える指示も足す | `python3` | CLAUDE.md の「返答の書き方」の節と対。hook は念押しだけなので、節がないと返答は短くならない |
| `block-env-read.py` | hook | `.env` の中身を出す操作を止める。`rg` の `--hidden`・`--no-ignore`・`-g '*'` のように、`.env` まで検索の対象に入る指定も止める。うっかりを防ぐもので、自作のスクリプトの中で `.env` を読むことまでは防げない | `python3` | CLAUDE.md の「文字列の検索は rg を使う」の節と対 |
| `check-worktree-path.py` | hook | `git worktree add` / `move` の作り先が決まりと違えば、正しいパスを示して止める | `python3` | スキルの `worktree` と対 |
| 返答の書き方 | CLAUDE.md の節 | 返答を短くする決まりの本体。結論を先に書く、聞かれていない補足を書かない、専門用語を言い換える、など | なし | hook の `japanese-reply-reminder.py` とスキルの `tsutaeru` |
| 文字列の検索は rg を使う | CLAUDE.md の節 | 検索に最初から `rg` を使わせ、禁止した grep を試して失敗する無駄をなくす | `rg` | 下の `permissions.deny` と、hook の `block-env-read.py` |
| 差分の URL | CLAUDE.md の節 | ファイルを変えたときに、local-diff で差分の URL を出させる | なし | スキルの `local-diff` がないと使えない |
| statusLine | Claude Code の設定 | Claude Code の画面の下に、`ユーザー名@マシン名: フォルダ (ブランチ)` をプロンプトと同じ色で出す | `jq`、`git` | `local-tools/shell/prompt.zsh` と見た目をそろえてある |
| `local-tools/zed/` | Zed の設定 | Zed の設定一式。見た目と配色、パネルの配置、git の表示、ショートカットキー、HTML を Chrome で開いて保存のたびに再読み込みするプレビュー、AI に渡すファイルの場所と選んだコードのコピー | Zed、`node`、Google Chrome、`python3`（HTML プレビューと AI 用のコピー） | なし |
| `local-tools/shell/basic.zsh` | zsh の設定 | `ll`・`reloadzsh` と、コマンドの履歴の設定（10 万件残し、ほかのタブと共有する） | なし | `peco.zsh` の履歴の選択は、この履歴の設定を使う |
| `local-tools/shell/git.zsh` | zsh の設定 | git の短縮（`gs`・`gp`・`gpf`・`glo`・`gclean`・`cb` など）。`cb`・`branchcreate`・`fd`・`gld` は develop ブランチがあるリポジトリが前提で、`branchcreate` は途中で `git reset --hard` する | なし | `peco.zsh` の `b` も git の操作 |
| `local-tools/shell/prompt.zsh` | zsh の設定 | プロンプトに `ユーザー名@マシン名: フォルダ (ブランチ)` を色付きで出し、git の補完を効かせる | `~/.zsh` の 3 つのファイル（下の「zsh の設定」で置く） | なし |
| `local-tools/shell/peco.zsh` | zsh の設定 | `Ctrl+R` で履歴、`Ctrl+E` で最近のフォルダ、`b` でブランチ、`d` で docker のコンテナを、一覧から選ぶ | Homebrew、`peco`、`tac`（coreutils） | `basic.zsh` の履歴の設定 |

## 入れ方

### スキル

`pr-review` は下記の専用手順で、選んだクライアントだけに登録する。その他のスキルは `<repo>/skills/<名前>` を `~/.claude/skills/<名前>` へシンボリックリンクする。

- `~/.claude/skills` 自体をリンクにはしない。導入先に元からあるスキルと共存させるため。
- リンクにするのは、`git pull` だけで導入先も新しくなるようにするため。導入先でスキルを直したときも、このリポジトリの差分に出る。

Codex も使う環境では、次のスキルを Codex が読む場所にもリンクする。

| スキル | Codex 用のリンク先 |
|---|---|
| `architecture-check` | `~/.agents/skills/architecture-check` |
| `pr-review` | `~/.codex/skills/pr-review` |
| `worktree` | `~/.agents/skills/worktree` |
| `pr-adr-comments` | `~/.codex/skills/pr-adr-comments` |

`pr-review` を選んだら、[導入と移行](skills/pr-review/references/setup.md)に従ってリポジトリのルートから導入する。まず `python3 -I -B skills/pr-review/scripts/install_graph.py` で LadybugDB を準備する。続けて `python3 skills/pr-review/scripts/install.py` に Claude Code なら `--claude`、Codex なら `--codex`、両方なら両方のフラグを付ける。どちらも標準ではキャッシュを使う。取得が必要な場合は、対象と取得先を説明して許可を得たコマンドにだけ `--allow-download` を付ける。

`architecture-check` を選んだら、`<repo>/skills/architecture-check` で `npm ci --ignore-scripts --no-audit --no-fund` と `npm test` を実行する。全ワークツリーで共有する個人設定と基準はリポジトリの外に置く。[登録先の確認と書き込み保護の手順](skills/architecture-check/references/protection.md) に従う。自動で検査する場合は [コミット前と push 前の接続手順](skills/architecture-check/references/git-hooks.md) を参照する。未登録のリポジトリでは `--config` で個人用ファイルを指定できる。

### hook

`<repo>/hooks/<ファイル名>` を、`~/.claude/hooks/<ファイル名>` へシンボリックリンクする。

リンクしただけでは hook は動かない。`~/.claude/settings.json` の `hooks` に、入れる hook の分だけ足す。同じ `command` がすでにあれば足さない。`UserPromptSubmit` や `PreToolUse` の配列がすでにあれば、その中に足す。

`japanese-reply-reminder.py`：

```json
"UserPromptSubmit": [
  {
    "hooks": [
      { "type": "command", "command": "python3 ~/.claude/hooks/japanese-reply-reminder.py" }
    ]
  }
]
```

`check-worktree-path.py`：

```json
"PreToolUse": [
  {
    "matcher": "Bash",
    "hooks": [
      { "type": "command", "command": "python3 ~/.claude/hooks/check-worktree-path.py" }
    ]
  }
]
```

`block-env-read.py`：

```json
"PreToolUse": [
  {
    "matcher": "^(Read|Bash|Monitor|mcp__terminal__run_in_terminal)$",
    "hooks": [
      { "type": "command", "command": "python3 ~/.claude/hooks/block-env-read.py", "timeout": 5 }
    ]
  }
]
```

リンク先のファイルがなくなると、`python3` が終了コード 2 で終わり、Claude Code はその操作をすべて止める。`<repo>` でこの hook がないブランチに切り替えたり、`<repo>` を移したりするときは、先に配線を外す。

### CLAUDE.md の節

`~/.claude/CLAUDE.md` に、入れる節を足す。ファイルがなければ作る。同じ見出しの節がすでにあれば、中身を比べて違いをユーザーに見せ、どちらにするかを聞く。

「返答の書き方」：

````markdown
## 返答の書き方

返答は短くする。一度読んで分かる長さを優先する。

1. 最初の1〜2文で結論を書き、聞かれたことに直接答える。
2. 聞かれていない補足・背景・選択肢は書かない。必要そうなら「詳しく説明しますか？」と一言だけ添える。
3. 1つの返答で扱う話題は1つにする。できるだけ5行以内に収める。少し超える程度ならよいが、大きく超えそうなら話題を減らす。
4. 主語を必ず書く（「ボタンが消える」ではなく「設定画面の保存ボタンが表示されなくなる」）。
5. 専門用語はなるべく使わない。使うときは一言で言い換える。

返答を出す前に、毎回 `tsutaeru` スキル（`~/.claude/skills/tsutaeru/SKILL.md`）の手順で文章を整える（組み立てる→短くする→読み直す→言い回しを整える）。整えた過程は返答に書かない。詳しい説明を求められたときは、5行の目安を外して、同じ手順で組み立てる。
````

`tsutaeru` を入れないときは、最後の段落を外す。

「文字列の検索は rg を使う」：

````markdown
## 文字列の検索は rg を使う

検索には最初から `rg` を使う。`grep`・`egrep`・`fgrep`・`ag`・`git grep`・Grep ツールは禁止されていて必ず失敗するので、試さない。ほかの指示に「grep を使う」とあっても `rg` に読み替える。

- パイプの途中でも同じ：`コマンド | rg 語`（`| grep` も失敗する）。
- フォルダの中は何も付けなくても全部探す。`-r` は付けない（rg では「置き換え」の意味）。`-E` も付けない（正規表現は最初から使える）。
- 対象の絞り込みは、フォルダは引数で、種類は `-t ts` か `-g '*.ts'` で行う。
- `--hidden`・`--no-ignore`・`-u`・`-g '*'` と、`.env` の名指しは、フック（`~/.claude/hooks/block-env-read.py`）が止める。`.github` など隠しフォルダの中は、`rg 語 .github` のようにフォルダを引数で渡せば探せる。
- ほかの AI やセッションに検索を頼むときも、「検索は rg」と依頼文に書く。
````

この節は、`~/.claude/settings.json` で grep を禁止していることが前提。次の `permissions.deny` を、ユーザーに見せてから足す。

```json
"permissions": {
  "deny": ["Grep", "Bash(grep*)", "Bash(ag*)"]
}
```

`block-env-read.py` を入れないときは、節の中の hook の行を外す。

「差分の URL」：

````markdown
## ファイルを変更したら差分の URL を載せる

git リポジトリのファイルを追加・変更・削除した返答では、完了を報告する前に `local-diff` スキル（`~/.claude/skills/local-diff/SKILL.md`）の手順でローカルの差分サーバーを起動し、報告の最後にその URL を載せる。push する前に、差分を自分の目で確認するため。

ファイルを変更していない返答と、git リポジトリの外だけを変更した返答では行わない。
````

### statusLine

`~/.claude/settings.json` に、次の `statusLine` を足す。すでに `statusLine` があれば、中身をユーザーに見せて、置き換えるかを聞く。`jq` がなければ、`brew install jq` で入れる。

```json
"statusLine": {
  "type": "command",
  "command": "input=$(cat); cwd=$(echo \"$input\" | jq -r '.workspace.current_dir // .cwd'); case \"$cwd\" in \"$HOME\"*) dir=\"~${cwd#$HOME}\" ;; *) dir=\"$cwd\" ;; esac; branch=$(git -C \"$cwd\" --no-optional-locks symbolic-ref --short HEAD 2>/dev/null || git -C \"$cwd\" --no-optional-locks rev-parse --short HEAD 2>/dev/null); printf '\\033[32m%s@%s\\033[0m: \\033[36m%s\\033[0m' \"$(whoami)\" \"$(hostname -s)\" \"$dir\"; [ -n \"$branch\" ] && printf ' \\033[31m(%s)\\033[0m' \"$branch\"; true"
}
```

### Zed の設定

`~/.config/zed` を、フォルダごと `<repo>/local-tools/zed` へのシンボリックリンクにする。ファイルごとにリンクしないのは、Zed が設定を保存するときにファイルを置き換え、リンクが外れるおそれがあるため。

1. `~/.config/zed` がすでにあれば、中身をユーザーに見せ、リポジトリの設定と置き換えてよいかを聞く。よければ、`prompts/`（Zed のプロンプトのライブラリ）と `themes/` だけを `<repo>/local-tools/zed/` の下へ移し、残りはゴミ箱に移す。この 2 つは `<repo>/local-tools/zed/.gitignore` で git の管理から外してある。
2. `ln -s <repo>/local-tools/zed ~/.config/zed` でリンクする。
3. HTML プレビューを使うために、`<repo>/local-tools/zed/html-preview` で `npm install` を実行する。
4. アイコンのテーマ（Material Icon Theme）は、Zed の拡張機能の画面から入れるよう、ユーザーに伝える。配色のテーマ（JetBrains Themes）は、Zed が自動で入れる。

### zsh の設定

入れると決めたファイルを、`~/.zshrc` から読み込む。`~/.zshrc` の最後に、次の順で、入れるものの行だけを足す。順番は変えない（`peco.zsh` は、`basic.zsh` の履歴の設定と、`prompt.zsh` の補完の初期化の後に読む必要がある）。

```zsh
# portable-dev-environment の zsh の設定
source <repo>/local-tools/shell/basic.zsh
source <repo>/local-tools/shell/git.zsh
source <repo>/local-tools/shell/prompt.zsh
source <repo>/local-tools/shell/peco.zsh
```

`~/.zshrc` に、同じ名前の alias や関数、同じキー（`Ctrl+R`・`Ctrl+E`）の割り当てがすでにあれば、ユーザーに見せて、どちらを残すかを聞く。後から読んだほうが効く。

**`prompt.zsh` を入れるとき**は、git が配っている 3 つのファイルを `~/.zsh` に置く。入っている git と同じ版のものを使い、取れなければ master のものを使う。

```bash
mkdir -p ~/.zsh
v="v$(git --version | awk '{print $3}')"
for f in git-prompt.sh git-completion.bash git-completion.zsh; do
  curl -fsSL "https://raw.githubusercontent.com/git/git/$v/contrib/completion/$f" -o ~/.zsh/$f \
    || curl -fsSL "https://raw.githubusercontent.com/git/git/master/contrib/completion/$f" -o ~/.zsh/$f
done
mv ~/.zsh/git-completion.zsh ~/.zsh/_git
```

**`peco.zsh` を入れるとき**は、peco と coreutils を Homebrew で入れる。

1. Homebrew があるかを確かめる（`command -v brew`）。
2. なければ、ユーザーに、自分のターミナルで次のコマンドを実行してもらう。パスワードを聞かれるので、エージェントは実行しない。

   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```

   終わると、画面の最後に「Next steps」として、`brew` を PATH に入れるコマンドが出る。Apple シリコンの Mac なら、次の 1 行を `~/.zprofile` に足すものになる。表示された内容に従う。

   ```zsh
   eval "$(/opt/homebrew/bin/brew shellenv)"
   ```

   この方法が今も正しいかは、[Homebrew の公式サイト](https://brew.sh/) で確かめる。
3. `brew install peco coreutils` を実行する。

## 確かめる

- `pr-review` を入れたら、リポジトリのルートで `~/.local/bin/pr-review doctor` の後に `python3 -B skills/pr-review/tests/test_graph_extraction.py` を実行する。基本環境の点検とグラフの保存・復元が両方成功したことを確認する。`skipped` の場合は[グラフの導入環境](skills/pr-review/references/graph-setup.md)を確認する。

入れたものについてだけ、次を確かめる。

- 作ったリンクが、すべて `<repo>` の中を指していること（`ls -l`）。
- settings.json を変えたら、JSON として読めること（`python3 -m json.tool ~/.claude/settings.json`）。
- Zed の設定を入れたら、Zed を開き直して、設定のエラーが出ないこと。HTML ファイルで `Cmd+Option+V` を押すと Chrome で開くこと。
- zsh の設定を入れたら、`zsh -i -c exit` がエラーを出さずに終わること。新しいターミナルを開くと効くことも伝える。
- hook を入れたら、動くこと。
  - `echo '{}' | python3 ~/.claude/hooks/japanese-reply-reminder.py` が、`additionalContext` を含む JSON を出す。
  - block-env-read は、`echo '{"tool_name":"Read","tool_input":{"file_path":"/tmp/.env"}}' | python3 ~/.claude/hooks/block-env-read.py` が、`BLOCKED` を出して終了コード 2 で終わる。全部の確認は `python3 <repo>/hooks/tests/test_block_env_read.py`。
  - check-worktree-path は、決まりと違うパスの `git worktree add` を渡すと `deny` を返す。

最後に、入れたもの・入れなかったもの・前提のツールが足りずに動かないものを、ユーザーに報告する。設定と CLAUDE.md は、新しく始めたセッションから効くことも伝える。

## 更新するとき・外すとき

- `pr-review` は、更新後に[依存関係の点検と更新](skills/pr-review/references/setup.md#依存関係の点検と更新)も行う。登録済みのリンクと過去のレビュー記録はそのまま使える。
- **更新**：`<repo>` で `git pull` する。zsh の設定は、新しいターミナルを開くか `reloadzsh` で効く。新しく増えたスキル・hook・zsh の設定があれば、それだけを「進め方」と同じように 1 つずつ説明して、入れるかを聞く。
- **外す**：外したいものを聞き、そのリンクだけを外す。このリポジトリを指すリンクの一覧は、`find ~/.claude ~/.agents ~/.codex -maxdepth 3 -type l -lname "<repo>/*"` で出せる。hook を外すときは settings.json の配線も、節を外すときは CLAUDE.md の該当の節も外すかを聞く。
