"""Compact evidence for the question; the full slice remains local and paged."""

from .core import Problem


def overview(plan, name):
    rows = plan["slices"]
    unresolved = sum(bool(x["gaps"] or any(r["gaps"] for r in x["routes"])) for x in rows)
    return (f"値の追跡　利用先 {len(rows)}か所、入力・出力に未解決あり {unresolved}か所。"
            f"context {name} slices で一覧、S番号で詳細。")


def endpoint(row, item):
    file, number = item["ref"].rsplit(":", 1)
    ref = number if file == row["ref"].rsplit(":", 1)[0] else item["ref"]
    return f"{ref}行 {item['kind']} {item['label']}" + ("（条件付き）" if item["conditional"] else "")


def routes(row, *, short=False):
    groups = {}
    for route in row["routes"]:
        items = [endpoint(row, item) for item in route["ends"]]
        if short and len(items) > 4:
            items = items[:4] + ["ほか"]
        outcome = "、".join(items) or "結果不明"
        if route["gaps"]:
            outcome += "［未解決あり］" if short else "［未解決　" + "、".join(route["gaps"]) + "］"
        if not short and route["via"]:
            outcome += "　経由 " + "、".join(route["via"])
        groups.setdefault(outcome, []).append(route["value"])
    return ["・".join(values) + " → " + body for body, values in groups.items()]


def attach(result):
    index = {row["id"]: row for row in result.get("slices", [])}
    for q in result.get("questions", []):
        for t in q.get("trace", []):
            row = index.get(t.get("sliceId"))
            if not row:
                continue
            parts = routes(row, short=True)
            label = "、入力元に未解決あり" if row["gaps"] else ""
            text = " ／ ".join(parts) or "未解決"
            if len(text) > 480:
                text = text[:460] + "…（詳細参照）"
            previous = (row.get("before") or {}).get("scope", "対応不明")
            q["trail"].append(f"静的候補 {row['id']}（{row['ref']}{label}）　{text}　変更前 {previous}")


def report(plan, topic):
    rows = plan.get("slices", [])
    if topic == "slices":
        return [f"{r['id']}　{r['name']}　{r['ref']}　" +
                ("変更あり" if r["changed"] else "比較先") for r in rows]
    row = next((r for r in rows if r["id"] == topic), None)
    if not row:
        raise Problem("この回に指定の値の追跡記録はありません。")
    out = [f"{topic}　{row['name']}　宣言 {row['declaration']}　利用先 {row['ref']}",
           "静的な経路候補。入力の実在や実行結果は別に確認してください。"]
    out.extend(f"入力　{x['kind']}　{x['ref']}" for x in row["inputs"])
    out.extend("未解決　" + x for x in row["gaps"])
    out.extend(routes(row))
    old = row.get("before")
    if old:
        if old.get("scope"):
            out.append("変更前の同名処理　" + old["scope"] + "（同じ動作かは未確認）")
            out.append("判定の行　" + "、".join(map(str, old["checks"])))
            out.append("呼び出し　" + "、".join(f"{c['line']}行 {c['name']}" for c in old["calls"]))
            out.append("終了の行　" + "、".join(map(str, old["exits"])))
        out.extend("変更前の未解決　" + x for x in old.get("gaps", []))
    return out
