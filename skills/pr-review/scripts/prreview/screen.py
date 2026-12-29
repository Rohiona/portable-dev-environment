"""Declarative interaction checks. Only the recorded files cross into the guest."""
import json
import re
from pathlib import PurePosixPath
from . import evidence as ev
from .core import Problem, json_text, load, require
from .intake import REF
from .snapshot import allowed

OPS = {
    "click": (("selector",), ()),
    "input": (("selector","value"), ()),
    "files": (("selector", "files"), ()),
    "navigate": (("url",),("replace","reader","field")),
    "back": ((),()), "forward": ((),()), "clearAlerts": ((),()),
    "render": ((),("props",)), "tick":(("ms",),()),
    "resolve": (("index","value"),("status",)), "reject": (("index",),("value",)),
    "resolveMock": (("index", "value"), ()), "rejectMock": (("index",), ("value",)),
    "position": (("value",),()),
}
OBSERVE = {"text","visible","url","alerts","requests","positions","permissions","timers","readings","calls",
           "callbacks", "deferred"}


def _index(value, limit=256):
    return type(value) is int and 0 <= value < limit


def _point(value):
    return value is None or (isinstance(value,dict) and set(value)=={"latitude","longitude"}
        and all(type(x) in (int,float) for x in value.values())
        and -90<=value["latitude"]<=90 and -180<=value["longitude"]<=180)


def _recorders(props, ids):
    """Markers are legal only as prop values. Names address one log per scene."""
    todo = list(props.values())
    require("$callback" not in props, "記録用の関数は props の各値に指定してください。")
    while todo:
        v = todo.pop()
        if isinstance(v, list):
            todo.extend(v)
        elif isinstance(v, dict):
            if "$callback" not in v:
                todo.extend(v.values())
                continue
            name = v["$callback"]
            require(len(v) == 1 and isinstance(name, str)
                    and re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", name)
                    and name not in ("constructor", "prototype"),
                    "$callback には記録名だけを指定してください。")
            ids.add(name)
            require(len(ids) <= 32, "記録する関数は1シナリオ32種類までです。")


def _files(items):
    require(isinstance(items, list) and 1 <= len(items) <= 8, "合成ファイルは1〜8件です。")
    for f in items:
        ev.fields(f, ("name",), ("type", "size", "lastModified"))
        name, mime = f["name"], f.get("type", "")
        require(isinstance(name, str) and 1 <= len(name) <= 128 and name not in (".", "..")
                and not re.search(r"[\\/:\x00-\x1f\x7f-\x9f]", name),
                "合成ファイルにはパスを含まない名前を指定してください。")
        require(isinstance(mime, str) and re.fullmatch(r"[ -~]{0,100}", mime)
                and all(_index(f.get(k, 0), 2**53) for k in ("size", "lastModified")),
                "合成ファイルの type、size、lastModified を確認してください。")


def scenario(data, readers):
    ev.fields(data, ("steps",), ("props","instances","initial","refresh","hidden","remountOnPath"))
    initial=data.get("initial",{})
    ev.fields(initial,(),("url","position","permission","intersection"))
    require(initial.get("intersection", "idle") == "idle", "intersection は idle のみ指定できます。")
    require(initial.get("permission","prompt") in ("prompt","denied","granted"),"権限の指定が不正です。")
    require(initial.get("position")=="pending" or _point(initial.get("position")), "位置情報を確認してください。")
    if "url" in initial:ev.clean(initial["url"],1500)
    require(all(type(data.get(k,False)) is bool for k in ("refresh","remountOnPath")),
            "再描画の設定は真偽値で指定します。")
    require(not ("props" in data and "instances" in data), "props と instances は併用できません。")
    props=data.get("instances",[data.get("props",{})])
    require(isinstance(props,list) and 1<=len(props)<=8 and all(isinstance(p,dict) for p in props),
            "部品の入力はオブジェクトで指定します。")
    ids = set()
    for item in props:
        _recorders(item, ids)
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
        if "index" in step:require(_index(step["index"]),"通信・非同期処理の番号は0〜255です。")
        if "reader" in step:require(_index(step["reader"],readers),"参照する関数番号を確認してください。")
        if "ms" in step:require(_index(step["ms"],86400001),"仮想時間は1日までです。")
        if "url" in step:ev.clean(step["url"],1500)
        if "replace" in step:require(type(step["replace"]) is bool,"replace は真偽値で指定します。")
        if "field" in step:require("reader" in step and isinstance(step["field"],str),"読み取り先が不足しています。")
        if "status" in step:require(_index(step["status"],600) and step["status"]>=100,"HTTP応答コードが不正です。")
        if op=="input":require(isinstance(step["value"],str),"入力は文字列です。")
        if op=="files":_files(step["files"])
        if op=="rejectMock" and "value" in step:ev.clean(step["value"],300)
        if op=="position":require(_point(step["value"]),"位置情報を確認してください。")
        if "props" in step:
            require(isinstance(step["props"],dict) and "instances" not in data,"単一部品の props を指定してください。")
            _recorders(step["props"], ids)


