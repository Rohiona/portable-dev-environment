# 担当が渡した指摘（<回>/<担当>/out.jsonl）を問いに整理し、本人の答えを残す（LLM なし）。元の指摘は書き換えない。問いは保存せず、毎回同じ手順で作り直す
# 見せるたびに番号（V1、V2…）を付け、題を見せた指摘を <回>/shown.jsonl に残す。答えが付くのは、答えた表示に題が出ていた指摘だけ。前に別の表示で見せたもの、後から増えたもの、中身の変わったものには付けない
# 答え（<回>/decisions.jsonl）は書き足すだけ。1回の回答は1行（A1、A2…）。変更と取り消しは、問いか指摘ごとに書き足す
import statistics, fcntl

if not __debug__:
    raise RuntimeError("判断の検査に必要なため、最適化を切って起動してください")
import sys, json, re, os, glob, hashlib, collections, math, datetime

H = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, H + "/../group")
from group import words, sims, point, cluster, Ref, LINE, title
from ask import news, field

NEAR = 0.18
W = {"大": 0, "中": 1, "小": 2}
ACT = ["直してほしい", "作者に聞く", "Tips", "出さない", "保留"]
TOP = 3
NA = "分からない"
h12 = lambda s: hashlib.sha1(s.encode()).hexdigest()[:12]
LAB = [
    ("brief", "実害"),
    ("when", "発生条件"),
    ("rel", "今回の変更との関係"),
    ("fix", "修正案の候補"),
    ("costs", "修正の手間"),
    ("premise", "前提"),
    ("happens", "起きること"),
    ("undecided", "決まっていないこと"),
    ("now", "今の動き"),
    ("trouble", "困ること"),
    ("recover", "戻し方"),
    ("before", "変更前にも起きたか"),
    ("purpose", "変更の目的との関係"),
    ("refs", "根拠"),
    ("unsure", "確かめられなかったこと"),
]


def rel_(b):
    y = b.get("before_answer")
    return (
        "今回の変更で起きるようになった"
        if y == "いいえ"
        else ("動きは" if b.get("kind") == "抜け" else "")
        + {
            "含まれる": "前からあり、今回の目的に含まれる",
            "含まれない": "前からあり、今回の目的とは別",
        }.get(b.get("scope"), "前からあり、今回の目的に含まれるかは分からない")
        if y == "はい"
        else "前からあったかは分からない"
    )


def jl(p):
    """Return usable records and a count of incomplete/corrupt lines."""
    out = []
    bad = 0
    if os.path.isfile(p):
        with open(p, "rb") as stream:
            for line in stream:
                if line.strip():
                    try:
                        value = json.loads(line)
                        if not isinstance(value, dict):
                            raise ValueError("expected record")
                        out.append(value)
                    except (UnicodeError, ValueError):
                        bad += 1
    return out, bad


def md(b):  # 項目に分かれた指摘を、比べる・見せるための文章にする
    if b.get("raw"):
        return b["raw"]
    v = {
        **b,
        "rel": rel_(b) if b.get("brief") else "",
        "costs": f"{b['size']}。変える所：{'、'.join(b.get('touch') or []) or 'なし'}。テスト：{b.get('tests') or NA}。先に決めること：{b.get('decide') or 'なし'}。一緒に確かめること：{b.get('risk') or NA}"
        if b.get("size")
        else "",
        "before": (b.get("before_answer") or NA)
        + "。"
        + (b.get("before_why") or "")
        + (
            "（" + "、".join(f"`{r.strip('`')}`" for r in b["before_refs"]) + "）"
            if b.get("before_refs")
            else ""
        ),
        "refs": "、".join(f"`{r.strip('`')}`" for r in b.get("refs") or []),
    }
    return (
        f"### {b.get('kind') or '指摘'}：{b.get('title', '')}\n"
        + (f"重さ：{b['weight']}\n" if b.get("weight") else "")
        + "\n".join(f"- {n}：{v[k]}" for k, n in LAB if v.get(k))
        + ("\n- そのほか：" + json.dumps(b["extra"], ensure_ascii=False) if b.get("extra") else "")
    )


