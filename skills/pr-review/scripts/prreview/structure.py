"""Review-only, versioned architecture deltas and optional team boundaries."""
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re

from .core import ENGINE, Problem, atomic, digest, json_text, load, node_env, require, run_child
from .snapshot import allowed, SENSITIVE

LABELS = {"checker":"個人設定", "boundaries":"レビュー規則"}
MODES = {"type":"型参照", "erased":"変換で消える参照", "static":"静的参照", "dynamic":"動的参照"}
STATE = {"unregistered":"未登録", "unavailable":"未導入", "partial":"一部未確認", "error":"解析失敗",
         "checked":"解析済み", "not-applicable":"対象変更なし"}
CODE=(".ts",".mts",".cts",".tsx",".js",".mjs",".cjs",".jsx")


def _settings(project):
    alt=os.environ.get("PR_REVIEW_BOUNDARIES")
    default=Path.home()/".config/pr-review/boundaries.json"
    if not alt and os.environ.get("PR_REVIEW_PROFILES"):
        return []
    path=Path(alt).expanduser() if alt else default
    if not alt and not path.exists():return []
    require(path.is_file() and not path.is_symlink(),"設定が読めません。")
    data=load(path)
    require(isinstance(data,dict),"設定はオブジェクトです。")
    rules=data.get(project,data.get(project.rsplit("/",1)[-1],[]))
    require(isinstance(rules,list) and len(rules)<=100,"規則が不正です。")
    seen=set()
    for r in rules:
        require(isinstance(r,dict) and set(r) <= {"id","from","to","packages","members","via","except","exceptNames","allowTypes","runtimeOnly","doc","anchor","label"},"未知の規則です。")
        require(re.fullmatch("[a-zA-Z0-9_-]{1,64}",r["id"]) and r["id"] not in seen, "規則名が重複または不正です。")
        seen.add(r["id"])
        require(("to" in r) != ("packages" in r) and r.get("from"),"参照の指定が不足しています。")
        for k in ("from","to","packages","members","except","exceptNames","allowTypes"):
            if k not in r: continue
            require(isinstance(r[k],list) and r[k] and all(isinstance(v,str) and v and v.isprintable()
                    and not v.startswith("/") and not set(v.split("/")) & {"",".",".."} and "\\" not in v for v in r[k]),"範囲が不正です。")
        require(type(r.get("runtimeOnly",False)) is bool and isinstance(r.get("via",""),str),"参照の条件が不正です。")
        require(isinstance(r["label"],str) and r['label'].isprintable() and len(r['label'])<=110,"規則の説明が不正です。")
        if "doc" in r or "anchor" in r:
            require(allowed(r["doc"]) and r["doc"].endswith((".md",".mdx",".txt")) and isinstance(r['anchor'],str) and r["anchor"].strip(),"規約の参照先が不正です。")
    require(not SENSITIVE.search(json_text(rules).encode()),"規則に機密情報の可能性があります。")
    return rules


