# Repository と DB 接続の検査

## 有効になる条件

`--status --json` で `database` と各規則の `severity`、`scope` を確認する。対象の層は設定の `layers` に宣言する。次は役割を明示する例。

```json
{
  "source": "src",
  "layers": {
    "view": ["view", "store"],
    "store": ["store", "adapter"],
    "adapter": ["adapter"]
  },
  "database": {
    "repositories": ["store"],
    "infrastructure": ["adapter"]
  }
}
```

- `database` を明示する場合は両方に少なくとも一つの別々の層を指定する。通常の `layers` の依存制約も並行して働く。最も長く一致した層で判定する。
- `database` が未指定の場合、同一の親に `repository`、`kysely`、`drizzle` の三層が宣言され、Repository から両基盤を参照でき、ほかの層から両基盤への参照をいずれも禁止している構成に限り有効になる。基盤同士の参照はこの判断に影響しない。ディレクトリを作っただけでは有効にならない。層の許可表を変える際は検査の有効範囲も確認する。
- `"database": false` は DB 固有の規則を無効化する。通常の依存検査は残る。設定の変更は利用者の判断に従う。

## 何が止まるか

| 規則 | 対象 | 例 |
|---|---|---|
| `db-operation` | Repository の外の読み書き、結合、トランザクション、接続の引き渡し | `session.selectFrom("stars")`、`tx.insert(tables.stars)` |
| `db-package` | DB パッケージへの直接の依存 | 型、サブパス、再エクスポート、文字列の動的 import、require |
| `db-export` | 接続基盤の外に設けた DB 操作用の窓口 | 接続の公開、任意のコールバックの転送、未実行の Kysely クエリの返却 |

既定はすべて `error`。未分類のファイルでも接続基盤への依存と DB 操作を数える。接続基盤の中にある問い合わせやトランザクションの開始も `db-operation` の対象。基盤への import とそこで得た接続による操作は別々に判定する。

### パッケージの扱い

- 接続基盤だけで許可するドライバーは `mysql2`、`mysql`、`pg`、`postgres`、`sqlite3`、`better-sqlite3`、`mariadb`、`mssql`、`oracledb`、`@libsql/client`、`@neondatabase/serverless`、`@planetscale/database`、`node:sqlite`。
- Repository と接続基盤で許可するものは `kysely`、`drizzle-orm`、`@prisma/client`、`typeorm`、`knex`、`sequelize`、`@mikro-orm/core`、`mongodb`、`mongoose`。
- 外部の指定子がパッケージ名と一致するか、そのサブパスかを調べる。たとえば `@prisma/client/runtime` は対象で、`@prisma/client-tools` は対象外。個々の操作の解析は Kysely と Drizzle の主な API と一部の直接実行が中心。パッケージを認識しても、その全メソッドを追えるわけではない。

## 差分の単位

`db-operation` は **ファイル、操作、テーブル** の組み合わせで件数を比べる。例は `["db-operation", "src/view/route.ts", "SELECT", "stars"]`。関数名や HTTP メソッドは `owner` とメッセージで確認できる。比較には使わない。

- 同じファイルで GET の検索を POST に移すと件数は変わらない。GET を残して POST に増やすと1件を報告する。テーブルや操作を変えると別のキーになる。
- クエリビルダーの JOIN は結合先ごとに `JOIN`、式ビルダー内の `selectFrom` は `SELECT` で数える。別名は取り除く。同じ表への JOIN の種類や ON 条件だけを変えても件数は変わらない。
- 同一ファイル内で接続が手渡される場合は、引数が `any` でも呼び先を構文から特定できれば、その中の操作を調べる。他のファイルに接続を渡す場合など、受け手を直接追えない場合は呼び出し側に `PASS` を記録する。トランザクションの開始は `TRANSACTION` で数える。どちらもテーブル欄は `<connection>`。
- `db-package` は指定子、`db-export` は公開名で区別する。基盤の公開関数やその再公開の定義をたどり、接続を返さない整形関数などの誤検知を減らす。

### SQL を渡す関数と接続の受け渡し

- Repository が呼び出し元の SQL を `db.execute(text)`、`db.execute(sql.raw(text))`、`sql.raw(text).execute(db)` で実行する関数を公開すると `db-export` になる。引数を `({text}) => …` と分割して受け取る場合や、呼び出し元のクエリ部品を `part.execute(db)` で実行する場合も同じ。
- SQL テンプレート内でも、``sql`SELECT * FROM stars WHERE ${sql.raw(text)}`.execute(db)`` は呼び出し元が条件式を書けるため対象になる。``sql`SELECT * FROM stars WHERE name = ${text}`.execute(db)`` のように検索値だけをバインドする場合は対象外。絞り込み条件を受け取る関数、トランザクションを省略できる引数、他の Repository にトランザクションを引き継ぐ処理も対象外。
- 同一ファイルの関数に `{db, cache}` を渡すと、接続の入った項目だけを追う。引数の分割代入、関数内での `const {db: session} = ctx`、コンストラクタで `this.db = connection` と代入してメソッド内で `const {db} = this` と取り出す場合にも対応する。`cache` が `Map` なら `cache.delete(key)` は DB 操作に数えない。
- 別ファイルの関数やクラスに接続を含むオブジェクトを渡すと、呼び出し側で `PASS` を数える。接続プールを既知のドライバーの方言クラスに渡す初期設定は除く。

### 接続基盤の値を名前付きで再公開する場合

公開名にかかわらず、接続基盤での宣言を調べる。次の値は Repository で名前付きで再公開しても `db-export` にならない。

- 文字列・数値・真偽値・`null` の定数と、これらだけで構成した `const` 配列やオブジェクト。`{x: [-1, 1]} as const` のような負数を含む入れ子に対応する。空のオブジェクト、変数参照、スプレッド、計算されたキー、メソッドを含む宣言は対象外。
- メンバーの値がリテラル（`Down = -1` などの負数を含む）または自動採番の `enum` と `const enum`。同名の名前空間などと宣言を統合したものは除く。
- 同じファイル内で組み込みの `Error` まで継承をたどれ、途中の親クラスを含めて接続を公開していないクラス。

## 限界

- 件数は構文上の操作数。繰り返しの実行回数や実行時の SQL は確認しない。同じキーの削除と追加は相殺される。行番号は表示用で、同じキーが何度も現れると既存の行が表示されることがある。
- SQL 文字列は簡単な先頭の形を扱う。文字列内の複雑な JOIN やサブクエリは対象外。識別できない操作や対象には `SQL`、`<dynamic>` などを使う。
- `let d; d = ctx.db` や `let db; ({db} = ctx)` のように、変数を宣言した後で接続を代入する場合は追跡しない。その変数を使った DB 操作を見落とすことがある。
- オブジェクトを経由する複雑な引き渡し、別ファイルに隠れた処理、独自の接続ラッパーや動的なメソッド名は追跡しきれない。推定できない基盤の公開物には誤検知もありうる。実例を追加し、`--full --json` と差分で確認する。
- 旧版の関数名を含む例外は、新しいキーと一致しない。固定ベースライン方式でも検査の識別値が変わる。既存の基準や例外を AI が変更しない。