def load(run):  # 返り値：（問いにするもの, 出さないもの, 切れた行の数）
    X = []
    off = []
    torn = 0
    for d in sorted(glob.glob(run + "/*/")):
        w = os.path.basename(d[:-1])
        E, bad = jl(d + "out.jsonl")
        torn += bad
        F = {}
        K = collections.defaultdict(list)
        R = {}
        C = {}
        pending = set()
        for e in E:
            if e["t"] == "finding":
                F[e["id"]] = e
                e["id"] in K[e["key"]] or K[e["key"]].append(e["id"])
                pending.discard(e["key"])
            elif e["t"] == "alias" and e["id"] in F:
                K[e["key"]].append(e["id"])
                pending.discard(e["key"])
            elif e["t"] == "rejected":
                R[e["key"]] = e
                pending.add(e["key"])
            elif e["t"] == "check":
                C[e["id"]] = e
            elif e["t"] == "check-rejected":
                C.setdefault(e["id"], {**e, "result": "不備"})
        for i, e in F.items():
            X.append(
                {
                    "id": i,
                    "kind": e["body"].get("kind") or "指摘",
                    "body": e["body"],
                    "text": md(e["body"]),
                    "sha": e["sha"],
                    "flaws": e.get("flaws"),
                }
            )
        for (
            k,
            e,
        ) in (
            R.items()
        ):  # 突き返したまま、書き直されなかったもの。書き直しと題がまるで違えば、別の話として残す
            t = set(words(e["body"].get("title", "")))
            new = [set(words(md(F[i]["body"]))) for i in K.get(k, []) if F[i]["time"] >= e["time"]]
            # A strict correction can be an alias of an older finding. The
            # ordering of submissions for this key decides whether it was fixed.
            corrected = k not in pending if e.get("strict") else any(
                len(t & n) >= 0.5 * len(t) for n in new
            )
            if corrected:
                off.append(
                    {"id": f"{w}-書き直し前-{k}", "kind": "書き直し前", "text": md(e["body"])}
                )
                continue
            x = md(e["body"])
            X.append(
                {
                    "id": f"{w}-途中{k}",
                    "kind": e["body"].get("kind")
                    if e["body"].get("kind") in ("指摘", "抜け")
                    else "指摘",
                    "body": e["body"],
                    "text": x,
                    "sha": h12(x),
                    "flaws": e["why"],
                }
            )
        D = {}  # 疑いの文。look に渡した計画から読む
        for p in sorted(glob.glob(d + "plan-[1-9]*.md")):
            for m in re.finditer(
                r"(?ms)^#+\s*疑い\s*([A-Z]?)\s*(\d+)[^\S\n]*[：:.．]?[^\S\n]*(.*?)(?=^#|\Z)",
                open(p).read(),
            ):
                D[(m[1] or w) + m[2]] = m[3].strip()
        for i in list(D) + [c for c in C if c not in D]:
            c = C.get(i)
            s = D.get(i, "")
            r = c["result"] if c else "未処理"
            n = (c or {}).get("note", "")
            if (
                r in ("反例あり", "未確認")
                and any(k in K or k in R for k in c["findings"])
                or r == "反例なし"
                and not c.get("flaws")
            ):
                off.append({"id": w + ":" + i, "kind": r, "text": f"{i}：{r}。{n}"})
                continue
            x = f"- {i}：{r}。{n}" + (f"\n疑い：{s}" if s else "")
            X.append(
                {
                    "id": w + ":" + i,
                    "kind": r if r in ("未確認", "未処理") else "未確認",
                    "body": {},
                    "text": x,
                    "sha": h12(x),
                    "flaws": None,
                }
            )
        wanted = []
        if os.path.exists(d + "want.json"):
            with open(d + "want.json", encoding="utf-8") as f:
                wanted = json.load(f)
        for i in wanted:  # 機械からの問いのうち、答えの無いもの
            if i not in C:
                X.append(
                    {
                        "id": w + ":" + i,
                        "kind": "未処理",
                        "body": {},
                        "text": f"- {i}：未処理。担当が答えていない",
                        "sha": h12(i),
                        "flaws": None,
                    }
                )
    assert len({x["id"] for x in X}) == len(X), "番号が重なっている"
    return X, off, torn


