"""Exercise the public preparation, answer and listing interfaces on local fixtures."""
import json
from pathlib import Path
import tempfile
import unittest

import test_cli as cli


class ReviewObservations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="review-context-")
        self.addCleanup(temp.cleanup)
        cli.REPO = Path(temp.name) / "repo"
        cli.RUNS = Path(temp.name) / "runs"
        cli.REPO.mkdir()
        cli.git("init", "-q")
        cli.git("config", "user.name", "Local fixture")
        cli.git("config", "user.email", "offline@example.invalid")

    def put(self, path, body):
        file = cli.REPO / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(body)

    def commit(self, message):
        cli.git("add", "--all")
        cli.git("commit", "-qm", message)

    def dictionaries(self, second=None):
        for lang, label in [("de", "Zurück"), ("en", "Back")]:
            text = {"list": {"back": label}}
            if second:
                text["detail"] = {"back": second if lang == "en" else label}
            self.put(f"labels/{lang}/nav.json", json.dumps(text, indent=2))

    def start(self):
        key = cli.start_again()
        plan = json.loads((cli.RUNS / key / "input/plan.json").read_text())
        self.assertFalse(plan["warnings"])
        return key, plan["questions"]

    def test_changed_paths_reach_the_final_list_once(self):
        self.put("src/limits.ts", "export const base = 3\n")
        self.commit("base")
        self.put("src/limits.ts", """export function zones(rates) {
  const map = {}
  let start = 0
  rates.forEach((id) => {
    map[id] = { bounds: { start, end: rates[id].cap } }
    start = rates[id].cap + 1
  })
  return map
}
export function select(map, value) {
  return Object.values(map).find(({bounds}) => bounds.start <= value && value <= bounds.end)
}
""")
        self.put("src/profile.tsx", """import { useState, useRef, useEffect } from "react"
import { zones, select } from "./limits"
import View from "ui-kit"
export function Profile({ node, source, id }) {
  const ref = useRef(null)
  const [visible, show] = useState(false)
  const [width, resize] = useState(node.current?.offsetWidth ?? 0)
  useEffect(() => {
    resize(node.current.offsetWidth)
    if (/busy/.test(node.current.className)) show(true)
  }, [node])
  const a = zones(source)
  const rate = a[id]
  useEffect(() => { ref.current?.update() }, [rate])
  return <View ref={ref} data={rate} active={visible} size={width} />
}
export function Quote({ source, value }) {
  const ref = useRef(null)
  const rate = select(zones(source), value)
  const last = useRef(rate)
  useEffect(() => {
    if (last.current !== rate) {
      last.current = rate
      ref.current?.update()
    }
  }, [rate])
  return <View ref={ref} data={rate} />
}
""")
        self.commit("consumers")
        key, questions = self.start()
        kinds = {"表示形式", "初回参照", "区間の両端", "区間の隙間", "値の経路", "更新条件"}
        emitted = [q for q in questions if q["kind"] in kinds]
        self.assertCountEqual([q["kind"] for q in emitted], kinds)
        context = cli.send("context", key, "questions")
        for q in emitted:
            self.assertTrue(q["focus"])
            self.assertIn(q["ask"], context)
        checks = [dict(id=f"問い{i}", result="未確認", note="条件ごとの動作を調べる必要があります。")
                  for i in range(1, len(questions) + 1)]
        cli.send("submit", key, stdin=dict(about=cli.about(), checked=["P1"], checks=checks[1:]))
        cli.send("finish", key, result=2)
        cli.send("submit", key, stdin=dict(checks=checks[:1]))
        cli.send("finish", key)
        listed = json.loads(cli.send("list", key, "--json"))
        self.assertEqual([q["fact"] for q in questions], [q["fact"] for q in listed["questions"]])

    def test_operational_questions_and_code_evidence_keep_separate_answers(self):
        self.put("src/model.ts", "export type Config = { key: string }\n")
        self.put("src/control.tsx", "export const AudioView = () => <audio/>\n")
        self.commit("base")
        self.put("src/model.ts", "export type Config = { key: string, allowed?: boolean }\n")
        self.put("src/control.tsx", "export const AudioView = ({silent}) => silent ? <video/> : <audio/>\n")
        self.put("src/form.tsx", """import { Config } from "./model"
import { AudioView } from "./control"
import { useEffect } from "react"
function Settings(data: Config) {
  return <input checked={data.allowed} onChange={update} />
}
function View(data: Config) {
  return <Lookup active={data.allowed} />
}
function Lookup({active}) {
  const start = async () => {
    const out = await fetch("https://lookup.example.invalid/data")
    if (!out.ok) return
    const el = document.querySelector<HTMLInputElement>("[data-field]")
    if (el) el.value = await out.text()
  }
  useEffect(() => {
    if (!active) return
    start()
  }, [active])
  return <AudioView silent={!active}/>
}
""")
        self.commit("new sources")
        key, questions = self.start()
        kinds = {"書込先の要素", "提供範囲", "接続先の運用", "描画の責務"}
        self.assertCountEqual([q["kind"] for q in questions if q["kind"] in kinds], kinds)
        self.assertNotIn("example.invalid", cli.send("context", key, "questions"))
        checks = [dict(id=f"問い{i}", result="未確認", note=q["title"] + "を改めて確認する。")
                  for i, q in enumerate(questions, 1)]
        cli.send("submit", key, stdin=dict(about=cli.about(), checked=["P1"], checks=checks))
        cli.send("finish", key)
        listed = json.loads(cli.send("list", key, "--json"))
        self.assertEqual([q["fact"] for q in questions], [q["fact"] for q in listed["questions"]])

    def test_json_without_typescript_and_unchanged_data(self):
        self.dictionaries()
        self.commit("base")
        self.dictionaries("Return")
        self.commit("extra screen")
        _, questions = self.start()
        self.assertEqual([q["kind"] for q in questions], ["訳語"])
        self.dictionaries("Back")
        self.commit("consistent wording")
        self.assertEqual(self.start()[1], [])

    def test_questions_reach_reviewer_and_require_an_answer(self):
        field = """export function Search({hint, ident, current, enabled, label, query}) {
  return <label className="field">{label}
    <input name={ident} id={ident} value={current} disabled={!enabled} title={query} />
  </label>
}
"""
        self.dictionaries()
        self.put("src/view.tsx", field)
        self.put("src/summary.tsx", field.replace("Search", "Summary"))
        self.put("src/filler.ts", "export const days = [1, 3, 5]\n")
        self.commit("base")
        self.dictionaries("Return")
        self.put("src/view.tsx", field.replace("name={ident}", "name={ident} placeholder={hint}"))
        self.put("src/settings.tsx", """import Field from "./control"
export function Settings({data, save, busy}) {
  return <>
    <Field value={data.name} onChange={save} disabled={busy}/>
    <Field value={data.type} onChange={save} disabled={busy}/>
    <Field value={data.size} onChange={save}/>
  </>
}
""")
        self.put("src/download.ts", """export async function download(url: string) {
  const reply = await fetch(url)
  return await reply.json()
}
""")
        self.commit("change")
        key, questions = self.start()
        self.assertCountEqual([q["kind"] for q in questions], ["HTTP応答", "入力属性", "設定欄", "訳語"])
        brief = cli.send("brief", key)
        focus = cli.send("focus", key, "P1")
        context = cli.send("context", key, "questions")
        checks = []
        for i, q in enumerate(questions, 1):
            for view in [brief, focus, context]:
                self.assertIn(q["fact"], view)
            self.assertTrue(q["focus"])
            checks.append(dict(id=f"問い{i}", result="未確認", note="要件を確認する必要があります。"))
        cli.send("submit", key, stdin=dict(about=cli.about(), checked=["P1"], checks=checks[:-1]))
        cli.send("finish", key, result=2)
        cli.send("submit", key, stdin=dict(checks=checks[-1:]))
        cli.send("finish", key)
        listed = json.loads(cli.send("list", key, "--json"))
        self.assertEqual([q["fact"] for q in listed["questions"]], [q["fact"] for q in questions])


if __name__ == "__main__":
    unittest.main(verbosity=2)