_LEAVES = {"value","return","request","stringify","children","error","throw","search","path"}
_CALLABLES = {"return","request","stringify","throw","factory","identity","prop","deferred"}


def _mock_name(name):
    return (isinstance(name, str) and re.fullmatch(r"[$_a-zA-Z][\w$]*", name, re.ASCII)
            and name not in ("constructor", "__proto__", "prototype"))


def _validate_exports(exports):
    """Mirror the guest loader's bounds. Only 'members' contains nested mocks."""
    count = 0

    def visit(defs, prefix, depth):
        nonlocal count
        require(isinstance(defs, dict) and len(defs) <= 64 and (depth == 0 or defs),
                "模擬の members には1〜64件の名前と定義を指定してください。")
        require(depth <= 4, "模擬の members は4階層までです。")
        count += len(defs)
        require(count <= 256, "模擬は1モジュールにつき合計256件までです。")
        for name, definition in defs.items():
            require(_mock_name(name), "模擬の名前はドットを含まない識別子にしてください。")
            path = prefix + name
            require(isinstance(definition, dict) and isinstance(definition.get("kind"), str),
                    f"{path} に模擬の kind を指定してください。")
            kind = definition["kind"]
            if kind in ("object", "factory"):
                ev.fields(definition, ("kind", "members"))
                visit(definition["members"], path + ".", depth + 1)
            elif kind == "prop":
                ev.fields(definition, ("kind", "key"))
                require(_mock_name(definition["key"]), f"{path} の key に属性名を指定してください。")
            elif kind in ("identity", "deferred"):
                ev.fields(definition, ("kind",))
            else:
                require(kind in _LEAVES, f"{path} の模擬方法に対応していません。")
                ev.fields(definition, ("kind",), ("value","when","otherwise"))
    visit(exports, "", 0)


def _logged_mock(mocks, module, path):
    parts = path.split(".")
    mock = mocks.get(module, {}).get(parts[0], {})
    for key in parts[1:]:
        mock = mock.get("members", {}).get(key, {})
    return mock.get("kind") in _CALLABLES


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
        _validate_exports(defs)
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
    response={}
    def narrow(reason):
        # An application screen often imports far more than one check can hold. Say where it fans out.
        rows=[r for r in response.get("fanout") or [] if isinstance(r,dict) and type(r.get("files")) is int]
        if not rows:return reason
        return (reason+"　入口が import する指定子ごとの読み込み量（少なくとも）　"
            +"、".join(f"\"{ev._line(r.get('name'),160)}\" {r['files']}件" for r in rows[:8])
            +"　検証に関わらない大きな枝を模擬に置き換え、範囲を絞ってください。")
    for _ in range(13):
        try:sources=ev.read_modules(run/"input"/side,index,names)
        except ev.Unavailable as err:raise ev.Unavailable(narrow(str(err))) from err
        data["files"]={k:v for k,v in sources.items() if k.endswith(ev.TYPES)}
        data["configs"]={k:v for k,v in sources.items() if k.endswith(".json")}
        response=ev.runner("ui-probe.cjs",dict(data,inspectReact=True))
        need=response.get("needed")
        if not need:break
        if not all(f in index and f not in names and f.endswith((*ev.TYPES,".json")) for f in need):
            raise ev.Unavailable("画面の依存を解決できません。")
        names.extend(need)
    else:raise ev.Unavailable(narrow("画面の依存が12回の探索でそろいません。"))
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
    if last.get("callbacks"):
        compact["callbacks"] = {name:len(rows) for name,rows in last["callbacks"].items()}
    if last.get("deferred"):
        compact["deferred"] = [d["status"] for d in last["deferred"][:30]]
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
    if isinstance(field,dict):
        calls=frame.get("calls")
        if not isinstance(calls,list) or not all(isinstance(row,dict) and
                isinstance(row.get("module"),str) and isinstance(row.get("name"),str) for row in calls):
            raise ev.Unavailable("模擬関数の呼び出し記録を確認できません。")
        return sum(row["module"]==field["module"] and row["name"]==field["name"] for row in calls)
    path=field.split(".")
    require(path[0] in OBSERVE and len(path)<=(12 if path[0]=="callbacks" else 5),
            "観測する項目を確認してください。")
    value=frame
    for k in path:
        if isinstance(value,list) and k=="length":
            value=len(value)
        elif isinstance(value,list) and k.isdecimal() and int(k)<len(value):
            value=value[int(k)]
        elif isinstance(value,dict) and k in value:value=value[k]
        else:raise ev.Unavailable("指定した項目を観測できません。")
    return value