gk = (
    lambda x: (x["body"].get("place"), x["body"].get("harm"))
    if x["body"].get("place") not in (None, "", NA) and x["body"].get("harm") not in (None, "", NA)
    else None
)  # 話題。どちらかでも「分からない」なら、話題なしとする（分からないもの同士を、同じ話題にしない）
ba = (
    lambda x: x["body"].get("before_answer")
    if x["body"].get("before_answer") in ("はい", "いいえ")
    else (
        m[1]
        if (m := re.match(r"「?(はい|いいえ)", field(x["text"], "変更前にも起きたか") or ""))
        else None
    )
)


def board(run, repo):
    X, off, torn = load(run)
    by = {x["id"]: x for x in X}
    V, _ = jl(run + "/decisions.jsonl")
    done = {}
    cut = set()
    for n_, v in enumerate((v for v in V if v["t"] == "decision"), 1):
        v.setdefault("a", f"A{n_}")
    for v in V:
        if v["t"] == "void":
            done = {
                i: p
                for i, p in done.items()
                if not (i in v["ids"] if "ids" in v else p[0]["q"] == v["q"])
            }
        elif v["t"] == "split":
            cut |= {tuple(sorted((a, b))) for a in v["ids"] for b in v["rest"]}
        else:
            for s in v["shown"]:
                done[s["id"]] = ({**v, "q": s.get("q") or v["q"]}, s["sha"])
    live = {i: v for i, (v, s) in done.items() if i in by and by[i]["sha"] == s}
    changed = [i for i, (v, s) in done.items() if i in by and by[i]["sha"] != s]
    T = [x["text"] for x in X]
    n = len(X)
    ref = Ref(repo)
    s = sims(T, ref)
    z = {(j, i): point(*s(i, j)) for i in range(n) for j in range(i)}
    pt = lambda a, b: 1 if a == b else z[min(a, b), max(a, b)]

    def apart(
        a, b
    ):  # 近くても1問にしないもの：指摘と抜け、変更前の答えが違うもの、本人が分けたもの
        x, y = X[a], X[b]
        return (
            x["kind"] != y["kind"]
            or {ba(x), ba(y)} == {"はい", "いいえ"}
            or tuple(sorted((x["id"], y["id"]))) in cut
        )

    main = [i for i in range(n) if X[i]["kind"] in ("指摘", "抜け") and X[i]["id"] not in live]
    g = (
        [
            [main[i] for i in x]
            for x in cluster([T[i] for i in main], ref, lambda a, b: apart(main[a], main[b]))[0]
        ]
        if main
        else []
    )
    g += [[i] for i in range(n) if X[i]["kind"] not in ("指摘", "抜け") and X[i]["id"] not in live]
    A = collections.defaultdict(list)
    [
        A[live[X[i]["id"]]["a"], live[X[i]["id"]]["q"]].append(i)
        for i in range(n)
        if X[i]["id"] in live
    ]
    ans = list(A.values())
    df = collections.Counter(w for t in T for w in set(words(t)))
    idf = lambda w: math.log(1 + n / df[w])
    hv = lambda i: W.get(
        X[i]["body"].get("weight") or ((m := re.search(r"重さ\W{0,4}(大|中|小)", T[i])) and m[1]), 3
    )

    def q(x):
        r = min(x, key=lambda i: (hv(i), -sum(pt(i, j) for j in x)))
        nw = sorted((y for i in x if i != r for y in news(T[r], T[i], idf)), reverse=True)
        S = []
        for _, y in nw:
            if all(len(set(words(y)) & set(words(p))) < 0.5 * len(set(words(y))) for p in S):
                S.append(y)
        b = X[r]["body"]
        t = b.get("title") or title(T[r])
        return {
            "q": "Q" + h12("".join(sorted(X[i]["id"] + X[i]["sha"] for i in x)))[:6],
            "題": t,
            "種類": X[r]["kind"],
            "重さ": b.get("weight") or None,
            "話題": gk(X[r]),
            "代表": X[r]["id"],
            "指摘": [
                {
                    "id": X[i]["id"],
                    "sha": X[i]["sha"],
                    "題": X[i]["body"].get("title") or title(T[i]),
                    "実害": X[i]["body"].get("brief"),
                    "案": X[i]["body"].get("fix"),
                    "body": X[i]["body"],
                }
                for i in x
            ],
            "文": T[r],
            "中身": b,
            "全文": [(X[i]["id"], T[i]) for i in x if i != r],
            "repo": repo,
            "ほかにだけあること": S[:3],
            "不備": X[r]["flaws"],
            "聞き直す理由": "前に答えた後で、中身が変わった"
            if any(X[i]["id"] in changed for i in x)
            else None,
            "_m": x,
            "_w": min(hv(i) for i in x),
        }

    O = [q(x) for x in g]
    N = []
    like = []
    for a in O:  # 答え済みの問いと同じ話に見えるもの：答えは写さず、1つずつ聞き直しもせず、まとめて見せる。指摘と抜けの違いは、ここでは問わない
        near = [
            (sum(pt(i, j) for i in a["_m"] for j in b) / len(a["_m"]) / len(b), b)
            for b in ans
            if a["種類"] in ("指摘", "抜け")
            and not any(
                {ba(X[i]), ba(X[j])} == {"はい", "いいえ"}
                or tuple(sorted((X[i]["id"], X[j]["id"]))) in cut
                for i in a["_m"]
                for j in b
            )
        ]
        m = max(near, key=lambda p: p[0], default=(0, None))
        if m[0] >= LINE and not a["聞き直す理由"]:
            a["似た答え"] = live[X[m[1][0]]["id"]]["q"]
            like.append(a)
        else:
            N.append(a)
    K = {"指摘": 0, "抜け": 1, "未確認": 2, "未処理": 3}
    N.sort(key=lambda q: (K[q["種類"]], q["_w"], -len(q["_m"]), q["代表"]))
    hi = lambda a, b: max(pt(i, j) for i in a["_m"] for j in b["_m"])
    rel = lambda a, b: bool(a["話題"]) and a["話題"] == b["話題"] or hi(a, b) >= NEAR
    o = []
    left = N[:]
    while left:  # 同じ話題（groupBy）か、言葉の近いものを、隣に並べる
        a = left.pop(0)
        o.append(a)
        k = [p for p in left if rel(a, p)]
        for p in k:
            left.remove(p)
            o.append(p)
    for i, a in enumerate(o, 1):
        a["番号"] = i
    for a in o:
        a["同じ話かも"] = [
            p["番号"]
            for p in o
            if p is not a and {p["種類"], a["種類"]} == {"指摘", "抜け"} and hi(a, p) >= LINE
        ]  # 指摘と抜けは別の問いのままにするが、同じ話に見えることは伝える
    for a in o:
        a["関係"] = [b["番号"] for b in o if b is not a and rel(a, b)]
    assert sorted([i for a in o + like for i in a["_m"]] + [i for x in ans for i in x]) == list(
        range(n)
    ), "数が合わない"  # 1件も消えず、2か所にも入らない
    ab = [
        e
        for p in sorted(glob.glob(run + "/*/out.jsonl"))
        for e in jl(p)[0]
        if e["t"] in ("about", "about-rejected")
    ]
    ab = [e for e in ab if e["t"] == "about"] or ab
    verified = {
        i: shown["verification"]
        for i, event in live.items()
        for shown in event["shown"]
        if shown["id"] == i and "verification" in shown
    }
    return {
        "verified": verified,
        "cut": cut,
        "open": o,
        "like": like,
        "about": ab[-1] if ab else None,
        "answered": [
            {
                **{k: live[X[x[0]]["id"]][k] for k in ("a", "q", "action", "words")},
                "指摘": [X[i]["id"] for i in x],
            }
            for x in ans
        ],
        "stop": [
            (os.path.basename(os.path.dirname(p)), x)
            for p in sorted(glob.glob(run + "/*/status.json"))
            for x in json.load(open(p))
        ],
        "off": off,
        "torn": torn,
        "X": by,
        "n": n,
    }


