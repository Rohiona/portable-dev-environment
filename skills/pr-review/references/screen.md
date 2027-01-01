# React の画面を調べる

画面の部品を動かし、クリック、入力、履歴移動、通信の完了・失敗・中止、応答の順番などが表示にどう影響するかを確認する。実際の画面がこの部品に渡す値と、ユーザーがその操作に到達できる条件をコードでも確認する。

[Jest による検証](regression.md) を先に行う。道具が依存不足を確認してからの画面検証では、下記の `ui-preview ID` に `--item chat-1 --jest-repo 対象リポジトリ`、`probe ID chat-1` にも同じ `--jest-repo` を付ける。指摘 ID は実際の番号に合わせる。専用測定では実行側が依存先を指定する。

## 部品の版を確かめる

変更前と変更後の Git から、各部品に最も近い npm の `package-lock.json` または `npm-shrinkwrap.json`（v2・v3）を調べる。ワークスペース内の依存を優先し、親にまとめて導入されるものも解決する。ロックの本文は保存しない。プレビューの `versions` で使った版を、`--full` の `react` または検証記録の各版の `react` で根拠のロック、Git blob ID、参照する部品、要求版と実行版を確認できる。

- React と React DOM がともに 18.3.1 またはともに 18.2.0 なら、その組を自動で選び、ファイルと実行中の版を確認する。異なる版を代用しない。手元の環境が不足していれば[導入手順](setup.md)で準備し、同じ入力で再試行する。提出済みなら `pr-review probe ID 指摘ID --replay` を使う。
- 参照する部品が複数の React を使う、版が不明、未対応のロック形式などの場合は未確認。親の版で補わない。対象が混在していれば個別に動かせる範囲に分け、必要な相互作用まで確認できたかを記す。変更前だけ特定できない場合は「比較不可」とし、いつから起きたかを断言しない。
- 旧形式で版を記録していない場合は対象コミットをそろえて `start --new` で採り直す。元の判断や記録は編集しない。

## 最初に短い結果を確認する

`pr-review budget ID start` で計測を開始し、`pr-review ui-preview ID` に JSON を標準入力で渡す。ID とソースのパスを対象に合わせて置き換える。最終状態の要約を返す。途中の画面やログが必要な場合だけ同じ入力で `--full` を使う。プレビューでは指摘・判断は登録されない。

例ではボタンを押してデータを取得し、取得失敗を模擬する。通信は発生順に0から数え、対象番号を指定して応答させる。

```json
{
  "ui": {"entry":"src/card.tsx", "symbol":"Card"},
  "scenario": {
    "initial":{"url":"/items"},
    "props":{"silent":true},
    "steps":[{"op":"click","selector":"#load"},{"op":"reject","index":0}]
  }
}
```

- `entry` は対象版のルートからのパス。`symbol` の省略時は default export。相対参照と tsconfig の paths・baseUrl で必要なファイルを探す。`files` は同時に渡す補助ファイルの配列。上限は設定込みで64ファイル、512KiB。
- 1つの部品なら `props`、同時に同じ部品を複数表示するなら `instances` に最大8組の props を渡す。入力中の `{"$location":"pathname"}` は現在のパスで置き換える。search、href、hash も選べる。合成した値だけを使う。
- 履歴変更に応じてルーターが再描画する場合は `refresh:true` で操作後に再描画する。パス変更時に部品を作り直すなら `remountOnPath:true`。対象の実装に合わせて両方を明記し、モジュール単位での共有状態と部品の状態を分ける。
- `initial` には url、permission（prompt、granted、denied）、position（latitude と longitude の数値、失敗なら null、応答待ちなら "pending"）を指定できる。起点は https://example.invalid のみ。
- `hidden` に非表示となる要素のセレクターを指定できる。例は `[data-state="closed"]`。根拠となるスタイルや実装を確認する。標準で hidden 属性、display:none、visibility:hidden と script の中身を表示文字列から外す。
- 表示領域の変化が検証と無関係で、部品が `IntersectionObserver` の生成を必要とする場合のみ、`initial` に `"intersection":"idle"` を指定できる。通知は発生しない。表示領域の変化による処理の検証には使えない。

## 操作の一覧

初期描画と各操作の直後に1件ずつ状態を記録する。1台本は40操作まで。

| op | 指定する値 | 動作 |
|---|---|---|
| click | selector | 一意に見つかる要素を押す |
| input | selector、value（文字列） | テキストを入力する |
| files | selector、files（配列） | ファイル選択用の input に合成したファイル情報を渡し、change を発生させる |
| navigate | url、任意で replace | 同じサイトのパスに移動し、再描画する |
| back / forward | なし | 履歴を1つ動かす。popstate を発火する |
| resolve | index、value、任意で status | 通信を完了する。例は `{"op":"resolve","index":1,"value":{"title":"new"}}` |
| reject | index | 通信を失敗させる。成功後の HTTP エラーとは区別する |
| resolveMock | index、value | URL を使わない非同期模擬を成功させる |
| rejectMock | index、任意で value（エラー文） | 非同期模擬を失敗させる |
| tick | ms | 仮想時間を進める。Promise を挟むときは操作を分ける |
| position | value | 保留中の位置取得に応答する。失敗は null |
| render | 任意で props | 再描画する。単一部品なら props を置き換えられる |
| clearAlerts | なし | それまでの通知を消す |

