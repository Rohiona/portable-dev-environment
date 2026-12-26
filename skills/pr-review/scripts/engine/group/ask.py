import re
from group import N, words

NEW = 0.6


def field(x, k):
    m = re.search(
        rf"(?ms)^\s*[-*]\s*\**{k}\**\s*[：:]\s*(.*?)(?=^\s*[-*]\s*\**(?:{'|'.join(N)})\**\s*[：:]|\Z)",
        x,
    )
    return m[1].strip() if m else None


def news(rep, x, idf):  # 一緒にした側にだけ書かれている文。代表に無い言葉の割合が高いもの
    have = set(words(rep))
    o = []
    for s in re.split(
        r"(?<=。)|\n",
        re.sub(
            r"(?m)^\s*[-*]\s*\**(?:戻し方|変更前にも起きたか|変更の目的との関係|根拠|確かめられなかったこと|短い説明|修正案|直す手間|実害|発生条件|今回の変更との関係|修正案の候補|修正の手間)\**\s*[：:].*$",
            "",
            x,
        ),
    ):
        w = set(words(s))
        a = sum(idf(q) for q in w)
        if len(w) >= 6 and sum(idf(q) for q in w - have) / a >= NEW:
            o.append(
                (sum(idf(q) for q in w - have), re.sub(r"^\s*(?:[-*]|\d+[.．])\s*", "", s).strip())
            )
    return o
