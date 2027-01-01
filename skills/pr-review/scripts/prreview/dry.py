"""Candidate locations and repeatable, input-scoped comparison of two helpers."""
import json
import re
from . import evidence as ev
from .core import Problem, atomic, json_text, load, require
from .intake import REF
from .snapshot import SENSITIVE, allowed

KINDS={"exact":"同形の処理","similar":"類似処理","block":"関数内の繰り返し"}
FIELDS=("file","from","to","name")


def location(side):
    return f"repo/{side['file']}:{side['from']}-{side['to']}"


def pair(source, peer=1):
    peers=[source["right"],*source.get("others",[])]
    require(type(peer) is int and 1<=peer<=len(peers),"比較相手の番号を確認してください。")
    return source['left'],peers[peer-1]


def save(root,data):
    out=dict(issues=[],warnings=list(data.get("warnings",[])),status=data.get("status","checked"))
    for issue in data.get("issues",[]):
        try:
            require(issue["kind"] in KINDS,"形式が不正です。")
            for side in [issue['left'],issue['right'],*issue.get("others",[])]:
                require(allowed(side["file"]) and side["file"].endswith(ev.TYPES)
                        and 1<=side["from"]<=side["to"] and side["name"].isprintable(),
                        "重複箇所が不正です。")
            require(not SENSITIVE.search(json_text(issue).encode()),"保護対象です。")
            out["issues"].append(issue)
        except (KeyError,ValueError,TypeError,AttributeError,Problem):
            out["warnings"].append("重複候補1件の根拠が不完全です。差分を直接確認してください。")
    out['issues'].sort(key=lambda x:(x["left"]["file"],x["left"]["from"],x["kind"],x["right"]["file"],x["right"]["from"]))
    atomic(root/"dry.json",out)
    return out


def summary(d):
    if d.get("status")=="not-applicable": return "重複検査　対象のTypeScript差分なし。"
    if d.get("status")=="unavailable": return "重複検査を完了できませんでした。差分で確認してください。"
    kinds=[x["kind"] for x in d["issues"]]
    counts="、".join(f"{label} {kinds.count(k)}件" for k,label in KINDS.items() if k in kinds)
    return f"重複候補　{counts or '0件'}。"+(" ".join(d["warnings"]))


def questions(data):
    for i,x in enumerate(data['issues'],1):
        a,b=pair(x)
        n=len(x.get("others",[]))
        fact=f"{a['name']} {location(a)} と {b['name']} {location(b)}"
        if n:fact+=f"、ほか{n}か所"
        yield dict(kind="DRY",focus=True,reviewKey=f"D{i}",title=f"D{i} {KINDS[x['kind']]}",
                   fact=fact,
                   ask="同じルールを別々に直す実害があるか。共通化の前に compare-dry で通常値・境界値を比較。",
                   sites=[{"ref":location(a)},{"ref":location(b)}],peers=[location(b)])


def report(root):
    if not (root/"dry.json").is_file():return "この回では重複の検査を収録していません。"
    d=load(root/"dry.json")
    lines=[summary(d),"同じ版に含まれる処理を比較。番号は比較相手の選択用です。"]
    for i,item in enumerate(d["issues"],1):
        a=item['left']
        lines.append(f"D{i} {KINDS[item['kind']]}　{a['name']} {location(a)}")
        for j,b in enumerate([item['right'],*item.get("others",[])],1):
            score=f"　類似度 {item['score']}" if j==1 and 'score' in item else ""
            lines.append(f"  {j}　{b['name']} {location(b)}{score}")
    return "\n".join(lines)


def candidate(run,info,key):
    issues=ev.artifact(run,info,'dry.json')['issues']
    require(isinstance(key,str) and re.fullmatch(r"D[1-9]\d{0,6}",key) and int(key[1:])<=len(issues),
            "対象の重複候補を確認してください。")
    return issues[int(key[1:])-1]