def log(p, e):
    cut = False
    if os.path.exists(p) and os.path.getsize(p):
        with open(p, "rb") as stream:
            stream.seek(-1, os.SEEK_END)
            cut = stream.read(1) != b"\n"
    with open(p, "a") as f:
        f.write(
            ("\n" if cut else "")
            + json.dumps({**e, "time": datetime.datetime.now().isoformat()}, ensure_ascii=False)
            + "\n"
        )
        f.flush()
        os.fsync(f.fileno())


def put(run, e):
    log(run + "/decisions.jsonl", e)


def views(run):
    rows, _ = jl(run + "/shown.jsonl")
    out = {}
    for e in rows:
        if not e.get("v"):
            continue
        if e["v"] in out:
            raise ValueError("同じ表示番号が複数あります。回答を記録しません")
        out[e["v"]] = e
    return out


def find(
    B, q, run=None
):  # 問いの番号か、表示の番号で探す。表示は、その代表の指摘が今入っている問い
    c = [a for a in B["open"] + B["like"] if a["q"] == q] or (
        [
            a
            for a in B["open"] + B["like"]
            if any(
                x["id"] == (views(run).get(q) or {"ids": [{"id": None}]})["ids"][0]["id"]
                for x in a["指摘"]
            )
        ]
        if run
        else []
    )
    assert c, f"{q} はもう無い（答え済みか、中身が変わった）。list で今の問いを見る"
    return c[0]


