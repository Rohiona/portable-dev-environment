"use strict"

const assert = require("node:assert/strict")
const { Scope } = require("quickjs-emscripten-core")
const { quickJS } = require("../scripts/engine/probe.cjs")
const browser = require("../scripts/engine/ui-browser.cjs")
const urlBridge = require("../scripts/engine/ui-url.cjs")

// Use the same JS engine as the UI runner, with only a JSON URL bridge.
// Both the guest program and the initial data below are synthetic fixtures.
function scenario(qjs, initial, test) {
  return Scope.withScope((scope) => {
    const vm = scope.manage(qjs.newContext())
    const wire = scope.manage(vm.newFunction("wire", (name, arg) =>
      vm.newString(JSON.stringify(urlBridge(vm.getString(name), JSON.parse(vm.getString(arg)))))))
    vm.setProp(vm.global, "wire", wire)
    const result = scope.manage(vm.unwrapResult(vm.evalCode(`
      (async (send) => {
        delete globalThis.wire
        const bridge = (name, arg) => JSON.parse(send(name, JSON.stringify(arg)))
        const control = (${browser})(bridge, ${JSON.stringify(initial)})
        return JSON.stringify(await (${test})(control))
      })(wire)`)))
    vm.unwrapResult(vm.runtime.executePendingJobs(256))
    const state = vm.getPromiseState(result)
    assert.notEqual(state.type, "pending")
    return JSON.parse(vm.getString(scope.manage(vm.unwrapResult(state))))
  })
}