セレクターは単純な ID、タグ、クラス、属性の指定を使う。履歴や通信の操作は存在しない対象を指定すると未確認になる。遅れて届く古い結果を調べるときは、同じ2件に対する応答の順序を変え、画面と中止状態を見比べる。

## 提出後の検証

`pr-review probe ID 指摘ID` に以下の形式で渡す。プレビューと同じ ui を使い、問題条件と対照は1条件だけを変える。例では「エラーが出るはずなのにボタンの文字しか残らない」を観測する。期待値の根拠を行で示し、提出した refs に部品のファイルを含める。

```json
{
  "ui":{"entry":"src/card.tsx","symbol":"Card"},
  "basis":"desc.md:1",
  "condition":"通信失敗を模擬。ボタンの文字と結果を観測。",
  "observe":"text",
  "problem":{
    "scenario":{"props":{"silent":true},"steps":[{"op":"click","selector":"#load"},{"op":"reject","index":0}]},
    "expected":"loaderror","failure":"load"
  },
  "control":{
    "scenario":{"props":{"silent":false},"steps":[{"op":"click","selector":"#load"},{"op":"reject","index":0}]},
    "expected":"loaderror"
  }
}
```

- observe は最終状態の text（表示文字列の連結）、visible（文字列配列）、url、alerts、requests、positions、permissions、timers、calls、readings、callbacks、deferred のいずれか。配列の `length` や `requests.0.status` も指定可能。途中の画面が重要ならその操作で台本を終える。
- 特定の模擬関数の呼び出し回数は `"observe":{"module":"transport","name":"load"}` で観測する。`ui.mocks` のモジュール指定子と export 名が両方一致する呼び出しを、初期描画から最後の操作まで数える。対象は `return`、`request`、`deferred`、`stringify`、`throw`、`factory`、`identity`、`prop`。入れ子の呼び出しは `useLabels.t` のようにドットで区切り、親とは分けて数える。例えば、再描画で取得が重複する場合は問題側を `"expected":1,"failure":2`、再描画しない対照を `"expected":1` とする。別の関数も含めた総数は `"observe":"calls.length"` で確認できる。
- 警告・エラーが想定される場合は problem / control ごとに `"logs":[{"level":"error","text":"…"}]` を指定。通信、位置取得、タイマー、非同期模擬が保留中の観測は、待機状態自体が検証対象のときに限り `"pending":"応答前の表示を調べる"` のように理由を示す。どちらかに当たって止まると、実際に出たログの level と text、待機中の通信の index と URL、タイマーが無くなるまでに進める時間が理由に出る。そのとおりに `logs` と操作を直す。`pending` を書いても、通信と位置取得がすべて応答済みでタイマーだけが残るときは、道具が時計を進めて観測を比べる。観測が変わる場合は、タイマーが動く前の画面で判定したことと進めた後の観測が、結果の理由に出る。
- 問題と対照を新しい環境で動かし、逆順でも再実行。変更前にも同じ台本を適用する。一致した場合でも「条件付き再現」が上限。対照の不成立、結果の揺れ、想定外の警告やエラー、実行環境の不足は未確認。許可された範囲で設定や入力を整えて再試行する。実機に依存する事項は明示する。

## 処理の完了を待つ間に入力が変わる場合

例は、ファイルを選び、処理が終わる前に項目名を編集して再描画し、完了時に部品が保存先へ渡す値を読む `ui-preview` の入力。保存の中身や判定対象の分岐は模擬側に書かない。

```json
{
  "ui": {
    "entry": "src/form.tsx",
    "mocks": {"jobs":{"useQueue":{"kind":"factory","members":{"prepare":{"kind":"deferred"}}}}}
  },
  "scenario": {
    "props": {"label":"old","actions":{"save":{"$callback":"saved"},"error":{"$callback":"failed"}}},
    "steps": [
      {"op":"files","selector":"input[type=file]","files":[{"name":"one.csv","type":"text/csv","size":4}]},
      {"op":"render","props":{"label":"new","actions":{"save":{"$callback":"saved"},"error":{"$callback":"failed"}}}},
      {"op":"resolveMock","index":0,"value":{"rows":2}}
    ]
  }
}
```

