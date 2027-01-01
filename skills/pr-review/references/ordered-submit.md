# 1件ずつの提出（--graph --brief）

1. 届いた1件を `--page` 順に読み、最終ページの受付符号を JSON 最上位の `turn` にそのまま写す。例の符号・番号・根拠行は毎回置き換える。詳細に限り context・batch・read を使う。
2. `pr-review submit ID` の標準入力に JSON を1つ渡す。受理後は自動で届く次の資料に進む。本人の操作は不要。不明点は飛ばさず「未確認」と理由を残す。中断時は `pr-review brief ID` または `pr-review resume ID` で再表示。書式は `pr-review format ID`。
3. `--part` や途中の `--finish` は使わない。全件受理後に `pr-review finish ID` で手元の記録を確定する。投稿しない。

## 概要

`{"turn":"符号","about":{"change":"検索件数の表示を変える。","know":[]}}`

change は80字、know は各60字で3件まで。

## カード

```json
{
  "turn":"符号",
  "reviews":{"E1":{"result":"論点","note":"空配列でも長さに1を足す。","topics":["F1"]}},
  "findings":[{
    "key":"F1","kind":"指摘","title":"検索結果が空でも1件と出る",
    "brief":"利用者が存在しない商品を探す。","when":"検索結果が空のとき。",
    "scope":"含まれる","fix":"配列の長さを返す。","touch":["repo/a.ts:2"],
    "size":"数行","tests":"数行","decide":"なし","risk":"1件時も確認する。",
    "unsure":"なし","harm":"表示・URL がおかしい","place":"a.ts",
    "premise":"該当商品だけが並ぶ。","trouble":"表示と実数が違う。",
    "before_answer":"いいえ","before_why":"空なら0を返した。",
    "before_refs":["before/a.ts:2"],"refs":["repo/a.ts:2"],
    "weight":"中","happens":"絞り込む → 結果が空でも1件と出る。",
    "recover":"条件を戻してもずれる。","purpose":"実数を示せない。"
  }]
}
```

reviews は今の E だけ。result は論点／未確認／対象外。note に具体的理由を1〜500字で書く。論点のときだけ topics に候補の key か相談番号を重複なく1件以上入れる。相談はカードの回だけ `"consultations":{"相談1":"件数計算を共通化するか。"}` を同時に添える（各500字以内）。

## 問い

`{"turn":"符号","checks":[{"id":"問い1","result":"未確認","note":"本番で選ばれる設定が不明。"}]}`

checks は今の問い1件だけ。反例ありなら `"findings":["F1"]` で該当候補をすべて示す。反例なしなら候補を結ばず note に理由、refs に根拠行の配列を書く。

利用先を追う問いの反例なしには reason（結果が同じ／目的が違う）、入力の有無 occurs（ある／ない／不明）、outcomes も必要。全利用先を各1回 `{"site":"repo/a.ts:3","result":"空なら隠す","refs":["repo/a.ts:4"]}` の配列で示す。site は問いの参照先、結果は160字以内、根拠は利用先の範囲内。入力が来ないだけでは否定できない。

## カード・問い共通

対応する候補は同じ提出の最上位 findings に入れる。条件付きの実害も指摘に残す。仕様未決なら「抜け」。weight・happens・recover・purpose を省き、decide に人の判断事項、undecided に未決事項、now に現状を書く。refs に変更後の根拠を1行以上。変更前の発生が「不明」のときだけ before_refs は空でよい。問い以外の候補外は omitted に title・note（理由）・refs（根拠行、なければ []）を持つ配列で残す。