def vis(a, full=False):
    return sorted(a["指摘"], key=lambda x: x["id"] != a["代表"])[
        : None if full else TOP + 1
    ]  # その表示で見せる指摘。代表が先頭。答えの対象も、画面の文も、ここから作る


def note_view(run, a, full=False, mode=None, text=None, number=None, verification=None):
    v = number or next_view(run)
    event = {
        "v": v,
        "q": a["q"],
        "mode": mode or ("detail" if full else "brief"),
        "full": bool(full and mode != "list"),
        "ids": [{"id": x["id"], "sha": x["sha"]} for x in vis(a, full)],
    }
    if text is not None:
        event["text"] = text
    if verification is not None:
        event["verification"] = verification
    log(run + "/shown.jsonl", event)
    return v


def next_view(run):
    return "V" + str(1 + max((int(v[1:]) for v in views(run)), default=0))


def answer(run, repo, vs, action, says, note=None, only=None):
    """Accept exactly the visible subset. Reject the entire operation on a stale ID."""
    assert action in ACT, f"答えは {ACT} のどれか"
    assert says.strip(), "本人の言葉が無い"
    b = board(run, repo)
    history = views(run)
    vs = list(dict.fromkeys(vs.split(",")))
    now = {x["id"]: (x["sha"], a["q"]) for a in b["open"] + b["like"] for x in a["指摘"]}
    sh = {}
    for v in vs:
        assert v in history, f"表示 {v} は無い。next か more で見せてから答えを書く"
        keys = {x["id"] for x in history[v]["ids"]}
        assert not any(set(p) <= keys for p in b["cut"]), (
            f"表示 {v} は、分ける前のもの。分けた後の問いを見せ直す"
        )
        for x in history[v]["ids"]:
            i = x["id"]
            if only is not None and i not in only:
                continue
            assert now.get(i, ("",))[0] == x["sha"], (
                f"表示 {v} の {i} は、もう答え済みか、中身が変わった。見せ直す"
            )
            sh[i] = {**x, "q": now[i][1], "v": sorted({*sh.get(i, {}).get("v", []), v})}
            if "verification" in history[v]:
                sh[i]["verification"] = history[v]["verification"]
    assert sh and (only is None or set(sh) == set(only)), "その指摘はこの表示に含まれていません"
    save(run, action, says, list(sh.values()), views=vs, **({"note": note} if note else {}))


def save(run, action, says, sh, **k):
    n = sum(v["t"] == "decision" for v in jl(run + "/decisions.jsonl")[0]) + 1
    put(
        run,
        {
            "t": "decision",
            "a": f"A{n}",
            "action": action,
            "words": says,
            **k,
            "q": sh[0]["q"],
            "shown": sh,
        },
    )


def held(B, t):
    r = [(i, a["q"]) for a in B["answered"] for i in a["指摘"] if t in (a["q"], i)]
    assert r, f"{t} への答えが無い"
    return r