- **関数の props**　`{"$callback":"saved"}` を関数の代わりに置く。名前は英字で始まる英数字・ハイフン・下線の64文字以内。各画面で32種類まで。同名は同じ関数を再利用し、返り値はない。`render` で props を置き換える場合は関数も再指定する。
- **観測**　`callbacks.saved.length` は呼び出し回数、`callbacks.saved.0.0.label` は最初の呼び出しの第1引数の label。番号はどちらも0から始まる。引数は呼ばれた時点の JSON で記録する。1画面で計256回・合計32,768文字まで。関数や循環参照など記録できない値はエラー。通常表示では回数を、`--full` では各時点の引数を確認できる。実データや秘密の値を使わない。
- **合成ファイル**　パスを含まない name（128文字以内）と任意の type、size、lastModified を指定する。1操作1〜8件で、複数は multiple のときだけ。ファイルの中身や実ファイルは使用しない。OSのファイル選択画面やファイルの読み取り、送信の成功は確認できない。
- **非同期模擬**　`deferred` は呼ばれるたびに新しい Promise を返す。通信とは別に呼び出し順で0から採番し、1画面256件まで。ファイル情報などURL以外の入力を扱う関数に `request` を使うと、入力がアドレスとして解釈される。`deferred.0.status` は pending、resolved、rejected のいずれか。呼び出した順と異なる順で完了できる。失敗は `{"op":"rejectMock","index":0,"value":"cancelled"}` でエラーを返す。未発行・完了済みの番号は使えない。
- **対照**　この例で `probe` を行う場合、`observe` は `callbacks.saved.0.0.label`。対照は最初の label だけを new に替え、最後に渡す値が両方とも new になるか確認する。問題条件だけが old のままなら、古い値を渡す現象が確認できる。実際に保存されたことまでは示せない。模擬の前提と根拠を condition・mock_basis に記載する。

## 補助操作と模擬

- `ui.handlers` に `[{"file":"src/actions.ts","name":"choose","id":"action"}]` を渡すと、選択したエクスポートを呼ぶテスト用ボタンを追加する。任意の args は JSON 配列。これは画面にそのボタンが設置できることの証明には使えない。
- `ui.readers` には同じ形式の file、name、任意の args を指定する。各状態で呼ぶ副作用のない読み取り関数に限る。戻り値は readings に入る。navigate の reader 番号と field を指定すると、取得した文字列を url の末尾に加える。
- `ui.mocks` はモジュール指定子ごとの export 定義。例は `{"transport":{"load":{"kind":"request"}}}`。request は URL とオプションを受けて Promise を返し、resolve の value をそのまま返す。標準の fetch は Response を模擬する。通信先への実要求は行わない。
- 外部パッケージは読み込まない。対象とその依存が import する外部の指定子は、すべて模擬で定義する。指定子は import に書かれた文字列と同じにする。相対指定子も使え、同じ文字列の import すべてに効く。その模擬から import される名前は全部定義する。default import は `default` の名前で定義する。足りない指定子と名前は、止まった理由に一度に全部出る。読み方は[検証が止まったとき](verification.md#検証が止まったとき)。
- kind は value（指定した value）、return（value を返す関数。when で第1引数の一致条件、otherwise で不一致時の値）、request、deferred（応答を待つ関数）、stringify、children（子要素を通す）、error（例外クラス）、throw、search（検索パラメータを返す関数）、path（パスを返す関数）。検証対象そのものや問題の判定は模擬しない。模擬・補助関数のある台本には `mock_basis` で根拠行を示す。

### オブジェクトの中の関数を模擬する

フックの戻り値から関数を取り出す場合、`return.value` の中に関数は書けない。`factory` を使う。例は `const {t} = useLabels()` の `t("save")` に対してキーをそのまま返し、`<Picker.Root value={current} />` に渡された値を文字として観測するための `ui.mocks`。

```json
{
  "labels": {
    "useLabels": {"kind":"factory","members":{
      "t":{"kind":"identity"},
      "locale":{"kind":"value","value":"ja"}
    }}
  },
  "controls": {
    "default":{"kind":"object","members":{
      "Root":{"kind":"prop","key":"value"}
    }}
  }
}
```

- `object` はオブジェクトを直接提供する。`factory` は呼ぶたびに外側のオブジェクトを作って返す。中の関数と入れ子の値は同じ画面の中で共有する。
- `members` の各項目には他の模擬と同じ定義を使える。`identity` は第1引数、`prop` は第1引数の指定したプロパティを返す。`prop` で存在しないプロパティを読むと検証は停止する。
- ドットを含まない英数字・`_`・`$` の識別子を使う。先頭の数字、`constructor`、`prototype`、`__proto__` は不可。各階層64項目、深さ4、1モジュール合計256定義まで。通常の `value` 内はデータのまま扱う。
- `"observe":{"module":"labels","name":"useLabels.t"}` は内側の関数だけを数える。言語ごとの翻訳結果や実際の画面描画は別に確認する。判定したい状態を模擬側に書き込まず、対象の部品が決めた値を観測する。

### 模擬環境の範囲

React と React DOM の固定版を QuickJS 上で実行する。jsdom には限定した DOM 操作とデータだけを渡す。要素の `children` は直下の要素だけを DOM 順に返し、取得後の追加・削除も反映する。`firstElementChild`、`lastElementChild`、`childElementCount` もテキストノードを除く。要素の style は値の代入と setProperty・getPropertyValue・removeProperty を扱う。PR の設定やスクリプトはホストで起動しない。実ブラウザーのレイアウト、外部CSS、インラインスクリプト、フォーム送信、リンクの既定遷移、実機の権限画面、DB、実通信、未処理の Promise 拒否の検出は対象外。記録には生の応答や本文を入れ得るため、実データやトークンを入力しない。
