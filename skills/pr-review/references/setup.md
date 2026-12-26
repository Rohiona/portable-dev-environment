# 対話レビューの導入と移行

macOS または Linux で Python 3.10 以上、Node.js 20 以上、npm、uv または pip、Git（`--no-lazy-fetch` 対応版）、ripgrep を用意する。GitHub の PR を読む場合は、閲覧できるアカウントで `gh` にログインする。ローカルの比較と練習に GitHub は不要。

## 導入

長く使うチェックアウトのルートから実行する。

```sh
python3 skills/pr-review/scripts/install.py --codex
~/.local/bin/pr-review doctor
~/.local/bin/pr-review demo
```

- Claude Code にも使うなら `--claude` を加える。Claude Code だけの場合は `--claude` のみを指定する。実行中のアプリがスキルを読み直さない場合は新しいセッションを開く。
- インストーラーは npm と uv（なければ pip）で TypeScript と Lark をスキル内に導入する。依存関係の版とハッシュは固定している。Terraform の構文解析には同梱の python-hcl2 の文法とライセンスを使う。Terraform の実行やプロバイダーの設定は不要。
- CLI は `~/.local/bin/pr-review`、スキルは `~/.codex/skills/pr-review` や `~/.claude/skills/pr-review` から同じチェックアウトへリンクする。コマンドを名前で呼ぶには `~/.local/bin` を PATH に含める。
- 既存のリンクや旧版の単体スキルがある場合は一度止まる。中身を確認し、移行するときだけ `--replace` を加える。旧版スキルのディレクトリはそのまま残し、その中のファイルをリンクに切り替える。以前の登録は `~/.local/share/pr-review/backups/` に保存する。無関係なファイルがあるディレクトリは移動しない。
- 別のチェックアウトに切り替えるときは移行先から同じコマンドを `--replace` 付きで実行し、リンクの切り替えを確認してから古いチェックアウトを片付ける。通常の更新はリンク先に反映される。依存関係を更新したら導入コマンドを再実行する。
- 登録せず試すなら `--deps-only` を指定し、`skills/pr-review/scripts/pr-review` を直接使う。依存を導入済みの環境でリンクだけを作る場合は `--offline` を加える。

## 試す

`demo` は架空の指摘を2件作る。表示された ID を使い、`pr-review next ID` で1件を読み、`pr-review compare ID 指摘ID` で関連する候補を確認できる。`pr-review sessions` で一覧、`pr-review resume ID` で前回の表示に戻る。コメントは利用者が選択した分だけ下書きにする。投稿機能はない。

```sh
pr-review start --repo . --base main --head HEAD --brief
pr-review start --repo ./path/to/repository --pr 42 --brief
```

ローカルの比較にはコミット済みの2版を使う。`--repo` が英数字から始まる単独の名前なら `~/Projects` 直下から探す。相対パスには `./` を付ける。既定で保存済みの同じ版は再開する。更新後の解析器で作り直す場合は `--new` を加える。手元の履歴が足りない PR は `--fetch` を明示すると一時領域で取得する。

TypeScript の関連コードは初期資料に収まる範囲で抜粋する。必要な箇所の取得や担当ごとの資料の作り方は[関連コードと分担](parts.md)を参照する。

## この端末だけに置くデータ

- 変更前後のコードの写し、PR の説明、判断、下書きを `~/.local/share/pr-review/runs/` に保存する。旧版と共通で使える。`PR_REVIEW_RUNS` で別の保存先を選べる。コミットやクラウド同期の対象外を指定する。レビュー対象に機密情報がないことも事前に確認する。
- 設定は任意。対象版のガイドを選ぶには `~/.config/pr-review/projects.json` に下記のように書く。設定の場所は `PR_REVIEW_PROFILES` でも指定できる。対象のリポジトリからこの設定を読み込むことはない。
- キーは `owner/name` を優先し、次に `name` を探す。`core` は毎回渡す資料、`related` は必要なときだけ開く資料。変更したパスが正規表現 `match` に当たると対応する資料を追加する。ファイルは対象版の中の相対パスを使う。`workspace` はパッケージ横断の TypeScript と Firestore の解析を有効にする。設定を省略した場合は一般的なディレクトリ構成から判定する。

```json
{
  "example": {
    "intro": "共通の規約と画面仕様を確認する。",
    "workspace": true,
    "core": ["docs/README.md"],
    "rules": [
      {"match": "search", "related": ["docs/search.md"]}
    ]
  }
}
```

動作確認はスキルのディレクトリで `npm test` を実行する。架空の Git リポジトリと一時保存先を使い、実際の PR、外部 AI、投稿機能は使わない。
