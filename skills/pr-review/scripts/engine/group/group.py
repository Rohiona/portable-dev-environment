# 何も捨てない。まとまりごとに、代表1件と、一緒にした指摘を全部残す
import re, math, os, collections

N = [
    "前提",
    "起きること",
    "決まっていないこと",
    "今の動き",
    "困ること",
    "戻し方",
    "変更前にも起きたか",
    "変更の目的との関係",
    "根拠",
    "確かめられなかったこと",
]
EXT = r"(?:tsx?|mts|cjs|mjs|js|tf|sql|yml|yaml|json|md|py|go|rb|vue|css|scss)"
TOK = re.compile(
    r"(?P<f>[\w\[\]().@/-]*[\w\])]\."
    + EXT
    + r")(?::(?P<a>\d+(?:\s*[-–〜~]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–〜~]\s*\d+)?)*))?|(?<![\w.]):(?P<b>\d+(?:\s*[-–〜~]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–〜~]\s*\d+)?)*)"
)


def files(root):
    o = []
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in ("node_modules", ".git")]
        o += [os.path.relpath(os.path.join(d, f), root) for f in fs]
    return o


class Ref:  # 書かれた場所を（ファイル, 行）にそろえる。「a.ts:14、:47-59」のような省略は、直前のファイルの続きとして読む
    def __init__(s, root):
        s.by = collections.defaultdict(list)
        [s.by[f.split("/")[-1]].append(f) for f in files(root)]

    def full(s, p):
        p = re.sub(r"^(?:\./)?(?:repo|before)/", "", p)
        c = [f for f in s.by.get(p.split("/")[-1], []) if f == p or f.endswith("/" + p)]
        return c[0] if len(c) == 1 else p  # 1つに決まらなければ、書かれたまま

    def __call__(s, t):
        t = re.sub(r"(?m)^\s*[-*]\s*\**変更前にも起きたか.*$", "", t)
        o = set()
        last = None
        for m in TOK.finditer(t):
            if m["f"]:
                last = s.full(m["f"])
            n = m["a"] or m["b"]
            if n and last:
                for a, b in re.findall(r"(\d+)(?:\s*[-–〜~]\s*(\d+))?", n):
                    o |= {(last, i) for i in range(int(a), min(int(b or a), int(a) + 60) + 1)}
        return o


def words(t):  # 言葉の近さに使う2文字ずつの並び。場所・記号・決まり文句は外す
    t = re.sub(r"`[^`]*" + EXT.replace("(?:", "(?:") + r"[^`]*`", " ", t)
    t = re.sub(
        r"(?m)^\s*[-*]\s*\**(?:根拠|確かめられなかったこと|変更の目的との関係|変更前にも起きたか|短い説明|修正案|直す手間|実害|発生条件|今回の変更との関係|修正案の候補|修正の手間)\**[：:].*$",
        "",
        t,
    )
    t = re.sub(r"重さ[：:]\S+|疑い[：:].*", "", t).lower()
    return [
        x
        for r in re.findall(r"[ぁ-んァ-ヶー一-龠a-z0-9_]+", t)
        for x in (r[i : i + 2] for i in range(len(r) - 1))
        if not re.fullmatch(r"[ぁ-ん]{2}", x)
    ]


def sims(T, refs):  # (言葉の近さ, 場所の重なり) を全部の組で出す
    W = [collections.Counter(words(t)) for t in T]
    n = len(T)
    df = collections.Counter(w for c in W for w in c)
    V = [{w: (1 + math.log(k)) * math.log(1 + n / df[w]) for w, k in c.items()} for c in W]
    L = [math.sqrt(sum(v * v for v in x.values())) or 1 for x in V]
    R = [refs(t) for t in T]
    F = [collections.Counter(p for p, _ in r) for r in R]

    def s(i, j):
        a, b = (i, j) if len(V[i]) < len(V[j]) else (j, i)
        c = sum(v * V[b].get(w, 0) for w, v in V[a].items()) / L[a] / L[b]
        r = len(R[i] & R[j]) / min(len(R[i]), len(R[j])) if R[i] and R[j] else None
        return c, r

    return s


LINE, BONUS, PL = (
    0.32,
    0.10,
    0.5,
)  # 同じとみなす線／場所が重なるときに足す点／場所の重なりの線。


def point(c, r):
    return c + (BONUS if (r or 0) >= PL else 0)


def cluster(
    T, refs, apart=None
):  # いちばん近いまとまりどうしから、順にまとめる。まとまり全体の平均が線より上のときだけ（似たものを伝って、別の話までつながるのを防ぐ）
    s = sims(T, refs)
    n = len(T)
    z = {(j, i): point(*s(i, j)) for i in range(n) for j in range(i)}
    g = [[i] for i in range(n)]
    av = lambda a, b: sum(z[min(x, y), max(x, y)] for x in a for y in b) / len(a) / len(b)
    hv = [(m := re.search(r"重さ\W{0,4}(大|中|小)", t)) and m[1] for t in T]
    ng = (
        lambda a, b: {"大", "小"} <= {hv[i] for i in a + b}
        or bool(apart)
        and any(apart(x, y) for x in a for y in b)
    )  # 重い指摘が軽い指摘の下に隠れないように、「大」と「小」は一緒にしない
    while len(g) > 1:
        v, a, b = max(
            (-1 if ng(g[a], g[b]) else av(g[a], g[b]), a, b)
            for b in range(len(g))
            for a in range(b)
        )
        if v < LINE:
            break
        g[a] = sorted(g[a] + g.pop(b))
    return sorted(g), z


def title(x):  # 仕様の抜けは箇条書きなので、太字の題か、最初の1文を題にする
    h = re.sub(r"^#{2,4}\s*", "", x.split("\n")[0])
    if not re.match(r"[-*]\s", h):
        return re.sub(r"^(?:指摘|抜け)\s*[\dA-Z]*\s*[：:]\s*", "", h).strip("* ")
    h = re.sub(r"^[-*]\s+", "", h)
    a = re.match(
        r"\**(?:問い\s*\d+|[A-Z]\d+)\**\s*[：:]\s*(.*)",
        re.sub(r"\s*\n\s*(?:[-*]\s+)?", " ", re.sub(r"^[-*]\s+", "", x)),
    )
    if a:
        return re.sub(r"（[^（）]*`[^（）]*）", "", a[1])[:90].strip()
    m = re.match(r"\*\*(.+?)\*\*", h)
    return re.sub(
        r"（[^（）]*(?:\.\w+:\d|`)[^（）]*）", "", m[1] if m else h.split("。")[0]
    ).strip()