async function main() {
  const qjs = await quickJS()
  const run = scenario.bind(null, qjs)
  const out = run({ url: "/a/b?x=1#top" }, (c) => {
    const events = []
    const record = (e) => events.push([e.type, location.pathname, e.state, e.target === window])
    window.addEventListener("popstate", record)
    window.addEventListener("popstate", record)
    history.replaceState({ id: 1 }, "", "?y=2")
    const selected = { id: 2 }
    history.pushState(selected, "", "../c")
    selected.id = 99
    c.move("/last")
    history.back()
    history.back()
    const start = c.snapshot().url
    history.forward()
    removeEventListener("popstate", record)
    c.move("/more")
    const canForward = c.go(1)
    c.move("/final#z", true)
    const { length, state } = history
    location.search = "?z=3"
    return { events, start, canForward, length, state, url: c.snapshot().url,
      href: location.href, win: window === globalThis }
  })
  assert.deepEqual(out, {
    events: [["popstate", "/c", { id: 2 }, true], ["popstate", "/a/b", { id: 1 }, true],
      ["popstate", "/c", { id: 2 }, true]],
    start: "/a/b?y=2", canForward: false, length: 3, state: null,
    url: "/final?z=3#z", href: "https://example.invalid/final?z=3#z", win: true,
  })

  assert.deepEqual(run({}, () => {
    let invalid = false
    try { new URL("relative") } catch { invalid = true }
    const u = new URL("/p?a=1&a=2&b=3", location.href)
    const p = u.searchParams
    p.delete("a", "1")
    p.set("b", "one two")
    p.append("a", "+")
    p.sort()
    const href = u.href
    const all = p.getAll("a")
    u.search = "other=%23"
    return [invalid, href, all, [...p], p === u.searchParams,
      String(new URLSearchParams({ n: 1 })), String(new URLSearchParams([["x", "a/b"]]))]
  }), [true, "https://example.invalid/p?a=2&a=%2B&b=one+two", ["2", "+"], [["other", "#"]], true,
    "n=1", "x=a%2Fb"])

  assert.deepEqual(run({}, (c) => {
    sessionStorage.setItem("item", 2)
    localStorage.item = 3
    alert(sessionStorage.item)
    addEventListener("save", (e) => { alert(e.detail); e.preventDefault() }, { once: true })
    const events = [1, 2].map((detail) => dispatchEvent(new CustomEvent("save", { detail, cancelable: true })))
    const alerts = c.snapshot().alerts
    c.clearAlerts()
    sessionStorage.removeItem("item")
    return [alerts, events, c.snapshot().alerts, sessionStorage.getItem("item"), localStorage.getItem("item")]
  }), [["2", "1"], [false, true], [], null, "3"])
  assert.equal(run({}, () => localStorage.length), 0)

  const network = run({ url: "/items/list" }, async (c) => {
    const controller = new AbortController()
    const pending = fetch("a?q=1#omit", { signal: controller.signal, headers: { "X-Test": "omit" } }).catch(e => e.name)
    const second = fetch("/b", { method: "post", body: "omit" })
    const third = c.request("/c", {}, "json")
    const failed = fetch("/d").catch((e) => e.name)
    const before = c.snapshot()
    c.settle(2, true, { id: 4 })
    c.settle(1, true, { message: "missing" }, 404)
    c.settle(3, false)
    controller.abort()
    const duplicate = c.settle(0, true, {})
    const response = await second
    return [before.requests.map(r => r.status), c.snapshot().requests, duplicate, await pending, await third,
      await failed, response.ok, response.status, await response.json(), response.bodyUsed]
  })
  assert.deepEqual(network, [
    ["pending", "pending", "pending", "pending"], [
      { url: "/items/a?q=1", method: "GET", headers: ["x-test"], status: "abort" },
      { url: "/b", method: "POST", headers: [], status: "fail", httpStatus: 404 },
      { url: "/c", method: "GET", headers: [], status: "ok", httpStatus: 200 },
      { url: "/d", method: "GET", headers: [], status: "fail" },
    ], false, "AbortError", { id: 4 }, "TypeError", false, 404, { message: "missing" }, true,
  ])

  const mocks = run({}, async (c) => {
    const empty = c.snapshot().deferred
    const response = fetch("/items")
    const first = c.defer("api", "load", { omit: true })
    const second = c.defer("api", "load").catch(e => [e instanceof Error, e.message])
    const third = c.defer("other", "save").catch(e => e.message)
    const before = c.snapshot().deferred
    const settled = [c.settleMock(3, true), c.settleMock(1, false, "offline"), c.settleMock(1, true)]
    const failure = await second
    const during = c.snapshot()
    c.settleMock(0, true, { ids: [1, 2] })
    c.settleMock(2, false)
    c.settle(0, true, "network")
    return [empty, first instanceof Promise, before, settled, failure, during.requests[0].status,
      during.deferred.map(r => r.status), await first, await third, await (await response).json(), c.snapshot().deferred]
  })
  const load = status => ({ module: "api", name: "load", status })
  const save = status => ({ module: "other", name: "save", status })
  assert.deepEqual(mocks, [
    [], true, [load("pending"), load("pending"), save("pending")], [false, true, false],
    [true, "offline"], "pending", ["pending", "rejected", "pending"], { ids: [1, 2] }, "", "network",
    [load("resolved"), load("rejected"), save("rejected")],
  ])

  assert.deepEqual(run({}, async (c) => {
    for (let i = 0; i < 256; i++) c.defer("api", "load")
    c.settleMock(0, true, null)
    const overflow = await c.defer("api", "load").catch(e => e.name)
    const { deferred, unsupported } = c.snapshot()
    return [overflow, unsupported, deferred.length, c.settleMock(255, true), c.settleMock(256, true)]
  }), ["Error", ["deferred mock limit"], 256, true, false])

  assert.equal(run({}, () => "IntersectionObserver" in window), false)
  assert.deepEqual(run({ intersection: "idle" }, async (c) => {
    let calls = 0
    const observer = new IntersectionObserver(() => { calls++ })
    const target = {}
    observer.observe(target)
    c.tick(1000)
    await Promise.resolve()
    observer.unobserve(target)
    observer.disconnect()
    return [calls, observer.takeRecords(), c.snapshot().timers]
  }), [0, [], 0])

  const geo = run({ url: "/map?zoom=2", permission: "granted", position: "pending" }, async (c) => {
    const state = await navigator.permissions.query({ name: "geolocation" })
    const values = []
    const request = (ms) => navigator.geolocation.getCurrentPosition(
      p => values.push(p.coords.latitude), e => values.push(e.code), { timeout: ms })
    request(5)
    c.move("/detail#info")
    request(10)
    const before = c.snapshot().positions
    c.move("/next")
    c.tick(5)
    c.position({ latitude: 42, longitude: 10 })
    c.tick(5)
    await Promise.resolve()
    return [state.state, values, before, c.snapshot().positions, c.snapshot().permissions]
  })
  const report = (path, status) => ({ path, state: "granted", status })
  assert.deepEqual(geo, ["granted", [3, 42], [report("/map", "pending"), report("/detail", "pending")],
    [report("/map", "fail"), report("/detail", "ok")], [{ name: "geolocation", state: "granted" }]])
  for (const [permission, expected] of [["denied", 1], ["prompt", 2]]) {
    assert.equal(run({ permission, position: null }, () => new Promise((resolve) => {
      navigator.geolocation.getCurrentPosition(() => resolve("unexpected"), (error) => resolve(error.code))
    })), expected)
  }

  assert.deepEqual(run({}, (c) => {
    const start = Date.now()
    const calls = []
    const interval = setInterval(() => {
      calls.push(Date.now() - start)
      if (calls.length === 2) clearInterval(interval)
    }, 5)
    setTimeout((v) => { calls.push(v); setTimeout(() => calls.push(performance.now()), 1) }, 10, "x")
    clearTimeout(setTimeout(() => calls.push("cancelled"), 10))
    requestAnimationFrame((t) => calls.push(t))
    c.tick(9)
    const first = [...calls]
    c.tick(10)
    return [first, calls, new Date().getTime() - start, c.snapshot().timers]
  }), [[5], [5, 10, "x", 11, 16], 19, 0])
  // A waiting timer reports how long it still has, soonest first, and whether it repeats.
  assert.deepEqual(run({}, (c) => {
    setTimeout(() => {}, 300)
    setInterval(() => {}, 50)
    c.tick(20)
    const { timers, waits } = c.snapshot()
    return [timers, waits]
  }), [2, [{ ms: 30, every: 50 }, { ms: 280, every: 0 }]])
  assert.deepEqual(run({}, (c) => {
    try { history.pushState(null, "", "//other.invalid/") } catch {}
    try { setTimeout("alert(1)", 0) } catch {}
    try { location.reload() } catch {}
    c.tick(1)
    const { unsupported, alerts, url } = c.snapshot()
    return [unsupported, alerts, url]
  }), [["external navigation", "timer script", "reload"], [], "/"])
  console.log("OK")
}

main().catch((err) => { console.error(err); process.exitCode = 1 })
