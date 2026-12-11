# 図の体裁

図とそれを載せる HTML の、形・色・大きさの決まり。値は実際に使っている DOT と CSS から写したもので、図を描くときはこの値をそのまま使う。

## Graphviz の共通の指定

すべての DOT の先頭に、この3行を置く。データの関係の図だけ `rankdir=LR` にする。

```dot
graph [bgcolor="transparent", rankdir=TB,
       nodesep=0.38, ranksep=0.52, pad=0.25, splines=polyline];
node  [fontname="Noto Sans CJK JP", fontsize=13,
       margin="0.18,0.14", style="rounded,filled",
       fontcolor="#19334D", penwidth=1.25];
edge  [fontname="Noto Sans CJK JP", fontsize=10,
       color="#647A8E", fontcolor="#4D6176", arrowsize=0.7];
```

- `bgcolor="transparent"`：HTML の背景の色をそのまま見せる。
- `splines=polyline`：線を折れ線にする。曲線より、どこからどこへ向かう線かを追いやすい。
- `style="rounded,filled"`：角を丸め、塗りを付ける。形ごとの色は各ノードで指定する。

## ノードの形と色

| 用途 | shape | 塗り（fillcolor） | 枠線（color） |
|---|---|---|---|
| 通常の処理・状態 | box | `#F3F7FB` | `#C8D6E3` |
| 条件の分岐 | diamond | `#FFF6DB` | `#D3B266` |
| データの置き場所 | cylinder | `#E8F1FC` | `#8DB4DA` |
| 一括保存・確定などの強調 | box | `#E0F2F0` | `#38998F` |
| 成功・完了 | box | `#E5F2E8` | `#83AA8B` |
| 保留・警告・要確認・失敗 | box | `#FFF1E7` | `#DBA275` |

文字の色は、ノードが `#19334D`、線のラベルが `#4D6176`。線は `#647A8E`。

色を増やしたくなったら、まず上の6種類のどれかに当てはまらないかを考える。どうしても足すときは、図の下に凡例を書く。

### 追加の指定

次の2つは、元になった図にはなかった指定。必要なときだけ使う。

- **領域の囲み**（自社と外部サービスの境目など）：
  ```dot
  subgraph cluster_external {
    label="外部サービス"; style="rounded,dashed"; color="#B9CCD9";
    fontname="Noto Sans CJK JP"; fontsize=11; fontcolor="#557086";
    ...
  }
  ```
- **補足・戻りの線**（再試行、非同期の通知など、主な流れではない線）：`style=dashed`。

## ラベル

- 改行は DOT のラベルの中に `\n` で書く。
- 1行目に日本語の説明、2行目に実装上の名前（関数名・状態の値・テーブル名）を書く。
- 1行は全角でおよそ16文字までにする。長いと、ノードが横に広がって図全体が小さくなる。

## HTML の見た目

`assets/diagram.css` に入っている値。本文の CSS はこのスキルの範囲外で、図のまわりだけをそろえる。

- 図の枠：`figure.diagram`。白の背景、枠線 `#cddce6`、角の丸み 5px。
- 題名：`figcaption`。14px の太字、背景 `#f4f8fb`。前に「図1」などの番号を `<span>` で置く。番号の色はアクセントの `#117d77`。
- 図の本体：`.svg-wrap`。横にはみ出す図はスクロールさせる。幅の最小は 650px。
- 操作の欄：`.figure-tools`。「拡大」ボタンと、一言の説明（`<small>`）を置く。
- 拡大：`<dialog id="zoom">`。画面の 94% の幅で表示し、背景を暗くする。dialog の外側を押すと閉じる。
- 印刷：ボタンと dialog を隠し、図の途中で改ページしない（`break-inside: avoid`）。図の高さは 230mm まで。
- 狭い画面（760px 以下）：図を縮めすぎず、最小 580px の幅で横にスクロールさせる。