def _logged(rows):
    """Warnings and errors, written the way the script has to state them.

    The actual text comes from the reviewed code, and the stated one from the script,
    so neither is trusted to be short, printable, or well formed.
    """
    if not isinstance(rows,list):return ev._line(json.dumps(rows,ensure_ascii=False),160)
    if not rows:return "なし"
    def one(x):
        if isinstance(x,dict) and set(x)=={"level","text"} and all(isinstance(v,str) for v in x.values()):
            return f"{ev._line(x['level'],12)}「{ev._line(x['text'],160)}」"
        return ev._line(json.dumps(x,ensure_ascii=False),80)
    more=f" ほか{len(rows)-3}件" if len(rows)>3 else ""
    return "、".join(map(one,rows[:3]))+more


def _settle(run,tree,ui,scene,side,waits):
    """How far the clock must move after the last step before no one-shot timer is left,
    and the screen at that time.

    A timer can register the next one when it runs, so the time left on the timers seen
    now is not the answer. Replay the same script with the clock moved on and look again,
    a few times at most. None when that does not tell.
    """
    total,frame=0,None
    for _ in range(4):
        once=[w["ms"] for w in waits if not w["every"]]
        if not once:return total,frame
        total+=max(once)
        more=dict(scene,steps=[*scene["steps"],dict(op="tick",ms=total)])
        try:frame=simulate(run,tree,ui,[more],side)["results"][0]["frames"][-1]
        except Problem:return None
        waits=frame.get("waits",[])
    return None


def _after_timers(run,tree,spec,scene,side,last):
    """What the observed value does once the timers left on the last screen have run.

    A declared wait is for an answer that has not come. Where every answer is in and only
    timers are left, the declaration alone would let a screen pass in the middle of a change,
    so the clock is moved here. None when there is nothing to move.
    """
    if not any(not w["every"] for w in last.get("waits",[])):return None
    done=_settle(run,tree,spec["ui"],scene,side,last["waits"])
    if not done:return dict(known=False)
    ms,frame=done
    try:now,after=observe(last,spec["observe"]),observe(frame,spec["observe"])
    except ev.Unavailable:return dict(ms=ms,known=False)
    return dict(ms=ms,same=True) if ev.same(now,after) else dict(ms=ms,same=False,after=after)


def _timing(result):
    """Say so when the verdict was read off a screen that its own timers go on to change."""
    notes=[]
    for k,m in result.get("after_timers",{}).items():
        if m.get("same"):continue
        notes.append(f"{k} 側　"+(f"{m['ms']} ミリ秒進めると観測は {ev._line(json.dumps(m['after'],ensure_ascii=False),70)} に変わります"
                                 if "after" in m else "進めた後の観測は確かめられていません"))
    return "　タイマーが動く前の画面で判定。"+"　".join(notes) if notes else ""