def change(
    run, repo, t, action, says
):  # 答えを変える。問い1つか、指摘1件だけ。まとめて答えたほかの問いは、そのまま
    assert action in ACT, f"答えは {ACT} のどれか"
    assert says.strip(), "本人の言葉が無い"
    B = board(run, repo)
    save(
        run,
        action,
        says,
        [
            {"id": i, "sha": B["X"][i]["sha"], "q": q,
             **({"verification": B["verified"][i]} if i in B["verified"] else {})}
            for i, q in held(B, t)
        ],
        change=t,
    )


def void(run, repo, t, why):
    put(run, {"t": "void", "ids": [i for i, _ in held(board(run, repo), t)], "why": why})


MARK = ["調べた", "訂正した", "修正案で変わった"]


def mark(run, v, what, note):
    assert v in views(run) and what in MARK, f"{MARK} のどれか"
    log(run + "/marks.jsonl", {"v": v, "what": what, "note": note})


def stats(run):
    """Interaction time includes idle time. Never infer edits to a human's choice."""
    w = views(run)
    events, bad = jl(run + "/decisions.jsonl")
    marks, mbad = jl(run + "/marks.jsonl")
    by_item = {}
    for v in w.values():
        for ref in v["ids"]:
            by_item.setdefault((ref["id"], ref["sha"]), []).append(v)
    counts = collections.Counter()
    times = []
    ts = datetime.datetime.fromisoformat
    previous = {}
    for d in events:
        if d["t"] == "decision" and d.get("direct"):
            counts["答え"] += 1
            counts["個別IDで指定"] += 1
            counts["保留の回答"] += int(d["action"] == "保留")
            continue
        if d["t"] != "decision" or not d.get("views"):
            continue
        used = {}
        for x in d["shown"]:
            key = (x["id"], x["sha"])
            for view in by_item.get(key, []):
                if previous.get(key, "") < view["time"] <= d["time"]:
                    used[view["v"]] = view
            previous[key] = d["time"]
        counts["答え"] += 1
        counts["保留の回答"] += int(d["action"] == "保留")
        if not used:
            counts["表示情報不足"] += 1
            continue
        tags = {x["what"] for x in marks if x["v"] in used and x["time"] <= d["time"]}
        if "調べた" in tags:
            mode = "調べ直した"
        elif any(
            e.get("mode") == "detail" or ("mode" not in e and e.get("full")) for e in used.values()
        ):
            mode = "詳しい説明を見た"
        elif all(e.get("mode") == "list" for e in used.values()):
            mode = "一覧だけ"
        else:
            mode = "最初の説明だけ"
        counts[mode] += 1
        start = min(ts(e["time"]) for e in used.values())
        times.append((ts(d["time"]) - start).total_seconds())
    out = {
        n: counts[n]
        for n in (
            "答え",
            "保留の回答",
            "個別IDで指定",
            "最初の説明だけ",
            "詳しい説明を見た",
            "調べ直した",
            "一覧だけ",
            "表示情報不足",
        )
    }
    out.update(
        {
            "1回の秒（真ん中）": round(statistics.median(times), 1) if times else None,
            "説明を訂正した": sum(x["what"] == "訂正した" for x in marks),
            "修正案で変わった（本人が言ったときだけ）": sum(
                x["what"] == "修正案で変わった" for x in marks
            ),
            "答えの変更": sum("change" in v for v in events),
            "取り消し": sum(v["t"] == "void" for v in events),
            "読めない記録": bad + mbad + jl(run + "/shown.jsonl")[1],
        }
    )
    return out


def split_(run, repo, q, ids):
    a = find(board(run, repo), q, run)
    k = [x["id"] for x in a["指摘"]]
    assert set(ids) < set(k) and ids, "分ける指摘が、問いの一部になっていない"
    put(run, {"t": "split", "q": a["q"], "ids": ids, "rest": [x for x in k if x not in ids]})


def intro(B):  # PR ごとに最初の1回だけ出す前提
    e = B["about"]
    return (
        f"今回の変更：{e['change']}"
        + ("\n知っておくこと：\n" + "\n".join("- " + x for x in e["know"]) if e["know"] else "")
        if e
        else "※ この PR の前提は、担当が書いていない"
    )


