# 抽出カードの提出（--graph）

`pr-review submit ID --finish` に JSON を標準入力で渡す。分割時は最後だけ `--finish`。DB は直接編集しない。例の番号・内容・行は確認した事実に替える。

```json
{
  "about":{"change":"検索件数の表示を変える。","know":[]},
  "reviews":{"E1":{"result":"論点","note":"空の配列でも長さに1を足す。","topics":["F1"]}},
  "findings":[{
    "key":"F1","kind":"指摘","title":"検索結果が空でも1件と表示される",
    "brief":"利用者が存在しない商品を探す。","when":"検索結果が空のとき。",
    "scope":"含まれる","fix":"配列の長さをそのまま返す。",
    "touch":["repo/a.ts:2"],"size":"数行","tests":"数行",
    "decide":"なし","risk":"1件のときも表示を確認する。","unsure":"なし",
    "harm":"表示・URL がおかしい","place":"a.ts",
    "premise":"一覧には該当する商品だけが並ぶ。","trouble":"件数と一覧が合わない。",
    "before_answer":"いいえ","before_why":"空配列なら0を返した。",
    "before_refs":["before/a.ts:2"],"refs":["repo/a.ts:2"],
    "weight":"中","happens":"絞り込む → 結果が空になる → 1件と出る。",
    "recover":"条件を戻しても件数はずれる。","purpose":"実際の件数を示せない。"
  }],
  "checks":[{"id":"問い1","result":"反例あり","findings":["F1"]}],
  "omitted":[]
}
```

## カードと問い

- `reviews` は全 E の抽出材料への判断。必要な原文だけ確かめる。全差分の通読・既読申告は不要。`checked`・`axes`・`comparisons` は省く。
- result は論点／未確認／対象外。note に具体的理由を1〜500字で書く。論点だけ topics に候補の key か相談番号を重複なく1件以上入れる。相談は取りまとめ役が同時に `"consultations":{"相談1":"件数計算を共通化するか。"}` の形で添える（各500字以内）。
- `checks` は全問に各1回答。反例ありは全該当候補の key、未確認は note に不足情報を書き、条件付きの候補があれば結ぶ。反例なしは note に理由、refs に根拠行の配列を入れ、候補は結ばない。
- 利用先を追う問いの反例なしには reason（結果が同じ／目的が違う）、入力の有無 occurs（ある／ない／不明）、outcomes が必要。全利用先を各1回 `{"site":"repo/a.ts:3","result":"空なら隠す","refs":["repo/a.ts:4"]}` の配列で示す。site は問いの参照先、結果は160字以内、根拠は利用先の範囲内。入力が来ないだけでは否定できない。

## 候補と分担

- about は取りまとめ役が1回。change は80字、know は各60字で3件まで。候補ゼロなら findings は []。同じ操作・結果は根拠をまとめ、独立した修正には別の key を使う。
- 条件付きの実害も指摘に残し、unsure に未確認点と確かめ方を書く。仕様未決なら「抜け」。weight・happens・recover・purpose を省き、decide に人の判断事項、undecided に未決事項、now に現状を書く。title は70字、brief・when・fix・decide・risk・unsure は各60字以内。
- refs に変更後の根拠を1行以上（説明文は desc.md:行）。変更前も同じ操作で起きたかを「はい／いいえ／不明」で答える。不明のときだけ before_refs は空でよい。問い以外の候補外は omitted に title（120字）、note（理由300字）、refs（根拠行、なければ []）を持つ配列で残す。
- 担当者は `pr-review submit ID --part E1` で担当 E の判断・全問・候補・候補外だけを提出。同時に出す候補だけ参照する。相談があれば提出前に取りまとめ役へ引き継ぐ。
- `pr-review status ID` で不備を確認し、同じ key・問い番号・候補外の題で訂正。未登録の判断と相談も再提出する。確定前の受理済み候補の訂正は取りまとめ役が元の key に `"replace":true` を添える。
