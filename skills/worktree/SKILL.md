---
name: worktree
description: git のワークツリーを作る・片付けるときの置き場所と手順。ワークツリーは必ず ~/Projects/.worktrees/<リポジトリ名>/<ブランチ名そのまま> に作り、~/Projects の直下や /tmp・スクラッチパッドには作らない。「ワークツリー作って」「worktree で作業して」「別ブランチをチェックアウトして並行で見たい」「ワークツリー整理して」などの依頼のほか、PR のレビュー・rebase・積み直し・統合の確認のために自分でワークツリーを作るときにも、名前の指定がなくても使う。Claude Code や Codex のアプリが自分で作って管理するワークツリー（<リポジトリ>/.claude/worktrees など）は対象外。
---

# worktree

ワークツリーの置き場所を1か所に集め、作業が終わったら片付ける。置き場所が散らばると、どのフォルダがどのブランチか分からなくなり、フォルダを消した後の記録やブランチが残り続ける（あるリポジトリでは、~/Projects 直下と /tmp に70個近くのワークツリーと100本以上のブランチが残っていた）。

## 置き場所

```
~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>
```

- `<リポジトリ名>` は、元のリポジトリのフォルダ名（`basename $(git rev-parse --show-toplevel)`）。
- `<ブランチ名>` は、ブランチ名を**そのまま**使う。`/` も変えない（`topic/search-api` → `~/Projects/.worktrees/my-app/topic/search-api`）。ブランチ名からすぐにフォルダを見つけられるようにするため。省略・言い換え・`-` への置き換えはしない。
- ブランチを持たない一時的な確認（`--detach`）だけは、`detached/review-pr44` のように `detached/` の下に目的が分かる名前で作る。
- 一時的なレビューや統合の確認でも、ここに作る。/tmp やスクラッチパッドに作ると、フォルダが先に消えて記録だけが残る。
- アプリが作るワークツリーも、同じ決まりにそろえる。
  - Claude Code のデスクトップアプリは、2026-11-12 から置き場所の設定を `~/Projects/.worktrees` にした。アプリはセッション名でフォルダを作り、ブランチは `claude/<セッション名>` になるので、フォルダ名とブランチ名がずれることがある。
  - ずれていたら、`~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>` に配置し直す（下の「まとめて整理する」）。設定を変える前にできた `<リポジトリ>/.claude/worktrees/` のものも同じ。
  - ただし、そのワークツリーを使っているセッションが動いている間は動かさない。セッションの作業フォルダが消えて、作業が続けられなくなる。Claude Code では `list_sessions` で、そのフォルダのセッションが動いていない（idle・done・アーカイブ済み）ことを確かめてから動かす。確かめられないときは、ユーザーに聞く。
- このスキルの正本は portable-dev-environment の `skills/worktree`。`~/.claude/skills/worktree` と、Codex が読む `~/.agents/skills/worktree` は、そこへのシンボリックリンク。直すときは正本を直す。

## 作る

```bash
REPO=$(git rev-parse --show-toplevel)
NAME=$(basename "$REPO")
git -C "$REPO" fetch origin
# 既存のリモートのブランチを使う
BRANCH=topic/search-api
git -C "$REPO" worktree add ~/Projects/.worktrees/$NAME/$BRANCH $BRANCH
# 新しいブランチを切る
BRANCH=topic/new-work
git -C "$REPO" worktree add -b $BRANCH ~/Projects/.worktrees/$NAME/$BRANCH origin/develop
# ブランチを作らずに見るだけ
git -C "$REPO" worktree add --detach ~/Projects/.worktrees/$NAME/detached/review-pr44 origin/feature/search-history
```

- ワークツリーの中でブランチを切り替えたり名前を変えたりしない。フォルダ名とブランチ名がずれる。別のブランチで作業するなら、別のワークツリーを作る。

- 作ったら、パスとブランチをユーザーへの報告に書く。
- 依存のインストールは、そのワークツリーの中で行う。`node_modules` をシンボリックリンクで共有しない。git のフックも止めない。

## 片付ける

作業が終わったら（PR をマージした、レビューが済んだ、確認が終わった）、そのセッションの中で片付ける。

1. 状態を確かめる。未コミットの変更と、リモートにないコミットがないこと。
   ```bash
   git -C <ワークツリー> status --short
   git -C <ワークツリー> log --oneline @{upstream}..HEAD 2>/dev/null   # 上流がないときは下の「リモートにないか」で見る
   ```
2. 問題がなければ消す。`git -C "$REPO" worktree remove <ワークツリー>`。
3. ブランチも要らなければ消す。リモートに同じ中身があれば `git branch -D <ブランチ>`。
4. フォルダだけ消えた記録が残っていれば `git -C "$REPO" worktree prune`。

**消す前に止まって確認すること**

- 未コミットの変更がある。→ 中身をユーザーに見せる。消すなら先に `git diff` と未追跡のファイルを保存する。
- リモートにないコミットがある。→ 同じ内容がリモートにあるか（rebase やスカッシュで SHA が変わっただけか）を確かめてから、ユーザーに確認する。
- 開いている PR の元のブランチ・向き先のブランチ。→ ローカルのブランチを消すのはよいが、リモートのブランチは消さない。
- ほかのセッションが使っているかもしれないワークツリー。

## まとめて整理する

「ワークツリー整理して」と言われたら、同梱のスクリプトで一覧を出し、分類を見せてから消す。

```bash
python3 ~/.claude/skills/worktree/scripts/status.py <リポジトリのパス>
```

ワークツリーごとに、パス、ブランチ、未コミットの数、リモートにないコミットの数、置き場所が決まりどおりか（フォルダ名がブランチ名と同じか）を出す。ローカルのブランチについても、ワークツリーで使っているか、リモートにないコミットがあるかを出す。

- 未コミット0・リモートにないコミット0のものは、まとめて消してよいか1回だけ確認して消す。
- それ以外は、1件ずつ中身を見せて決めてもらう。
- 「決まりの外」「名前がブランチと違う」「アプリ（要配置し直し）」のワークツリーは、`git worktree move <今のパス> ~/Projects/.worktrees/<リポジトリ名>/<ブランチ名>` で配置し直す。移す先の親フォルダ（`topic/`、`claude/` など）は先に `mkdir -p` で作る。ブランチを持たないものは `detached/<目的>` に移す。
- アプリが作ったものは、上の「動いているセッションがないこと」を確かめてから動かす。