G = {}


def uses(
    repo,
):  # どのファイルが、どのファイルを読み込んでいるか。行ごとの呼び出しではなく、ファイルの数を数える
    if repo in G:
        return G[repo]
    A = {
        os.path.relpath(os.path.join(d, f), repo)
        for d, ds, fs in os.walk(repo)
        if not ds.__setitem__(
            slice(None), [x for x in ds if x not in ("node_modules", ".git", ".next")]
        )
        for f in fs
        if re.search(r"\.[cm]?[jt]sx?$", f)
    }
    U = collections.defaultdict(set)
    for f in A:
        with open(os.path.join(repo, f), encoding="utf8", errors="replace") as source:
            text = source.read()
        for m in re.finditer(
            r"""(?:from|import|require\(|import\()\s*\(?["']([^"'\n]+)["']""", text
        ):
            s = m[1]
            p = (
                "src/" + s[2:]
                if s.startswith("@/")
                else os.path.normpath(os.path.join(os.path.dirname(f), s))
                if s.startswith(".")
                else None
            )
            if p:
                [
                    U[c].add(f)
                    for c in [
                        next(
                            (
                                c
                                for c in (
                                    p,
                                    *(
                                        p + e
                                        for e in (
                                            ".ts",
                                            ".tsx",
                                            ".js",
                                            ".mjs",
                                            ".cjs",
                                            "/index.ts",
                                            "/index.tsx",
                                        )
                                    ),
                                )
                                if c in A
                            ),
                            None,
                        )
                    ]
                    if c
                ]
    if len(G) >= 6:
        G.pop(next(iter(G)))
    G[repo] = (A, U)
    return G[repo]


def cost(
    b, repo
):  # AI が書いたのは、変える所・量の見込み・確かめること。ファイルの数・使う所・テストの有無は、機械が数える
    if (b.get("fix") or "なし").startswith("なし"):
        return "修正案が無いので、見積もれない" + (
            "。先に決めること：" + b["decide"] if b.get("decide") not in ("なし", None, "") else ""
        )
    if b.get("size") == "コードは変えない":
        return (
            f"コードは変えない（{'PR の説明文' if all(re.match(r'`?(?:desc\.md|(?:PR ?の)?説明文)', x) for x in b.get('touch') or []) else '文書'}だけを直す）。"
            + (
                f"先に決めること：{b['decide'].rstrip('。')}。"
                if not re.match(r"なし", b.get("decide") or "なし")
                else ""
            )
            + f"確かめること：{b.get('risk') or NA}"
        )
    r = Ref(repo)
    F = list(
        dict.fromkeys(
            r.full(m[1])
            for x in b.get("touch") or []
            for m in [re.match(r"`?(.+?)(?::\d.*)?`?$", x)]
            if m and not re.match(r"desc\.md$|(?:PR ?の)?説明文$", m[1])
        )
    )
    A, U = uses(repo)
    K = [f for f in F if f in A]
    T = lambda f: bool(re.search(r"(?:^|/)(?:__tests__|e2e)/|\.(?:test|spec)\.", f))
    by = set().union(*(U[f] for f in K)) - set(F) if K else set()
    m = f"{len(F)}ファイル" if F else "変える所が書かれていない"
    m += (
        f"（これを読み込むファイル{sum(not T(f) for f in by)}、直接のテスト{'あり' if any(map(T, by)) else 'なし'}{'、数えられないファイルもある' if len(K) < len(F) else ''}）"
        if K
        else ""
    )
    t = (
        {"足さなくてよい": "テストは足さなくてよい", "分からない": "テストの量は分からない"}.get(
            b.get("tests"), f"テストは{b.get('tests')}"
        )
        if b.get("tests")
        else ""
    )
    z = {"分からない": "実装の量は分からない"}.get(b.get("size"), f"実装は{b.get('size') or NA}")
    return (
        f"{z}{'、' + t if t else ''}（見込み）。{m}。"
        + (
            f"先に決めること：{b['decide'].rstrip('。')}。"
            if not re.match(r"なし", b.get("decide") or "なし")
            else ""
        )
        + f"確かめること：{b.get('risk') or NA}"
    )