def _boundary_scan(root,meta):
    rules=_settings(meta.get("project",""))
    if not rules:return dict(status="unregistered",issues=[],warnings=[])
    result=dict(status="checked",issues=[],warnings=[],fingerprint=digest(json_text(rules).encode()),
                sources=sorted(set(s for r in rules for s in r["from"])),rules={})
    if not any(f.endswith((*CODE,".json")) for f in meta["changed"]):
        result["status"]="not-applicable"
        return result
    for rule in rules:
        record=dict(label=rule['label'])
        if "doc" in rule:
            base=(root/"repo").resolve()
            path=base/rule["doc"]
            matches=[]
            if path.resolve()==path and path.is_file():
                matches=[n for n,line in enumerate(path.read_text().splitlines(),1) if rule["anchor"] in line]
            if len(matches)==1:
                record["basis"]=f"repo/{rule['doc']}:{matches[0]}"
            else:
                result["warnings"].append(f"{rule['id']} の規約が対象版で一意に見つかりません。")
        result["rules"][rule['id']]=record
    both=json.loads(run_child(["node","--max-old-space-size=512",str(ENGINE/"parts/boundaries.cjs"), str(root.resolve())],
                              cwd=ENGINE,env=node_env(),data=json.dumps(dict(rules=rules,changed=meta["changed"])).encode(),seconds=35))
    result["coverage"]={key:both[key]["coverage"] for key in ["before","repo"]}
    for side,data in both.items():
        cov=data["coverage"]
        cov['findings']=len(data['rows'])
        cov["by_rule"] = Counter(row["rule"] for row in data["rows"])
        if cov["failed"] or cov["unresolved"] or cov["dynamic"] or cov["missingSources"]:
            result["warnings"].append(f"{side}　構文等の失敗 {cov['failed']}、未解決 {cov['unresolved']}（変更ファイル内 {cov['unresolvedChanged']}）、"
                                      f"動的で特定不可 {cov['dynamic']}、収録範囲にない場所 {len(cov['missingSources'])}")
    if result["warnings"]: result["status"]="partial"
    remaining=Counter(tuple(x["key"]) for x in both["before"]["rows"])
    for issue in both["repo"]["rows"]:
        key=tuple(issue["key"])
        if remaining[key]>0:
            remaining[key]-=1
            continue
        rule=result["rules"][issue["rule"]]
        issue.update(rule)
        issue["message"]=f"{rule['label']}　{MODES[issue['mode']]} → {issue['target']}"
        if issue.get("binding"):issue["message"]+="　"+issue["binding"]
        result["issues"].append(issue)
    return result


def _safe_scan(fn):
    try:
        value=fn()
        require(not SENSITIVE.search(json_text(value).encode()),"機密の可能性")
        return value
    except (Problem,OSError,KeyError,ValueError,TypeError,ImportError,RecursionError,AttributeError):
        return dict(status="error",issues=[],warnings=["構造の解析が未完了です。設定と対象範囲を確認してください。"])


def analyze(root,meta,project_root,tracked):
    def registered():
        if not project_root:return dict(status="unregistered",issues=[],warnings=[])
        from . import architecture
        return architecture.analyze(root,meta,project_root=project_root,tracked=tracked)
    result={"checker":_safe_scan(registered), "boundaries":_safe_scan(lambda:_boundary_scan(root,meta))}
    # A grouping only limits reading. It never gives one answer to multiple findings.
    groups=defaultdict(list)
    for source in LABELS:
        for idx,x in enumerate(result[source]["issues"]):
            family="DB" if x["rule"].startswith("db-") else x["rule"]
            groups[(source,x["file"],family)].append(idx)
    result["groups"]=[dict(source=src,file=f,family=family,members=ids) for (src,f,family),ids in groups.items()]
    atomic(root/"architecture.json",result)
    return result


def rows(data,group):
    return [data[group["source"]]["issues"][i] for i in group["members"]]


def origin(group,row):
    return "対象版の規約" if row.get("basis") else LABELS[group["source"]]


def prior_counts(report, entries):
    """Count each selected rule once, including in groups with multiple DB checks."""
    counts = report.get("coverage", {}).get("before", {}).get("by_rule")
    if counts is None:
        return "変更前の規則別件数は未記録"
    rules = sorted({entry["rule"] for entry in entries})
    values = "、".join(f"{rule} {counts.get(rule, 0)}件" for rule in rules)
    return "変更前の検査範囲内で " + values


def questions(data):
    for i,g in enumerate(data["groups"],1):
        entries=rows(data,g);x=entries[0]
        locations=list(dict.fromkeys(f"repo/{p['file']}:{p['line']}" for p in entries))
        basis="　"+x['basis'] if x.get("basis") else ""
        yield dict(kind="構造",focus=True,reviewKey=f"A{i}",title=f"A{i} {origin(g,x)}・{g['family']}（増加{len(entries)}件）",
                   fact=f"{locations[0]}　{x['message'][:220]}{basis}　{prior_counts(data[g['source']],entries)}",
                   ask="context ID architecture で全件を読み、規約の適用範囲・例外・実害を確認。修正を分けられるものは個別に扱う。",
                   sites=[{"ref":ref} for ref in locations])


