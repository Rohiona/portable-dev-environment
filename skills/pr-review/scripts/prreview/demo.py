"""Self-contained demonstration of answering one finding at a time."""

import json
import uuid

from .core import RUNS, atomic, digest, json_text, stamp


def create():
    dest = RUNS / ("demo-" + uuid.uuid4().hex[:10])
    dest.mkdir(mode=0o700, parents=True)
    source = dest / "input"
    title = "画面と印刷で一覧の件数を表示する"
    current = "export function count(items: string[]) {\n  return items.length + 1\n}\n"
    atomic(source / "repo/items.ts", current)
    atomic(source / "before/items.ts", current.replace(" + 1", ""))
    atomic(source / "desc.md", title + "\n")
    for mode in ("repo", "before"):
        atomic(source / mode / "display.ts", 'import { count } from "./items"\n'
               'export const onScreen = count([])\nexport const printed = count([])\n')
    atomic(source / "plan.json", dict(packets=[], questions=[], units=[], claims=[], notes=[], files=[]))
    events = [dict(t="about", change=title + "練習です。", know=["一覧が空なら0件です。"])]
    for n, place in enumerate(("画面の一覧", "印刷用の一覧"), 1):
        body = dict(
            kind="指摘",
            title=f"{place}に実際より1件多く表示される",
            when=f"空の一覧を表示するとき（{place}）",
            premise="画面と印刷で同じ件数の計算を使います。",
            happens="一覧を開く → 表示対象が0件になる → 空の一覧に「1件」と出る",
            trouble="空の一覧にも1件あるように見えます。",
            brief="空の一覧にも1件あるように見えます。",
            recover="表示上の誤りです。保存データは変わりません。",
            before_answer="いいえ", before_why="以前は項目数をそのまま返していました。",
            scope="含まれる", purpose="正しい件数を表示します。",
            harm="表示・URL がおかしい", weight="中", place="items.ts",
            fix="件数に1を加える処理を外す。", size="数行", tests="数行",
            touch=["repo/items.ts:2"], decide="なし", risk="両方の表示が変わります。",
            refs=["repo/items.ts:2", f"repo/display.ts:{n + 1}"],
            before_refs=["before/items.ts:2"], unsure="なし",
        )
        events.append(dict(t="finding", id=f"explain-{n}", key=f"demo-{n}",
                           body=body, sha=digest(json_text(body).encode())[:24], time=stamp()))
    atomic(dest / "review/explain/out.jsonl", "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
    atomic(dest / "done.json", {"time": stamp(), "demo": True})
    atomic(dest / "source.json", dict(created=stamp(), title=title, project="練習用",
           demo=True, number=None, nfiles=1, npackets=0, nchecks=0,
           excluded=0, warnings=[], changed=["items.ts"]))
    return dest
