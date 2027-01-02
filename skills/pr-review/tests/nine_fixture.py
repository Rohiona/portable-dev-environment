"""Synthetic judgments for the two local fixtures that branch on row.kind."""


def views(*items, value="温度別の件数"):
    reasons = {
        "A": f"kind が空のときに期待する{value}が仕様にない。",
        "B": f"新しい kind を追加した場合の{value}を決めていない。",
        "C": f"外部入力の kind を{value}に反映する前の検証箇所を特定できない。",
        "D": f"一覧全件の{value}を求める呼び出し回数を計測していない。",
        "E": f"kind の追加時に{value}の決定箇所以外も変わるか追えていない。",
        "F": f"別の画面でも kind から{value}を求める処理があるか調べていない。",
        "G": f"{value}の選択と画面への表示をどこで分けるか設計が不明。",
        "H": f"呼び出し側が{value}の既定値をどう解釈するか不明。",
        "I": f"未知の kind で{value}を検証するテストがあるか確認できない。",
        "J": f"{value}の更新が読み上げでも伝わるかを確認できない。",
    }
    return {item: {axis: dict(result="未確認", note=reason, refs=[1])
                   for axis, reason in reasons.items()} for item in items}
