"""Declarative interaction checks. Only the recorded files cross into the guest."""
import json
import re
from pathlib import PurePosixPath
from . import evidence as ev
from .core import json_text, load, require
from .intake import REF
from .snapshot import allowed

OPS = {
    "click": (("selector",), ()),
    "input": (("selector","value"), ()),
    "navigate": (("url",),("replace","reader","field")),
    "back": ((),()), "forward": ((),()), "clearAlerts": ((),()),
    "render": ((),("props",)), "tick":(("ms",),()),
    "resolve": (("index","value"),("status",)), "reject": (("index",),("value",)),
    "position": (("value",),()),
}
OBSERVE = {"text","visible","url","alerts","requests","positions","permissions","timers","readings","calls"}


def _index(value, limit=256):
    return type(value) is int and 0 <= value < limit


def _point(value):
    return value is None or (isinstance(value,dict) and set(value)=={"latitude","longitude"}
        and all(type(x) in (int,float) for x in value.values())
        and -90<=value["latitude"]<=90 and -180<=value["longitude"]<=180)


def scenario(data, readers):
    ev.fields(data, ("steps",), ("props","instances","initial","refresh","hidden","remountOnPath"))
    initial=data.get("initial",{})
    ev.fields(initial,(),("url","position","permission"))
    require(initial.get("permission","prompt") in ("prompt","denied","granted"),"権限の指定が不正です。")
    require(initial.get("position")=="pending" or _point(initial.get("position")), "位置情報を確認してください。")
    if "url" in initial:ev.clean(initial["url"],1500)
    require(all(type(data.get(k,False)) is bool for k in ("refresh","remountOnPath")),
            "再描画の設定は真偽値で指定します。")
    require(not ("props" in data and "instances" in data), "props と instances は併用できません。")
    props=data.get("instances",[data.get("props",{})])
    require(isinstance(props,list) and 1<=len(props)<=8 and all(isinstance(p,dict) for p in props),
            "部品の入力はオブジェクトで指定します。")
    if "hidden" in data:ev.clean(data["hidden"],160)
    steps=data["steps"]
    require(isinstance(steps,list) and len(steps)<=40,"操作は40件までです。")
    for step in steps:
        require(isinstance(step,dict) and isinstance(step.get("op"),str) and step["op"] in OPS,
                "未対応の画面操作です。")
        op=step["op"]
        required,optional=OPS[op]
        ev.fields(step,("op",*required),optional)
        if "selector" in step:ev.clean(step["selector"],160)
        if "index" in step:require(_index(step["index"]),"通信番号は0始まりです。")
        if "reader" in step:require(_index(step["reader"],readers),"参照する関数番号を確認してください。")
        if "ms" in step:require(_index(step["ms"],86400001),"仮想時間は1日までです。")
        if "url" in step:ev.clean(step["url"],1500)
        if "replace" in step:require(type(step["replace"]) is bool,"replace は真偽値で指定します。")
        if "field" in step:require("reader" in step and isinstance(step["field"],str),"読み取り先が不足しています。")
        if "status" in step:require(_index(step["status"],600) and step["status"]>=100,"HTTP応答コードが不正です。")
        if op=="input":require(isinstance(step["value"],str),"入力は文字列です。")
        if op=="position":require(_point(step["value"]),"位置情報を確認してください。")
        if "props" in step:require(isinstance(step["props"],dict) and "instances" not in data,"単一部品の props を指定してください。")