def compare(run,tree,issue,peer,cases,proof):
    left,right=pair(issue,peer)
    require(isinstance(cases,list) and 2<=len(cases)<=8, "通常値と境界値を含む2〜8例が必要です。")
    for c in cases:
        ev.fields(c,("args",),("label",))
        if "label" in c:ev.clean(c["label"],80)
        require(isinstance(c["args"],list) and len(c["args"])<=64, "引数を配列で指定してください。")
        if issue["kind"]=="block":
            require(len(c["args"])==1,"関数内の繰り返しには入力項目の値を1つだけ指定してください。")
    require(len({json.dumps(c['args'],sort_keys=True,allow_nan=False) for c in cases})==len(cases),
            "入力の重複があります。異なる例で比較してください。")
    index=tree["repo"]
    names=list(dict.fromkeys([left["file"],right["file"]]))
    args={k:{f:side[f] for f in FIELDS} for k,side in (("left",left),("right",right))}
    args['available']=[n for n in index if n.endswith((*ev.TYPES, ".json"))]
    runner="compare-blocks.cjs" if issue["kind"]=="block" else "compare-functions.cjs"
    observations=[]
    proof.update(kind=issue["kind"],left=left,right=right,peer=peer,tools=ev.versions())
    for order in [cases,cases[::-1]]:
        args['cases']=[dict(args=c['args']) for c in order]
        for _ in range(13):
            sources=ev.read_modules(run/"input/repo",index,names)
            args["files"]={f:s for f,s in sources.items() if f.endswith(ev.TYPES)}
            args["configs"]={f:s for f,s in sources.items() if f.endswith(".json")}
            result=ev.runner(runner,args)
            needed=result.get("needed")
            if not needed:break
            if not all(f in index and f not in names and f.endswith((*ev.TYPES,".json")) for f in needed):
                raise ev.Unavailable("依存ファイルの解決が不完全です。")
            names.extend(needed)
        else:raise ev.Unavailable("依存を12段先までに解決できません。")
        rows=[]
        for a,b in zip(result["left"],result["right"],strict=True):
            if left["file"] not in a["loaded"] or right["file"] not in b["loaded"]:
                raise ev.Unavailable("対象の読み込みを確認できません。")
            rows.append(dict(left=a,right=b))
        require(len(rows)==len(cases),"観測数に不足があります。")
        observations.append(rows)
    actual,replay=observations
    replay.reverse()
    proof.update(runtime=result['runtime'],sources={n:index[n] for n in names},observations=actual,replay=replay)
    if not ev.same(actual,replay):raise ev.Unavailable("順序を入れ替えた再実行で結果が揺れました。")
    differences=[]
    meaningful=False
    for i,row in enumerate(actual,1):
        a,b=row['left'],row['right']
        delta=[k for k in ("returnedVoid","value","args","logs","calls") if not ev.same(a.get(k),b.get(k))]
        if delta:differences.append(dict(case=i,fields=delta))
        for x in (a,b):
            if not x.get("returnedVoid") or not ev.same(x["args"],cases[i-1]["args"]) or x["logs"]:
                meaningful=True
    if not meaningful:raise ev.Unavailable("戻り値・引数の変更・ログがなく効果を観測できません。")
    proof['differences']=differences
    proof['equal']=not differences
    return not differences


def outcome(key,proof):
    n=len(proof["observations"])
    if proof["equal"]:
        text=f"{n}例で戻り値・実行後の引数・ログが一致。試していない入力は未確認。"
    else:
        changed="、".join(str(d["case"]) for d in proof["differences"])
        text=f"{n}例のうち例 {changed} で差を確認。そのままの置換は避けてください。"
        diff=proof["differences"][0]
        row=proof["observations"][diff["case"]-1]
        if set(diff['fields']) & {'returnedVoid','value'}:
            def describe(r):
                if r.get("returnedVoid"):return "undefined"
                val=json.dumps(r['value'],ensure_ascii=False)
                return val if len(val)<=44 else val[:43]+"…"
            text+=f" 例{diff['case']}の戻り値　左 {describe(row['left'])}、右 {describe(row['right'])}。"
        if "args" in diff["fields"]:text+=" 実行後の引数が異なります。"
        if "logs" in diff["fields"]:text+=" ログが異なります。"
    if proof["kind"]=="block":text+=" 項目名をそろえ、読み取りから空の出力先への代入までを比較。"
    return f"{key}（相手{proof['peer']}）{text}"


def preview(run,key,spec):
    info=load(run/'source.json')
    ev.fields(spec,("cases",),("peer",))
    ev.safe_bytes(spec)
    issue=candidate(run,info,key)
    proof={}
    try:
        compare(run,ev.artifact(run,info,"tree-id.json"),issue,spec.get("peer",1),spec["cases"],proof)
    except ev.Unavailable as err:
        return json_text(dict(status=ev.UNKNOWN,reason=str(err))).rstrip()
    rows=[]
    for i,row in enumerate(proof["observations"],1):
        def compact(side):
            v=row[side]
            return {k:v[k] for k in ("value","returnedVoid","args","logs") if k in v and
               (k!="args" or not ev.same(v[k],spec["cases"][i-1]['args']))}
        rows.append(dict(case=i,left=compact("left"),right=compact("right")))
    return json_text(dict(status=outcome(key,proof),differences=proof["differences"],results=rows)).rstrip()


def verify_pair(run,info,tree,item,spec,proof):
    ev.fields(spec,("dry","basis","cases"),("peer","intent"))
    key=spec['dry']
    ev.cite(run,info,tree,spec["basis"])
    issue=candidate(run,info,key)
    peer=spec.get("peer",1)
    a,b=pair(issue,peer)
    def fits(side,ref):
        m=REF.fullmatch(ref)
        return m and m[2]==side["file"] and side["from"]<=int(m[3])<=int(m[4] or m[3])<=side["to"]
    refs=item['body']['refs']
    require(any(x!=y and fits(a,x) and fits(b,y) for x in refs for y in refs),
            "重複候補の両側の根拠を別々に指定してください。")
    intent=spec.get("intent","reuse")
    require(intent in ("reuse","difference"),"比較の目的を確認してください。")
    matches=compare(run,tree,issue,peer,spec["cases"],proof)
    text=outcome(key,proof)
    if not matches and (intent!="difference" or item['body'].get('fix')!="なし"):
        # Said to be interchangeable and observed otherwise: the check answered. A finding about
        # the difference that still proposes direct replacement has to be corrected before it counts.
        if intent!="difference":proof["outcome"]=ev.CONTRARY
        return ev.UNKNOWN,text+" 実害が差そのものなら amend で直接置換の案を外して再確認してください。"
    if matches and intent=="difference":
        # Both sides ran and agreed. The claimed difference was looked for and not seen.
        proof["outcome"]=ev.NOT_SEEN
        return ev.UNKNOWN,"指定された入力で差を確認できません。"
    return ev.DUPLICATE,text