def _waiting(last,settle=None):
    """What the last screen is still waiting for, named by the step that moves it on.

    settle measures how far the clock must move; without it only the next timer is named.
    """
    found=[]
    calls=[(i,q) for i,q in enumerate(last["requests"]) if q["status"]=="pending"]
    for i,q in calls[:3]:
        found.append(f"通信 index {i} {ev._line(q.get('method',''),10)} {ev._line(q.get('url',''),120)}".rstrip())
    if len(calls)>3:found.append(f"通信 ほか{len(calls)-3}件")
    deferred = [(i,q) for i,q in enumerate(last.get("deferred", [])) if q["status"] == "pending"]
    for i,q in deferred[:3]:
        found.append(f"非同期模擬 index {i} {ev._line(q['module'],80)} / {ev._line(q['name'],80)}")
    if len(deferred)>3:found.append(f"非同期模擬 ほか{len(deferred)-3}件")
    places=sum(p["status"]=="pending" for p in last["positions"])
    if places:found.append(f"位置情報 {places}件")
    if last["timers"]:
        waits=last.get("waits",[])
        notes=[]
        if any(not w["every"] for w in waits):
            total=settle(waits) if settle else None
            notes.append(f"tick で {total} ミリ秒進めると無くなります" if total is not None else
                         f"次は {min(w['ms'] for w in waits if not w['every'])} ミリ秒後"
                         +("。無くなるまでの時間は確かめられませんでした" if settle else ""))
        loops=[str(w["every"]) for w in waits if w["every"]]
        if loops:notes.append(f"{'、'.join(loops)} ミリ秒ごとの繰り返しは tick では無くなりません")
        found.append(f"タイマー {last['timers']}件"+(f"（{'。'.join(notes)}）" if notes else ""))
    return "　".join(found)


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
    # A stop names every cause on both sides at once: the log as it was written, and what
    # is still waiting. One cause per run made the reviewer guess the text and the timing.
    noise,idle=[],[]
    pending_mock = False
    for k in order:
        case=spec[k]
        last=result["observations"][k]["frames"][-1]
        actual=[x for x in last["logs"] if x["level"] in ('warn','error')]
        if not ev.same(case.get("logs",[]),actual):
            noise.append(f"{k} 側　実際 {_logged(actual)}　台本 {_logged(case.get('logs',[]))}")
        if not case.get("pending"):
            # The earlier version runs the same script only for comparison, so it is not measured.
            measure=(lambda waits,scene=case["scenario"]:(_settle(run,tree,spec["ui"],scene,side,waits) or [None])[0]) if side=="repo" else None
            pending_mock |= any(x["status"] == "pending" for x in last.get("deferred", []))
            waiting=_waiting(last,measure)
            if waiting:idle.append(f"{k} 側　{waiting}")
    if noise or idle:
        said=[]
        if noise:
            said+=["想定外の警告またはエラーがありました。",*noise,
                   "台本の条件から出て当然のログなら、実際のとおりに level と text を logs に書きます。"
                   "出るはずのないログなら、模擬の値や入力の不足を直します。"]
        if idle:
            kinds = "通信・位置情報・タイマー" + ("・非同期模擬" if pending_mock else "")
            said+=[kinds+"に待機中の処理があります。",*idle,
                   "通信は resolve / reject、位置情報は position、タイマーは tick、非同期模擬は resolveMock / rejectMock で進めてから観測します。"
                   "応答前の画面そのものを調べるときだけ pending に理由を書きます。"]
        return dict(result,state="不成立",reason="　".join(said))
    if side=="repo":
        moved={}
        for k in order:
            last=result["observations"][k]["frames"][-1]
            answered=not any(x["status"]=="pending" for x in [*last["requests"],*last["positions"],*last.get("deferred",[])])
            if spec[k].get("pending") and answered and last["timers"]:
                after=_after_timers(run,tree,spec,spec[k]["scenario"],side,last)
                if after:moved[k]=after
        if moved:result["after_timers"]=moved
    for k in order:
        value=observe(result["observations"][k]["frames"][-1],spec["observe"])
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
    for k in ("problem","control"):
        case=spec[k]
        ev.fields(case,("scenario","expected",*(["failure"] if k=="problem" else [])),("logs","pending"))
        if "pending" in case:ev.clean(case["pending"])
    ui=spec["ui"]
    prob,control=spec['problem'],spec['control']
    validate(ui,[prob["scenario"],control["scenario"]])
    field=spec["observe"]
    if isinstance(field,dict):
        ev.fields(field,("module","name"))
        ev.clean(field["module"],499)
        ev.clean(field["name"],500)
        require(_logged_mock(ui.get("mocks",{}),field["module"],field["name"]),
                "観測する module と name は呼び出しを記録する模擬関数から選んでください。")
    else:ev.clean(field,100)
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
    if proof['comparison']=="以前から" and ev.same(control["expected"],prob["failure"]):
        proof['comparison'],proof['comparison_reason']="比較不可",ev.SAME_AS_CONTROL
    stated={"はい":"以前から","いいえ":"今回から"}.get(item["body"].get("before_answer"))
    if stated and proof["comparison"] not in (stated,"比較不可"):
        return ev.UNKNOWN,"変更前の観測が提出内容と異なります。訂正後に再検証してください。"
    version = new["react"]["actual"]["react"]
    return ev.CONDITIONAL,f"React / React DOM {version} と jsdom の模擬画面で対照と再実行を確認。実機・実通信は未確認。"+_timing(new)