def validate(ui, scenes):
    ev.fields(ui,("entry",),("symbol","handlers","readers","mocks","files"))
    require(isinstance(ui.get("files",[]),list),"files は配列です。")
    names=[ui["entry"],*ui.get("files",[])]
    for k in ("handlers","readers"):
        slots=ui.get(k,[])
        require(isinstance(slots,list) and len(slots)<=8,"補助関数は各8件までです。")
        for slot in slots:
            if k=="handlers":
                ev.fields(slot,("file","name","id"),("args","label"))
                require(isinstance(slot["id"],str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,79}",slot["id"]),"ボタンIDが不正です。")
            else:ev.fields(slot,("file","name"),("args",))
            require(isinstance(slot.get("args",[]),list),"引数は配列です。")
            names.append(slot["file"])
    require(all(isinstance(n,str) and allowed(n) and n.endswith(ev.TYPES) for n in names),"画面の参照先が不正です。")
    mocks=ui.get("mocks",{})
    require(isinstance(mocks,dict) and len(mocks)<=64,"模擬モジュールの指定が不正です。")
    for key,defs in mocks.items():
        require(isinstance(defs,dict) and key and len(key)<500,"模擬の指定が不正です。")
        for definition in defs.values():
            ev.fields(definition,("kind",),("value","when","otherwise"))
            require(definition["kind"] in ("value","return","request","stringify","children","error","throw","search","path"),"未対応の模擬方法です。")
    for sc in scenes:scenario(sc,len(ui.get("readers",[])))
    return list(dict.fromkeys(names))


def _binding(run, side, consumers):
    """Bind the entire renderer to one installation before loading any guest."""
    info = load(run / "source.json")
    if "inventory.json" not in info.get("artifacts", {}):
        raise ev.Unavailable("版の記録がありません。start --new で同じ版を準備してください。")
    frozen = ev.artifact(run, info, "inventory.json")[side]
    if "react" not in frozen:
        raise ev.Unavailable("この回は React の版を収集していません。start --new で同じ版を準備してください。")
    binding = None
    for file in consumers:
        scope = frozen["react"].get(str(PurePosixPath(file).parent))
        if not scope:
            raise ev.Unavailable(f"{file} を管理するロックファイルを特定できません。")
        if "error" in scope:
            raise ev.Unavailable(f"{file}　{scope['error']}")
        path, versions = scope["lock"], scope["versions"]
        if versions["react"] != versions["react-dom"]:
            raise ev.Unavailable(
                f"{path}　React {versions['react']} と React DOM {versions['react-dom']} が異なります。"
            )
        if binding and scope != binding:
            raise ev.Unavailable(f"{file} が異なる React を参照しています。部品ごとに分けて検証してください。")
        binding = scope
    return dict(binding, blob=frozen["dependencies"][binding["lock"]], consumers=consumers)


def simulate(run, tree, ui, scenes, side="repo"):
    names=validate(ui,scenes)
    index=tree[side]
    if any(name not in index for name in names):
        raise ev.Unavailable("部品または依存がこの版にありません。")
    data=dict(ui,available=[n for n in index if n.endswith((*ev.TYPES,".json"))],
              cases=[dict(args=[sc]) for sc in scenes])
    for _ in range(13):
        sources=ev.read_modules(run/"input"/side,index,names)
        data["files"]={k:v for k,v in sources.items() if k.endswith(ev.TYPES)}
        data["configs"]={k:v for k,v in sources.items() if k.endswith(".json")}
        response=ev.runner("ui-probe.cjs",dict(data,inspectReact=True))
        need=response.get("needed")
        if not need:break
        if not all(f in index and f not in names and f.endswith((*ev.TYPES,".json")) for f in need):
            raise ev.Unavailable("画面の依存を解決できません。")
        names.extend(need)
    else:raise ev.Unavailable("画面の依存が12回の探索でそろいません。")
    consumers = response["consumers"]
    require(ui["entry"] in consumers and set(consumers) <= data["files"].keys(),
            "画面の依存元を確認できません。")
    binding = _binding(run, side, consumers)
    version = binding["versions"]["react"]
    try:
        response = ev.runner("ui-probe.cjs",dict(data,reactVersion=version))
    except ev.Unavailable as err:
        raise ev.Unavailable(f"{binding['lock']}　React / React DOM {version}。{err}") from err
    if response.get("versions") != binding["versions"] or response.get("consumers") != consumers:
        raise ev.Unavailable("検証環境の React の版または参照元が事前の照合と一致しません。")
    binding["actual"] = response["versions"]
    results=response["results"]
    for sc,x in zip(scenes,results,strict=True):
        require(ui["entry"] in x["loaded"] and len(x["frames"])==1+len(sc["steps"]),"画面の実行記録が不完全です。")
    return dict(results=results,runtime=response["runtime"],react=binding,sources={f:index[f] for f in names})


def preview(run,spec,full=False):
    ev.fields(spec,("ui","scenario"))
    ev.safe_bytes(spec)
    info=load(run/"source.json")
    tree=ev.artifact(run,info,"tree-id.json")
    try:
        ev.versions()
        observed=simulate(run,tree,spec["ui"],[spec["scenario"]])
    except ev.Unavailable as err:
        return json_text(dict(state=ev.UNKNOWN,reason=str(err))).rstrip()
    result=observed["results"][0]
    if full:
        return json_text(dict(result,react=observed["react"])).rstrip()
    last=result['frames'][-1]
    compact=dict(state="模擬画面の観測",versions=observed["react"]["actual"],
        steps=len(result['frames'])-1,url=last["url"][:300],
        text=last["text"][:260],alerts=[s[:160] for s in last["alerts"][-3:]],
        requests=[q['status'] for q in last['requests'][:30]],positions=len(last["positions"]),
        logs=len(last["logs"]),timers=last["timers"],mocked=len(result['mocked']))
    return json.dumps(compact,ensure_ascii=False)


def changes(a,b):
    if ev.same(a,b):return 0
    if isinstance(a,dict) and isinstance(b,dict):
        return len(set(a)^set(b))+sum(changes(a[k],b[k]) for k in set(a)&set(b))
    if isinstance(a,list) and isinstance(b,list):
        if len(a)==len(b):return sum(changes(x,y) for x,y in zip(a,b))
        if abs(len(a)-len(b))==1:
            longer,shorter=(a,b) if len(a)>len(b) else (b,a)
            if any(ev.same(longer[:i]+longer[i+1:],shorter) for i in range(len(longer))):return 1
    return 1


def observe(frame,field):
    path=field.split(".")
    require(path[0] in OBSERVE and len(path)<=5,"観測する項目を確認してください。")
    value=frame
    for k in path:
        if isinstance(value,list) and k=="length":
            value=len(value)
        elif isinstance(value,list) and k.isdecimal() and int(k)<len(value):
            value=value[int(k)]
        elif isinstance(value,dict) and k in value:value=value[k]
        else:raise ev.Unavailable("指定した項目を観測できません。")
    return value


def experiment(run,tree,spec,side):
    order=("problem","control")
    scenes=[spec[k]["scenario"] for k in order]
    first=simulate(run,tree,spec["ui"],scenes,side)
    second=simulate(run,tree,spec["ui"],scenes[::-1],side)
    result=dict(runtime=first["runtime"],sources=first["sources"],observations=dict(zip(order,first["results"])),
        replay=dict(zip(order,second["results"][::-1])))
    if first["react"] != second["react"]:
        raise ev.Unavailable("再実行時に画面の依存が変わりました。")
    result["react"] = first["react"]
    if not ev.same(result["observations"],result["replay"]):
        return dict(result,state="不成立",reason="実行順を変えると画面の結果が変わりました。")
    for k in order:
        case=spec[k]
        frames=result["observations"][k]["frames"]
        last=frames[-1]
        if not ev.same(case.get("logs",[]),[x for x in last["logs"] if x["level"] in ('warn','error')]):
            return dict(result,state="不成立",reason="想定外の警告またはエラーがありました。")
        pending=any(q["status"]=="pending" for q in last["requests"]+last["positions"]) or last["timers"]
        if pending and not case.get("pending"):
            return dict(result,state="不成立",reason="通信・位置情報・タイマーに待機中の処理があります。")
        value=observe(last,spec["observe"])
        result["actual" if k=="problem" else "control"]=value
    if not ev.same(result["control"],spec["control"]["expected"]):
        return dict(result,state="不成立",reason="画面の対照が期待値と一致しません。")
    if ev.same(result["actual"],spec["problem"]["expected"]):return dict(result,state="期待どおり")
    if ev.same(result["actual"],spec["problem"]["failure"]):return dict(result,state="問題を観測")
    return dict(result,state="不成立",reason="想定とは異なる画面の結果でした。")


def verify(run,info,tree,item,spec,proof):
    ev.fields(spec,("ui","condition","basis","observe","problem","control"),("mock_basis",))
    ev.cite(run,info,tree,spec["basis"])
    ev.clean(spec["condition"])
    ev.clean(spec["observe"],100)
    for k in ("problem","control"):
        case=spec[k]
        ev.fields(case,("scenario","expected",*(["failure"] if k=="problem" else [])),("logs","pending"))
        if "pending" in case:ev.clean(case["pending"])
    ui=spec["ui"]
    prob,control=spec['problem'],spec['control']
    validate(ui,[prob["scenario"],control["scenario"]])
    require(not ev.same(prob["failure"],prob["expected"]),"期待値と問題の観測値が同じです。")
    require(prob["scenario"].get("hidden")==control["scenario"].get("hidden"),
            "非表示を判定する条件は両方の画面でそろえてください。")
    require(changes(prob["scenario"],control["scenario"])==1,"同じ画面の台本で条件を1つだけ変えてください。")
    if ui.get("mocks") or ui.get("handlers") or ui.get("readers"):
        require("mock_basis" in spec,"模擬した部品や補助操作には根拠が必要です。")
    if "mock_basis" in spec:ev.cite(run,info,tree,spec["mock_basis"])
    require(any(REF.fullmatch(ref)[2]==ui["entry"] for ref in item['body']['refs']),
            "画面の入口を指摘の根拠に含めてください。")
    new=proof['repo']=experiment(run,tree,spec,"repo")
    try:old=experiment(run,tree,spec,"before")
    except ev.Unavailable as exc:old=dict(state="比較不可",reason=str(exc))
    proof['before']=old
    if new['state']!="問題を観測":
        return ev.UNKNOWN,new.get("reason","試した条件では再現しませんでした。")
    proof['comparison']={"問題を観測":"以前から","期待どおり":"今回から"}.get(old["state"],"比較不可")
    stated={"はい":"以前から","いいえ":"今回から"}.get(item["body"].get("before_answer"))
    if stated and proof["comparison"] not in (stated,"比較不可"):
        return ev.UNKNOWN,"変更前の観測が提出内容と異なります。訂正後に再検証してください。"
    version = new["react"]["actual"]["react"]
    return ev.CONDITIONAL,f"React / React DOM {version} と jsdom の模擬画面で対照と再実行を確認。実機・実通信は未確認。"
