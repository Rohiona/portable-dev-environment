"use strict"

// This function is compiled inside a new QuickJS context. Only URL parsing
// crosses the JSON bridge. No timers, storage, or requests reach the host.
module.exports = function browser(bridge, initial) {
  "use strict"
  const win = globalThis
  const origin = "https://example.invalid"
  const unsupported = new Set(), alerts = [], requests = [], permissions = [], positions = []
  function unavailable(api) {
    unsupported.add(api)
    throw new Error("Unsupported browser operation: " + api)
  }

  // Advance the clock only on a script step. Reentrant timers run in deadline
  // order with registration order as tie-breaker. Bound self-rescheduling loops.
  const RealDate = Date, epoch = RealDate.UTC(2000, 0, 1)
  let now = 0, serial = 0
  function Clock(...args) {
    if (!new.target) return new RealDate(epoch + now).toString()
    return Reflect.construct(RealDate, args.length ? args : [epoch + now], new.target)
  }
  Clock.prototype = RealDate.prototype
  Clock.prototype.constructor = Clock
  Clock.now = () => epoch + now
  Clock.UTC = RealDate.UTC
  Clock.parse = RealDate.parse
  const timers = new Map()
  function schedule(repeat, fn, delay, ...args) {
    if (typeof fn !== "function") unavailable("timer script")
    const ms = Math.max(repeat ? 1 : 0, Number(delay) | 0)
    timers.set(++serial, { due: now + ms, repeat: repeat ? ms : 0, fn, args })
    return serial
  }
  function cancel(id) { timers.delete(Number(id)) }
  function tick(ms) {
    if (!Number.isSafeInteger(ms) || ms < 0 || !Number.isSafeInteger(now + ms)) unavailable("time")
    const end = now + ms
    for (let n = 0; ; n++) {
      let id, next
      for (const [key, task] of timers) {
        if (task.due <= end && (!next || task.due < next.due)) {
          id = key
          next = task
        }
      }
      if (!next) break
      if (n >= 1000) unavailable("timer limit")
      now = next.due
      if (next.repeat) next.due += next.repeat
      else timers.delete(id)
      next.fn.apply(win, next.args)
    }
    now = end
  }
  const microtask = (fn) => { Promise.resolve().then(fn) }

  class Event {
    constructor(type, options = {}) {
      this.type = String(type)
      this.bubbles = !!options.bubbles
      this.cancelable = !!options.cancelable
      this.timeStamp = now
      this.defaultPrevented = false
      this.cancelBubble = false
      this.target = this.currentTarget = null
    }
    preventDefault() { if (this.cancelable) this.defaultPrevented = true }
    stopPropagation() { this.cancelBubble = true }
    stopImmediatePropagation() { this.stopPropagation(); this.stopped = true }
  }
  class PopStateEvent extends Event {
    constructor(type, init = {}) { super(type, init); this.state = init.state ?? null }
  }
  class CustomEvent extends Event {
    constructor(type, init = {}) { super(type, init); this.detail = init.detail ?? null }
  }
  function events(target) {
    const listeners = new Set()
    const capture = (opts) => typeof opts === "boolean" ? opts : !!opts?.capture
    function find(type, listener, opts) {
      for (const l of listeners)
        if (l.type === type && l.listener === listener && l.capture === capture(opts)) return l
    }
    return Object.assign(target, {
      addEventListener(type, listener, opts) {
        if (!listener || opts?.signal?.aborted || find(type, listener, opts)) return
        const l = { type, listener, capture: capture(opts), once: opts?.once }
        listeners.add(l)
        opts?.signal?.addEventListener("abort", () => listeners.delete(l), { once: true })
      },
      removeEventListener(type, listener, opts) { listeners.delete(find(type, listener, opts)) },
      dispatchEvent(e) {
        e.target ??= target
        e.currentTarget = target
        try {
          for (const l of [...listeners]) {
            if (e.stopped || e.type !== l.type || !listeners.has(l)) continue
            if (l.once) listeners.delete(l)
            if (typeof l.listener === "function") l.listener.call(target, e)
            else l.listener.handleEvent(e)
          }
          if (!e.stopped && typeof target["on" + e.type] === "function") target["on" + e.type](e)
          return !e.defaultPrevented
        } finally {
          e.currentTarget = null
        }
      },
    })
  }

  function parse(input, base, set) {
    const arg = { input: String(input) }
    if (base !== undefined) arg.base = String(base)
    if (set) arg.set = set
    const url = bridge("url", arg)
    if (!url) throw new TypeError("Invalid URL")
    return url
  }
  const reset = Symbol(), changed = Symbol()
  class URLSearchParams {
    #data
    constructor(input = "") {
      if (input == null) input = ""
      if (typeof input === "object") {
        input = Array.from(input[Symbol.iterator] ? input : Object.entries(input), (pair) => Array.from(pair, String))
      } else input = String(input)
      this[reset](input)
    }
    [reset](input) {
      this.#data = bridge("params", { input, op: "read", args: [] })
      if (!this.#data) throw new TypeError("Invalid URLSearchParams")
    }
    #update(op, args) {
      this.#data = bridge("params", { input: this.#data.entries, op, args: args.map(String) })
      this[changed]?.(this.#data.text)
    }
    get size() { return this.#data.entries.length }
    get(key) { return this.getAll(key)[0] ?? null }
    getAll(key) { return this.#data.entries.filter(([k]) => k === String(key)).map(([, v]) => v) }
    has(key, value) {
      return value === undefined ? this.get(key) !== null : this.getAll(key).includes(String(value))
    }
    append(k, v) { this.#update("append", [k, v]) }
    set(k, v) { this.#update("set", [k, v]) }
    delete(k, v) { this.#update("delete", v === undefined ? [k] : [k, v]) }
    sort() { this.#update("sort", []) }
    *entries() { for (let i = 0; i < this.size; i++) yield [...this.#data.entries[i]] }
    *keys() { for (const [k] of this) yield k }
    *values() { for (const [, v] of this) yield v }
    [Symbol.iterator]() { return this.entries() }
    forEach(fn, self) { for (const [k, v] of this) fn.call(self, v, k, this) }
    toString() { return this.#data.text }
  }
  function fields(obj, read, write) {
    for (const field of ["href", "origin", "protocol", "username", "password", "host", "hostname",
      "port", "pathname", "search", "hash"]) {
      Object.defineProperty(obj, field, {
        enumerable: true, get: () => read()[field],
        set: field === "origin" ? undefined : (value) => write(field, String(value)),
      })
    }
  }
  class URL {
    constructor(input, base) {
      let data = parse(input, base)
      const params = new URLSearchParams(data.search)
      params[changed] = (value) => { data = parse(data.href, undefined, ["search", value]) }
      Object.defineProperty(this, "searchParams", { get: () => params })
      fields(this, () => data, (field, value) => {
        data = parse(data.href, undefined, [field, value])
        if (field === "search" || field === "href") params[reset](data.search)
      })
    }
    toString() { return this.href }
    toJSON() { return this.href }
  }

  const stack = []
  let index = -1
  const current = () => stack[index].url
  const path = (url) => url.pathname + url.search + url.hash
  // History stores a copy. Only plain records and arrays are supported.
  function cloneState(value, seen = new Map()) {
    if (typeof value === "function" || typeof value === "symbol") unavailable("history state")
    if (value == null || typeof value !== "object") return value
    if (seen.has(value)) return seen.get(value)
    const array = Array.isArray(value)
    if (!array && ![null, Object.prototype].includes(Object.getPrototypeOf(value))) unavailable("history state")
    const copy = array ? new Array(value.length) : {}
    seen.set(value, copy)
    for (const key of Object.keys(value)) {
      Object.defineProperty(copy, key, {
        value: cloneState(value[key], seen), enumerable: true, writable: true, configurable: true,
      })
    }
    return copy
  }
  function move(input, replace = false, state = null) {
    const url = parse(input, index < 0 ? origin : current().href)
    if (url.protocol !== "https:" || url.origin !== origin || url.username || url.password)
      unavailable("external navigation")
    state = cloneState(state)
    if (replace) stack[index] = { url, state }
    else stack.splice(++index, stack.length, { url, state })
  }
  move(initial.url ?? "/")
  function go(delta = 0) {
    const step = Number(delta) | 0
    if (!step) unavailable("reload")
    if (!stack[index + step]) return false
    const previous = current()
    index += step
    win.dispatchEvent(new PopStateEvent("popstate", { state: stack[index].state }))
    if (previous.hash !== current().hash && previous.pathname + previous.search === current().pathname + current().search)
      win.dispatchEvent(Object.assign(new Event("hashchange"), { oldURL: previous.href, newURL: current().href }))
    return true
  }
  const location = {
    assign(input) { move(input) },
    replace(input) { move(input, true) },
    reload() { unavailable("reload") },
    toString() { return current().href },
  }
  fields(location, current, (key, value) => {
    if (key === "href") return move(value)
    const old = current(), next = parse(old.href, undefined, [key, value])
    if (old.href === next.href) return
    move(next.href)
    if (key === "hash")
      win.dispatchEvent(Object.assign(new Event("hashchange"), { oldURL: old.href, newURL: next.href }))
  })
  const history = {
    get length() { return stack.length },
    get state() { return stack[index].state },
    back() { go(-1) },
    forward() { go(1) },
    go(delta) { go(delta) },
    pushState(state, title, url) { move(url ?? current().href, false, state) },
    replaceState(state, title, url) { move(url ?? current().href, true, state) },
  }

  function storage() {
    const map = new Map()
    const api = {
      get length() { return map.size },
      key(i) { return [...map.keys()][Number(i) >>> 0] ?? null },
      getItem(k) { return map.get(String(k)) ?? null },
      setItem(k, v) { map.set(String(k), String(v)) },
      removeItem(k) { map.delete(String(k)) },
      clear() { map.clear() },
    }
    return new Proxy(Object.create(api), {
      get(obj, k) { return k in obj ? obj[k] : map.get(k) },
      set(obj, k, v) { api.setItem(k, v); return true },
      has(obj, k) { return map.has(k) || k in obj },
      deleteProperty(obj, k) { map.delete(k); return true },
      ownKeys() { return [...map.keys()] },
      getOwnPropertyDescriptor(obj, k) {
        if (map.has(k)) return { configurable: true, enumerable: true, writable: true, value: map.get(k) }
      },
    })
  }

  class AbortSignal {
    constructor() { events(this); this.aborted = false }
    throwIfAborted() { if (this.aborted) throw this.reason }
  }
  class AbortController {
    constructor() { this.signal = new AbortSignal() }
    abort(reason) {
      if (this.signal.aborted) return
      this.signal.aborted = true
      this.signal.reason = reason === undefined ? Object.assign(new Error("Aborted"), { name: "AbortError" }) : reason
      this.signal.dispatchEvent(new Event("abort"))
    }
  }

  // Requests are tied to their creation indices, even after settling or
  // aborting. Only record header names. Payloads never enter the snapshot.
  const pending = new Map()
  function request(input, options = {}, mode = "json") {
    return new Promise((resolve, reject) => {
      const url = parse(input?.url ?? input, current().href)
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password)
        unavailable("request URL")
      // Fragments are client-side only, even for a synthetic request.
      const href = url.href.split("#")[0]
      const method = String(options.method ?? input?.method ?? "GET").toUpperCase()
      const signal = options.signal ?? input?.signal
      const raw = options.headers ?? input?.headers ?? {}
      const pairs = raw[Symbol.iterator] ? raw : Object.entries(raw)
      const headers = [...new Set(Array.from(pairs, ([k]) => String(k).toLowerCase()))].sort()
      const entry = { url: url.origin === origin ? url.pathname + url.search : href, method, headers, status: "pending" }
      const id = requests.push(entry) - 1
      function abort() {
        if (!pending.delete(id)) return
        entry.status = "abort"
        reject(signal.reason)
      }
      pending.set(id, (success, value, httpStatus) => {
        pending.delete(id)
        signal?.removeEventListener("abort", abort)
        const ok = success && httpStatus >= 200 && httpStatus < 300
        entry.status = ok ? "ok" : "fail"
        if (!success) return reject(new TypeError("Failed to fetch"))
        entry.httpStatus = httpStatus
        if (mode === "json") return ok ? resolve(value) : reject(new Error("HTTP " + httpStatus))
        let used = false
        const read = () => {
          signal?.throwIfAborted()
          if (used) throw new TypeError("Body already read")
          used = true
          return method === "HEAD" || [204, 205, 304].includes(httpStatus) ? "" : JSON.stringify(value)
        }
        resolve({
          ok, status: httpStatus, url: href, get bodyUsed() { return used },
          async json() { return JSON.parse(read()) },
          async text() { return read() },
        })
      })
      if (signal?.aborted) abort()
      else signal?.addEventListener("abort", abort, { once: true })
    })
  }
  function settle(id, success, value, httpStatus = 200) {
    if (!pending.has(id)) return false
    pending.get(id)(success, value, httpStatus)
    return true
  }

  // Function mocks have their own creation indices. Retain only the label and
  // status after settlement, never the arguments or the result.
  const deferred = [], pendingMocks = new Map()
  function defer(module, name) {
    return new Promise((resolve, reject) => {
      if (deferred.length >= 256) unavailable("deferred mock limit")
      const id = deferred.push({ module, name, status: "pending" }) - 1
      pendingMocks.set(id, { resolve, reject })
    })
  }
  function settleMock(id, success, value) {
    const task = pendingMocks.get(id)
    if (!task) return false
    pendingMocks.delete(id)
    deferred[id].status = success ? "resolved" : "rejected"
    if (success) task.resolve(value)
    else task.reject(new Error(typeof value === "string" ? value : undefined))
    return true
  }

  const permission = initial.permission ?? "prompt", waiting = new Set()
  let point = initial.position ?? null
  function position(value) {
    point = value
    if (value !== "pending") for (const report of [...waiting]) report(value)
  }
  const navigator = {
    permissions: {
      async query({ name }) {
        if (name !== "geolocation") unavailable("permission")
        permissions.push({ name, state: permission })
        return events({ name, state: permission, onchange: null })
      },
    },
    geolocation: {
      getCurrentPosition(success, failure, options = {}) {
        const record = { status: "pending", path: current().pathname, state: permission }
        positions.push(record)
        let timer
        function report(value, code = permission === "denied" ? 1 : 2) {
          waiting.delete(report)
          if (timer) cancel(timer)
          record.status = value ? "ok" : "fail"
          const timestamp = Clock.now()
          microtask(() => {
            if (value) {
              const { latitude, longitude } = value
              success({ coords: { latitude, longitude, accuracy: 0 }, timestamp })
            } else failure?.({ code, message: ["", "Permission denied", "Position unavailable", "Timeout"][code],
              PERMISSION_DENIED: 1, POSITION_UNAVAILABLE: 2, TIMEOUT: 3 })
          })
        }
        if (permission === "denied") report(null)
        else if (point !== "pending") report(point)
        else {
          waiting.add(report)
          if (Number.isFinite(options.timeout)) timer = schedule(false, () => report(null, 3), options.timeout)
        }
      },
      watchPosition() { unavailable("watchPosition") },
    },
  }

  events(win)
  // Opt in only for scenarios that do not depend on element visibility.
  if (initial.intersection === "idle") {
    win.IntersectionObserver = class IntersectionObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
      takeRecords() { return [] }
    }
  }
  Object.assign(win, {
    window: win, self: win, history, navigator, URL, URLSearchParams, Event, PopStateEvent, CustomEvent,
    sessionStorage: storage(), localStorage: storage(), AbortController, AbortSignal,
    alert(value = "") { alerts.push(String(value)) },
    fetch(input, options) { return request(input, options, "fetch") },
    Date: Clock, performance: { now: () => now, timeOrigin: epoch }, queueMicrotask: microtask,
    setTimeout: schedule.bind(null, false), clearTimeout: cancel,
    setInterval: schedule.bind(null, true), clearInterval: cancel,
    requestAnimationFrame(fn) { return schedule(false, () => fn(now), 16) },
    cancelAnimationFrame: cancel,
  })
  Object.defineProperty(win, "location", { get: () => location, set: (value) => move(value) })
  function snapshot() {
    // How long each waiting timer still has, soonest first. A check that stops on a
    // waiting timer can then say how far the script must advance the clock.
    const waits = [...timers.values()].map((t) => ({ ms: t.due - now, every: t.repeat }))
      .sort((a, b) => a.ms - b.ms).slice(0, 8)
    return {
      url: path(current()), alerts: [...alerts], requests: requests.map((r) => ({ ...r, headers: [...r.headers] })),
      deferred: deferred.map((r) => ({ ...r })),
      positions: positions.map((r) => ({ ...r })), permissions: permissions.map((r) => ({ ...r })),
      now, timers: timers.size, waits, unsupported: [...unsupported],
    }
  }
  return { move, go, position, tick, request, settle, defer, settleMock, clearAlerts() { alerts.length = 0 }, snapshot }
}
