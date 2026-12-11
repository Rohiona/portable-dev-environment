# 導入手順（Claude Code が読んで実行する）

この手順は、Claude Code などの LLM が読んで、その環境に合わせて実行するためのもの。人は、このリポジトリを clone してから「development-skills の SETUP.md の手順で導入して」と頼む。

スキル・hook・CLAUDE.md の節は、全部をまとめて入れない。1 つずつ説明し、入れるかどうかをユーザーに決めてもらいながら入れる。環境や仕事によって要るものが違い、使わないスキルが入っていると、関係のない依頼でそのスキルが動いてしまうため。

## 守ること

- 導入先に元からあるスキル・hook・設定を、確かめずに消したり上書きしたりしない。同じ名前のものがあれば中身を比べ、違いをユーザーに見せて、置き換えるかを聞く。置き換えるときは、元のものをゴミ箱に移す。
- `~/.claude/settings.json` と `~/.claude/CLAUDE.md` は、ファイル全体を書き換えず、必要な箇所だけを足す。足す前に、足す内容をユーザーに見せる。
- 環境によって、パス・使っているエージェント・入っているツールが違う。この手順が合わないところは、ユーザーに聞いて合わせる。

以下、このリポジトリの場所を `<repo>` と書く（おすすめは `~/Projects/development-skills`）。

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
| `codex` | スキル | Codex CLI にコード生成・編集・レビューを任せる | `codex` | なし |
| `local-diff` | スキル | push 前の変更を、プルリクエストの差分画面のような見た目でブラウザに出す | `node` | CLAUDE.md の「差分の URL」の節を入れると、ファイルを変えるたびに使われる |
| `memory` | スキル | セッションをまたいで記録し、意味の近さで探す（SQLite + ChromaDB） | `uv`、`python3` | なし |
| `pr-adr-comments` | スキル | PR の差分に、変更の理由を説明する ADR インラインコメントを作る・付ける | `gh` | なし |
| `readme-scope` | スキル | README に何を書き、何を書かないかを決める | なし | 言い回しを整えるところは `tsutaeru` に任せる |
| `tsutaeru` | スキル | 日本語の文章を、伝わる順に組み立ててから、意味を変えずに自然な言い回しへ整える | なし | CLAUDE.md の「返答の書き方」の節から呼ばれる |
| `worktree` | スキル | git のワークツリーの置き場所（`~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>`）と、作り方・片付け方を決める | `python3`（一覧を出すスクリプト） | hook の `check-worktree-path.py` と対。スキルだけだと、置き場所を読み落としたときに止まらない |
| `graphviz-diagram-drawer` | スキル | 設計書に載せる図を、Graphviz の DOT で決まった体裁に描き、SVG にして HTML に埋め込む | `dot`、Noto Sans CJK JP（なくてもよい） | なし |
| `japanese-reply-reminder.py` | hook | 送信のたびに「日本語で、結論から、短く、主語を書いて返答する」という指示を足す | `python3` | CLAUDE.md の「返答の書き方」の節と対。hook は念押しだけなので、節がないと返答は短くならない |
| `check-worktree-path.py` | hook | `git worktree add` / `move` の作り先が決まりと違えば、正しいパスを示して止める | `python3` | スキルの `worktree` と対 |
| 返答の書き方 | CLAUDE.md の節 | 返答を短くする決まりの本体。結論を先に書く、聞かれていない補足を書かない、専門用語を言い換える、など | なし | hook の `japanese-reply-reminder.py` とスキルの `tsutaeru` |
| 差分の URL | CLAUDE.md の節 | ファイルを変えたときに、local-diff で差分の URL を出させる | なし | スキルの `local-diff` がないと使えない |

## 入れ方

### スキル

`<repo>/skills/<名前>` を、`~/.claude/skills/<名前>` へシンボリックリンクする。

- `~/.claude/skills` 自体をリンクにはしない。導入先に元からあるスキルと共存させるため。
- リンクにするのは、`git pull` だけで導入先も新しくなるようにするため。導入先でスキルを直したときも、このリポジトリの差分に出る。

Codex も使う環境では、次のスキルを Codex が読む場所にもリンクする。

| スキル | Codex 用のリンク先 |
|---|---|
| `worktree` | `~/.agents/skills/worktree` |
| `pr-adr-comments` | `~/.codex/skills/pr-adr-comments` |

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

詳しい説明を求められたときだけ、`tsutaeru` スキル（`~/.claude/skills/tsutaeru/SKILL.md`）の手順で組み立てる。
````

`tsutaeru` を入れないときは、最後の 1 文を外す。

「差分の URL」：

````markdown
## ファイルを変更したら差分の URL を載せる

git リポジトリのファイルを追加・変更・削除した返答では、完了を報告する前に `local-diff` スキル（`~/.claude/skills/local-diff/SKILL.md`）の手順でローカルの差分サーバーを起動し、報告の最後にその URL を載せる。push する前に、差分を自分の目で確認するため。

ファイルを変更していない返答と、git リポジトリの外だけを変更した返答では行わない。
````

## 確かめる

入れたものについてだけ、次を確かめる。

- 作ったリンクが、すべて `<repo>` の中を指していること（`ls -l`）。
- settings.json を変えたら、JSON として読めること（`python3 -m json.tool ~/.claude/settings.json`）。
- hook を入れたら、動くこと。
  - `echo '{}' | python3 ~/.claude/hooks/japanese-reply-reminder.py` が、`additionalContext` を含む JSON を出す。
  - check-worktree-path は、決まりと違うパスの `git worktree add` を渡すと `deny` を返す。

最後に、入れたもの・入れなかったもの・前提のツールが足りずに動かないものを、ユーザーに報告する。設定と CLAUDE.md は、新しく始めたセッションから効くことも伝える。

## 更新するとき・外すとき

- **更新**：`<repo>` で `git pull` する。新しく増えたスキルや hook があれば、それだけを「進め方」と同じように 1 つずつ説明して、入れるかを聞く。
- **外す**：外したいものを聞き、そのリンクだけを外す。このリポジトリを指すリンクの一覧は、`find ~/.claude ~/.agents ~/.codex -maxdepth 3 -type l -lname "<repo>/*"` で出せる。hook を外すときは settings.json の配線も、節を外すときは CLAUDE.md の該当の節も外すかを聞く。
