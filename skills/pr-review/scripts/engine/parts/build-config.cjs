"use strict"

// Interpret a small, literal subset of build options. Never evaluate repository
// modules, shell commands, or even a regular expression from the snapshot.
const path = require("node:path")
const ts = require("typescript")
const line = (n) => n.getSourceFile().getLineAndCharacterOfPosition(n.getStart()).line + 1

function walk(n, visit) {
  visit(n)
  ts.forEachChild(n, (child) => walk(child, visit))
}

function buildOptions(source, cwd, warn) {
  const constants = new Map()
  walk(source, (n) => {
    if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.parent.flags & ts.NodeFlags.Const)
      constants.set(n.name.text, constants.has(n.name.text) ? null : n.initializer)
  })
  function value(n, depth = 0) {
    if (!n || depth > 10) return
    if (ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isSatisfiesExpression(n))
      return value(n.expression, depth + 1)
    if (ts.isIdentifier(n) && constants.has(n.text)) return value(constants.get(n.text), depth + 1)
    return n
  }
  function field(obj, key) {
    const f = obj?.properties?.find((p) => p.name?.text === key)
    return f && value(f.initializer || f.name)
  }

  // Use an impossible filename character to track the single captured suffix.
  const suffix = "\0"
  function literal(expr, capture, depth = 0) {
    const n = value(expr)
    if (!n || depth > 12) return
    const sub = (e) => literal(e, capture, depth + 1)
    if (ts.isStringLiteralLike(n) && !n.text.includes(suffix)) return n.text
    if (ts.isIdentifier(n) && n.text === "__dirname") return path.dirname(source.fileName)
    if (ts.isIdentifier(n) && n.text === "__filename") return source.fileName
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      const left = sub(n.left), right = sub(n.right)
      if (left != null && right != null) return left + right
    }
    if (ts.isTemplateExpression(n)) {
      let text = n.head.text
      for (const span of n.templateSpans) {
        const part = sub(span.expression)
        if (part == null) return
        text += part + span.literal.text
      }
      return text
    }
    if (!ts.isCallExpression(n)) return
    const callee = n.expression.getText()
    if (n.arguments.length === 1) {
      const arg = value(n.arguments[0])
      if (["url.fileURLToPath", "fileURLToPath"].includes(callee) && arg?.getText() === "import.meta.url")
        return source.fileName
      if (["path.dirname", "dirname"].includes(callee) && sub(arg) === source.fileName)
        return path.dirname(source.fileName)
    }
    if (capture && ["slice", "substring"].some((k) => callee === capture.arg + ".path." + k)
        && n.arguments.length === 1 && n.arguments[0].getText() === String(capture.prefix.length))
      return suffix
    if (!["path.join", "path.resolve", "join", "resolve"].includes(callee)) return
    const parts = n.arguments.map(sub)
    if (parts.every((p) => p != null))
      return callee.endsWith("join") ? path.join(...parts) : path.resolve(cwd, ...parts)
  }
  function rule(call) {
    const [options, handler] = call.arguments.map((a) => value(a))
    const filter = field(options, "filter")?.getText()
    const prefix = /^\/\^([@#$a-zA-Z0-9_-]+)\\\/\/$/.exec(filter)?.[1]
    const arg = handler?.parameters?.[0]?.name
    if (!prefix || field(options, "namespace") || !arg || !ts.isIdentifier(arg)) return
    let result = handler.body
    if (result && ts.isBlock(result)) {
      const stmts = result.statements
      if (!stmts.length || !stmts.slice(0, -1).every(ts.isVariableStatement)
          || !ts.isReturnStatement(stmts.at(-1))) return
      result = stmts.at(-1).expression
    }
    const obj = value(result)
    if (obj?.properties?.length !== 1) return
    const pattern = literal(field(obj, "path"), { arg: arg.text, prefix: prefix + "/" })
    if (!pattern || !path.isAbsolute(pattern)) return
    const [base, ext, more] = pattern.split(suffix)
    if (more === undefined && base.endsWith("/") && /^\.[cm]?[tj]sx?$/.test(ext))
      return { prefix: prefix + "/", base, ext, line: line(call) }
  }
  function plugins(obj) {
    const list = field(obj, "plugins")
    if (!list) return []
    const rules = []
    if (!list.elements) warn(line(list), "plugins が動的")
    for (const expr of list.elements || []) {
      const plugin = value(expr)
      if (!plugin || !ts.isObjectLiteralExpression(plugin)) {
        warn(line(expr), "外部または動的なプラグイン")
        continue
      }
      walk(plugin, (n) => {
        if (!ts.isCallExpression(n) || n.expression.name?.text !== "onResolve") return
        // A conditional or nested callback may never register its handler.
        const setup = plugin.properties.find((p) => p.name?.text === "setup")
        const body = (setup?.initializer || setup)?.body
        const direct = body === n || (ts.isExpressionStatement(n.parent) && n.parent.parent === body)
        const parsed = direct && rule(n)
        if (parsed) rules.push(parsed)
        else warn(line(n), "onResolve の条件または返却値が未対応")
      })
    }
    return rules
  }

  const entries = []
  walk(source, (obj) => {
    if (!ts.isObjectLiteralExpression(obj)) return
    const fieldNode = obj.properties.find((p) => p.name?.text === "entryPoints")
    if (!fieldNode) return
    const input = field(obj, "entryPoints"), rules = plugins(obj)
    const items = input?.elements || input?.properties?.map((p) => p.initializer || p.name)
    const dir = field(obj, "absWorkingDir")
    const base = dir ? literal(dir) : cwd
    if (!items || !base || !path.isAbsolute(base)) {
      warn(line(fieldNode), "entryPoints または作業ディレクトリが動的")
      return
    }
    if (obj.properties.some(ts.isSpreadAssignment)) warn(line(obj), "展開された設定は未確認")
    for (const expr of items) {
      const entry = literal(field(value(expr), "in") || expr)
      if (entry && !/[*?\x00-\x1f\\]/.test(entry))
        entries.push({ target: path.resolve(base, entry), line: line(expr), rules })
      else warn(line(fieldNode), "動的な入口または glob")
    }
  })
  return entries
}

module.exports = { buildOptions, line, walk }
