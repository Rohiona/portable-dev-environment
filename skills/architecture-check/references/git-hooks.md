# コミット前と push 前の検査

保護された版を設置している環境では、利用者が承認した版の入口を使う。以下の初期接続例で現用のフックを置き換えない。検査の作業フォルダや候補版の編集は、確認済みの版を更新する操作から分ける。更新と復旧は本人の端末から行う。

| 時点 | 比較元 | 比較先 |
| --- | --- | --- |
| pre-commit | HEAD の指摘数に、[マージ中](merge-index.md) は取り込み元での増加分を加える | Git のインデックス |
| pre-push | 送信対象ごとに計算した、登録先のブランチとの分岐点 | 送信する各ブランチやタグの先端のコミット |

コミット時に検査を通らず残った違反も、送信前に検出できる。手元だけにある修正や新規ファイルは送信対象に含めない。同じコミットは一度だけ調べ、削除する参照は除外する。途中のコミットで発生し、先端ですでに解消した違反は検出しない。送信時のフック自体が実行されない場合は検査できない。

## 接続前の確認

1. リポジトリのルートで `git rev-parse --path-format=absolute --git-path hooks` を実行し、対象がそのリポジトリ専用の個人用フックか確認する。組織で共有するフックや他のリポジトリの設定は変更しない。
2. [個人設定と比較先](protection.md) を確認する。`--require-shared --status --json` で `shared` が true であること、`comparison.baseRef` と `comparison.mergeBase` が意図したものか確認する。
3. 既存のフックを保存し、既存の検査と終了コードを維持する。ほかの検査のための早期終了より前に追加する。以下の `<skill>` は各ワークツリーから参照できるスキルの絶対パスに置き換える。

複数の参照を送る場合は、比較先のコミットを実行開始時に一度だけ確定する。チェックアウトしているブランチと送信対象が異なっても、対象ごとに分岐点を求める。同じ分岐点の検査結果はその実行中だけ再利用する。分岐点の登録がないリポジトリでは従来の固定ベースラインが必要になる。

### pre-commit

```sh
python3 -E -s -B "<skill>/scripts/check.py" --require-shared --staged >&2 || exit $?
```

### pre-push

Git が標準入力に渡す参照の一覧を [pre_push.py](../hooks/pre_push.py) に渡す。既存のフックが標準入力を使わない場合は次の一行で足りる。

```sh
python3 -I -B "<skill>/hooks/pre_push.py" --require-shared >&2 || exit $?
```

標準入力を使う既存の検査があれば、最初に一覧を一度だけ読み、両方の検査に渡す。`<既存の検査>` は元のコマンドに置き換え、必要な引数も維持する。

```sh
push_updates=$(cat) || exit $?
write_architecture_push_updates() {
  if [ -n "$push_updates" ]; then
    printf '%s\n' "$push_updates"
  fi
}
write_architecture_push_updates | "<既存の検査>" || exit $?
write_architecture_push_updates | python3 -I -B "<skill>/hooks/pre_push.py" --require-shared >&2 || exit $?
```

警告だけなら継続する。規則違反があるときは終了コード 1、解析不能、基準の不一致、送信対象がコミットとして読めない場合や対象ファイルが一つもない場合は 2 で停止する。

## 送信せずに検証する

リポジトリのルートで次を実行すると、現在の HEAD を送る想定でアーキテクチャ検査だけを試せる。既存の品質検査は別に確認する。

```sh
oid=$(git rev-parse --verify HEAD) || exit $?
printf 'HEAD %s refs/heads/check %s\n' "$oid" "$oid" | python3 -I -B "<skill>/hooks/pre_push.py" --require-shared
```

Git フック全体の動作確認には `git hook run pre-commit` と `git hook run --to-stdin=<送信予定の一覧ファイル> pre-push -- <リモート名> <宛先>` が使える。実行前に、既存のフックが行う操作も確認する。