def summary(data):
    pieces=[]
    for key in LABELS:
        x=data[key]
        state=STATE.get(x['status'],x['status'])
        cov=x.get("coverage",{}).get("repo",{})
        coverage=f"、対象の変更 {cov['changed']}ファイル" if "changed" in cov else ""
        if cov.get("unresolvedChanged"):coverage+=f"、変更内の未解決参照 {cov['unresolvedChanged']}件"
        if key=="checker" and x.get('rules')==['as-const']:coverage+="、定数のみ"
        pieces.append(f"{LABELS[key]} {state}{coverage}、増加 {len(x['issues'])}件")
    return "構造　"+" ／ ".join(pieces)+"。"


def report(root):
    path=root/"architecture.json"
    if not path.is_file():return "この回では構造検査を収録していません。"
    d=load(path)
    lines=[summary(d),"規則キーの出現回数を変更前後で比較。既存分の増減は行番号だけで決めません。"]
    for src in LABELS:
        x=d[src]
        if x.get("fingerprint"):lines.append(f"{LABELS[src]}　設定 {x['fingerprint'][:12]}")
        if x.get("sources"):lines.append("対象　"+"、".join(x["sources"]))
        if src=="checker" and x.get("coverage"):
            lines.append("個人設定で比較。保存した基準・別ブランチの承認例外は未適用。チームの規則との対応を確認してください。")
        for side,title in (("before","変更前"),("repo","変更後")):
            c=x.get("coverage",{}).get(side)
            if not c:continue
            text=f"{title}　検査 {c['files']}ファイル、規則に該当 {c['findings']}件"
            if c.get('missingSources'):text+="　対象なし "+"、".join(c["missingSources"])
            if "exemptTypes" in c:text+=f"　型の例外 {c['exemptTypes']}件"
            lines.append(text)
            if c.get('unresolvedSites'):
                lines.append("変更内の未解決参照（先頭30件まで）　"+"、".join(f"{side}/{p}" for p in c["unresolvedSites"]))
        lines.extend("未確認　"+w for w in x.get("warnings",[]))
    for i,g in enumerate(d["groups"],1):
        prior = prior_counts(d[g["source"]], rows(d,g))
        lines.append(f"A{i}　{g['file']}　{g['family']}　{prior}")
        for j,p in enumerate(rows(d,g),1):
            lines.append(f"  {j}　repo/{p['file']}:{p['line']}　{p['rule']}　{p['message']}　{p.get('basis','')}".rstrip())
    return "\n".join(lines)


def verify_group(run,info,tree,item,spec,proof):
    from . import evidence as ev
    from .intake import REF
    ev.fields(spec,("architecture",),("members","basis"))
    key=ev.clean(spec["architecture"],10)
    data=ev.artifact(run,info,'architecture.json')
    require(re.fullmatch(r"A[1-9]\d*",key) and int(key[1:])<=len(data["groups"]),
            "構造の候補番号を確認してください。")
    g=data["groups"][int(key[1:])-1]
    group=rows(data,g)
    indices=spec.get('members',list(range(1,len(group)+1)))
    require(isinstance(indices,list) and indices and all(type(i) is int and 1<=i<=len(group) for i in indices)
            and len(set(indices))==len(indices),"対象の行番号は context のグループ内の番号で指定します。")
    checked=[group[i-1] for i in indices]
    for x in checked:
        require(any(m and m[2]==x['file'] and int(m[3])<=x['line']<=int(m[4] or m[3])
                    for m in map(REF.fullmatch,item["body"]["refs"])),
                "構造の各対象行を根拠に含めてください。一部だけなら members を指定します。")
        ev.cite(run,info,tree,f"repo/{x['file']}:{x['line']}")
        if x.get('basis'):ev.cite(run,info,tree,x["basis"])
    if "basis" in spec:ev.cite(run,info,tree,spec['basis'])
    report=data[g['source']]
    proof.update(source=g['source'],fingerprint=report['fingerprint'],checks=checked,
                 coverage=report['coverage'],members=indices,warnings=report.get('warnings',[]))
    refs=list(dict.fromkeys(x['basis'] for x in checked if x.get("basis")))
    label=origin(g,checked[0])
    scope="、".join(refs) or "チーム合意は別途確認"
    note="。一部の検査範囲は未確認" if proof["warnings"] else ""
    prior = prior_counts(report, checked)
    return ev.STRUCTURE,f"{key} {label}の {g['family']}、増加分のうち{len(checked)}件を照合。{prior}。{scope}{note}。"
