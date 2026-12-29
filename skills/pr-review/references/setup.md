# PRレビューの導入と移行

macOS または Linux で Python 3.10 以上、Node.js 20 以上、npm、uv または pip、Git（`--no-lazy-fetch` 対応版）、ripgrep を用意する。GitHub の PR を読む場合は、閲覧できるアカウントで `gh` にログインする。ローカルの比較と練習に GitHub は不要。

## 導入

このツールを置いたチェックアウトのルートから実行する。

```sh
python3 skills/pr-review/scripts/install.py --codex
~/.local/bin/pr-review doctor
~/.local/bin/pr-review demo
```

- Claude Code にも使うなら `--claude` を加える。Claude Code だけの場合は `--claude` のみを指定する。実行中のアプリがスキルを読み直さない場合は新しいセッションを開く。
- npm で TypeScript、GitHub Actions 解析用の yaml、限定ビルド用の esbuild-wasm、隔離実行用の QuickJS（`quickjs-emscripten-core` と `@jitl/quickjs-wasmfile-release-sync`）を導入する。Lark は uv（なければ pip）で導入する。Terraform の構文解析には同梱の python-hcl2 の文法とライセンスを使う。
- CI のロック更新を調べる[対照実験](verification.md)だけは、導入済みの Terraform または Node.js と npm を使う。標準のインストール先、mise、tfenv、nvm の導入済み実体を探す。版の切り替えや自動ダウンロード、実プロバイダーの設定は行わない。
- CLI は `~/.local/bin/pr-review`、スキルは `~/.codex/skills/pr-review` や `~/.claude/skills/pr-review` から同じチェックアウトへリンクする。コマンドを名前で呼ぶには `~/.local/bin` を PATH に含める。
- 既存のリンクや旧版の単体スキルがある場合は一度止まる。中身を確認し、移行するときだけ `--replace` を加える。旧版スキルのディレクトリはそのまま残し、その中のファイルをリンクに切り替える。以前の登録は `~/.local/share/pr-review/backups/` に保存する。無関係なファイルがあるディレクトリは移動しない。
- 別のチェックアウトに切り替えるときは移行先から同じコマンドを `--replace` 付きで実行し、リンクの切り替えを確認してから古いチェックアウトを片付ける。通常の更新はリンク先に反映される。
- 依存を導入済みの環境でリンクだけを作る場合は `--offline` を加える。点検に失敗するとリンクの変更前に止まる。

## 依存関係の点検と更新

`skills/pr-review/scripts/pr-review verify` で、保存済みのレビューを開かずにローカルの依存と動作を点検できる。更新で依存が増えた場合や、未導入・版違いを指摘された場合は、このツールのチェックアウトのルートから次を実行する。

```sh
python3 skills/pr-review/scripts/install.py --deps-only
```

導入済みの固定版が揃っていれば `verify` だけを行う。不足があればオフラインでキャッシュを使う。画面検証用に React・React DOM・jsdom も含む。pip を使う場合は `skills/pr-review/.deps/wheels/` に固定ハッシュの Lark wheel を置ける。導入時のスクリプトは実行しない。登録先のリンクやレビュー対象のリポジトリは変更しない。

キャッシュ不足時は表示されたパッケージ名・固定版・取得元と必要な理由を本人に示し、ダウンロードしてよいか確認する。対象はこのツール自身の固定依存に限る。了承がある場合だけ `python3 skills/pr-review/scripts/install.py --deps-only --allow-download` を使う。登録時も同じく許可は今回の実行だけに適用する。承認を得る前に npm や pip で個別に取得しない。`--offline` は従来どおり導入済みの依存の点検とリンクの登録だけを行う。

### 画面の検証で React 18.2.0 が必要な場合

標準の 18.3.1 は変更しない。18.2.0 の組は `node skills/pr-review/scripts/engine/ui-runtime.cjs` でローカル npm キャッシュを点検する。検証時には対象版のファイルだけを読み込む。標準版も含めて実行前にハッシュを検査する。

キャッシュが足りない場合は `registry.npmjs.org` の `react@18.2.0` と `react-dom@18.2.0` のうち不足するものを示して本人に確認する。了承されたときだけ `node skills/pr-review/scripts/engine/ui-runtime.cjs --allow-download` で取得して、同じ台本を再実行する。検証対象の依存をインストールしたり、PR が指定した URL を使ったりしない。

## 試す

`demo` は架空の指摘で練習用の回を作る。表示された ID を使い、`pr-review list ID` で全件と検算結果を読み、気になる項目を `pr-review inspect ID 指摘ID` で確認できる。`pr-review sessions` で過去の回を探し、`pr-review resume ID` で確定前の進捗または確定後の一覧に戻る。どちらの表示でも本人の判断は登録されない。投稿機能はない。

```sh
pr-review start --repo . --base main --head HEAD --brief
pr-review start --repo ./path/to/repository --pr 42 --brief
```

ローカルの比較にはコミット済みの2版を使う。`--repo` が英数字から始まる単独の名前なら `~/Projects` 直下から探す。相対パスには `./` を付ける。既定で保存済みの同じ版は再開する。更新後の解析器で作り直す場合は `--new` を加える。手元の履歴が足りない PR は `--fetch` を明示すると一時領域で取得する。

TypeScript の関連コードは初期資料に収まる範囲で抜粋する。必要な箇所の取得や担当ごとの資料の作り方は[関連コードと分担](parts.md)を参照する。

## 構造と処理の重複

DRYの候補検出と実行比較はこのスキルの依存だけで使える。登録済みのアーキテクチャ検査を併用する場合は、同じチェックアウトの [architecture-check](../../architecture-check/SKILL.md) と、そこに固定された依存も必要。未導入の場合はそのディレクトリで `npm ci --ignore-scripts --no-audit --no-fund` を実行する。登録設定、Gitフック、保存済みの基準はこの操作では変わらない。

チーム規約に基づくレビュー専用の追加規則は [構造と重複の照合](structure.md) を参照する。解析器を更新しても過去の判断と証拠は元の回に残る。旧版の記録は検証の有無を区別し、候補外の題しかないものには「理由の記録なし」と示す。新方式での比較には `start --new` を使う。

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
