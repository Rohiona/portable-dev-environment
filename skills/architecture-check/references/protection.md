# 個人用の設定を保護する

## 利用者が初めて登録するとき

1. 対象のリポジトリのルートで `python3 "<skill>/scripts/check.py" --profile-dir` を実行し、保存先を確認する。Git が出力する共通ディレクトリを使うため、同じリポジトリのリンクされたワークツリーでは保存先が同じになる。
2. 利用者の端末でそのディレクトリを作成し、自分で確認した `architecture.json` を置く。`--require-shared --full` で表示した指摘のうち、どれを既存の違反として扱うか確認する。`scope` を `all` にした規則は毎回検査する。
3. 利用者が確認した比較先を `~/.config/architecture-check-git/<名前>-<識別値>/comparison.json` に記録する。ディレクトリ名には手順 1 の出力の末尾を使う。比較ファイルは書き込み権限のない通常ファイルとする。設定や比較先はチームのリポジトリに保存しない。
4. `--status --json` で `shared` が true、`comparison.baseRef` が想定したリモート追跡ブランチであることを確認する。分岐点から比較する場合は `baseline` が null になる。別のワークツリーでも同じ比較設定が使われるか確かめる。

```json
{
  "baseRef": "refs/remotes/origin/develop",
  "exceptions": []
}
```

例外を認めるときは、利用者が検査の `--json` で確認した `key` 配列、認める件数 `count`（正の整数）、理由 `reason` を一組として `exceptions` 配列に記録する。対象は `scope: new` の規則に限る。例外がなければ空配列にする。以前の保存済み指摘を例外に変換しない。例外の追加・更新を AI に代行させない。

## 書き込みを止める

設定、基準、フックの実行ファイルは利用者が管理する。生成時のチェックサムは誤編集の検出用であり、同じ場所に書き込める人は計算し直せる。ファイルの保護と組み合わせて使う。

- macOS では設定と基準を所有者だけが読める状態にし、`chflags uchg` でロックする。保存先ディレクトリには読み取りと通過だけを許す。[protect.py](../hooks/protect.py) の写しを `~/.config/architecture-check-git/protect.py` に置き、同じ方法で保護する。
- [Claude Code の権限設定](https://code.claude.com/docs/en/permissions)で `Edit(~/.config/architecture-check/**)` を拒否し、[Codex の権限設定](https://developers.openai.com/codex/permissions/)では有効なプロファイルの filesystem に `"~/.config/architecture-check" = "read"` を加える。管理ツールによる設定の再生成時はこの指定が残ったか確認する。
- 比較設定と実行ファイルの保存先にも、Claude Code では `Edit(~/.config/architecture-check-git/**)` の拒否、Codex では `"~/.config/architecture-check-git" = "read"` を適用する。旧版の保護も維持する。
- [Claude Code](https://code.claude.com/docs/en/hooks) の利用者の settings.json、[Codex](https://developers.openai.com/codex/hooks/) の利用者の hooks.json にある `hooks.PreToolUse` 配列に登録する。`matcher` は Claude Code が `^(Bash|Edit|Write|MultiEdit|NotebookEdit|apply_patch|mcp__.*)$`、Codex が `^(Bash|apply_patch|mcp__.*)$`。各項目の `hooks` 配列に [macOS 用コマンド](../hooks/pre-tool-use.json) のオブジェクトを入れる。旧版を登録済みのときは該当のコマンドだけ置き換える。Codex では利用者が `/hooks` で変更後の内容を確認し、信頼したフックが実行される。

実行ファイルが見つからない場合は警告を返し、通常のツール操作は続ける。その間はフックによる検査が働かない。ファイル自体のロックと検査本体での基準更新の制限は別に働く。利用者が登録先を修復し、実際の起動コマンドでテストする。

この保護は AI の操作前だけに適用する。Git の commit、push、merge で検査を飛ばす指定、フックの場所を変える指定、Git が使用する hooks ディレクトリへの直接の変更、保護フォルダの移動や権限変更を止める。検索、比較、設定からのコピー、コミット文中の例示は許す。利用者のシェルにコマンドを遮断する設定は追加しない。

任意のプログラムの動作を完全に判定することはできない。検査本体も AI のセッションを識別する環境変数を確認する。同じ OS 利用者が保護やフック自体を解除できる環境では、意図的な回避まで防ぐ保証はない。

## 利用者が更新するとき

分岐点を使う場合は固定ベースラインを取り直す必要がない。比較先のリモート追跡ブランチが更新されると、次回の検査で新しい分岐点を計算する。比較先の変更や例外の追加にあたっては、変更内容を確認する。

利用者本人が端末で対象の保存先だけを書き込み可能にし、更新するファイルのロックを外す。更新後はすぐにファイルと保存先を保護し直す。通常の比較、`--full`、`--staged` の結果を照合し、基準のコミットと件数を確認する。中断した場合も保護を復元する。

## 旧版を退避するとき

退避と復元は利用者本人が端末で行う。AI は現役の設定と旧ファイルの識別までを担当し、保護の解除や移動は行わない。

1. 両アプリの実行中のセッションを確認する。旧フックを使うセッションは終了する。新しいセッションで `~/.config/architecture-check-git/protect.py` が登録され、有効なことを確認する。
2. `--require-shared --status --json` の `comparison` に意図した比較先と分岐点があり、`baseline` が null であることを確認する。固定基準を使うリポジトリの記録は残す。
3. 旧版の `~/.config/architecture-check/protect.py`、`~/.local/share/architecture-check/guards/protect.py`、対象リポジトリの `architecture-baseline.json` だけを候補にする。旧版と現役の `architecture.json` が同じ親ディレクトリを使うので、フォルダ全体を動かさない。
4. ファイルの元の場所と SHA-256 を控える。所有者だけが読める退避先に別々の名前で移し、移動先の内容と保護状態を確認する。元の親ディレクトリの権限も戻す。
5. 日常検査と送信前の検査を再現し、退避前と同じ結果か照合する。異常があれば元のパスが空であることを確認してから復元する。
