"use strict"
const ts = require("typescript")
const path = require("node:path")
const { walk, expr, raw, clean, line } = require("./context.cjs")
const K = ts.SyntaxKind
const uniq = (a) => [...new Set(a)]
function anc(n, p) {
  for (let a = n.parent; a; a = a.parent) if (p(a)) return a
}
function nameOf(fn) {
  if (!fn) return "module"
  if (fn.name) return clean(fn.name)
  const p = fn.parent
  if (p && (ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p))) return clean(p.name)
  if (p && (ts.isCallExpression(p) || ts.isNewExpression(p)))
    return clean(p.expression) + "#" + (p.arguments.indexOf(fn) + 1)
  return "λ"
}
function enumerate(sf, send) {
  // Each occurrence is distinct. Never infer absence from the spelling of an identifier.
  walk(sf, (n) => {
    const out = (kind, node, value, dest, index, container = n) =>
      send({ kind, node, value, dest, index, container })
    if (ts.isJsxAttribute(n)) {
      const v = n.initializer
      out(
        "jsx",
        n,
        v && ts.isJsxExpression(v) ? v.expression : v,
        clean(n.parent.parent.tagName) + "." + clean(n.name),
      )
    } else if (ts.isJsxSpreadAttribute(n)) out("jsx", n, n.expression, clean(n.parent.parent.tagName) + ".…")
    else if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
      n.arguments?.forEach((v, i) =>
        out(
          "argument",
          v,
          ts.isSpreadElement(v) ? v.expression : v,
          clean(n.expression) + "[" + (i + 1) + "]",
          i,
        ),
      )
    } else if (ts.isPropertyAssignment(n)) out("property", n, n.initializer, clean(n.name))
    else if (ts.isShorthandPropertyAssignment(n)) out("property", n, n.name, clean(n.name))
    else if (ts.isSpreadAssignment(n)) out("property", n, n.expression, "…")
    else if (ts.isVariableDeclaration(n) && n.initializer) out("variable", n, n.initializer, clean(n.name))
    else if (
      ts.isBinaryExpression(n) &&
      n.operatorToken.kind >= K.FirstAssignment &&
      n.operatorToken.kind <= K.LastAssignment
    )
      out("assignment", n, n.right, clean(n.left) + " " + n.operatorToken.getText())
    else if (ts.isReturnStatement(n) && n.expression)
      out("return", n, n.expression, nameOf(anc(n, ts.isFunctionLike)) + "() → 戻り値")
    else if (ts.isArrowFunction(n) && !ts.isBlock(n.body))
      out("arrow", n.body, n.body, nameOf(n) + "() → 戻り値")
    else if (ts.isArrayLiteralExpression(n))
      n.elements.forEach((v, i) => {
        if (!ts.isOmittedExpression(v))
          out("array", v, ts.isSpreadElement(v) ? v.expression : v, "[" + i + "]", i)
      })
  })
}
function scan({
  side,
  checker,
  inSnapshot: local,
  file: rel,
  changedSources,
  hit,
  symbol,
  declaration,
  single,
}) {
  const site = (n) => (local(n) ? { file: rel(n), line: line(n), end: line(n, true) } : null)
  function targetFn(n) {
    const seen = new Set()
    for (let v = expr(n); v; ) {
      const d = declaration(ts.isPropertyAccessExpression(v) ? v.name : v)
      if (!local(d) || seen.has(d)) return
      seen.add(d)
      if (ts.isFunctionLike(d) && d.body) return d
      if (!ts.isVariableDeclaration(d) && !ts.isPropertyAssignment(d) && !ts.isExportAssignment(d)) return
      const x = expr(ts.isExportAssignment(d) ? d.expression : d.initializer)
      if (x && ts.isFunctionLike(x)) return x
      if (!x || !ts.isIdentifier(x)) return
      v = x
    }
  }
  function fieldDecl(fn, pr, key) {
    const types = [pr?.type]
    if (fn && ts.isVariableDeclaration(fn.parent)) {
      const t = fn.parent.type
      if (t && ts.isTypeReferenceNode(t) && /(^|\.)(FC|FunctionComponent)$/.test(clean(t.typeName)))
        types.push(t.typeArguments?.[0])
    }
    function from(t, depth = 0) {
      if (!t || depth > 4) return []
      if (ts.isIntersectionTypeNode(t)) return t.types.flatMap((v) => from(v, depth + 1))
      if (ts.isTypeLiteralNode(t))
        return t.members.filter((n) => ts.isPropertySignature(n) && clean(n.name) === key)
      const d = single(checker.getPropertyOfType(checker.getTypeAtLocation(t), key))
      return local(d) ? [d] : []
    }
    const found = uniq(types.flatMap((t) => from(t)))
    return found.length === 1 ? found[0] : undefined
  }
  function usage(fn, binding, field) {
    if (!fn?.body || !binding || !ts.isIdentifier(binding)) return []
    const s = symbol(binding)
    if (!s) return []
    const uses = []
    walk(fn.body, (v) => {
      if (!ts.isIdentifier(v) || v === binding || v.text !== binding.text || symbol(v) !== s) return
      if (field) {
        if (
          !ts.isPropertyAccessExpression(v.parent) ||
          v.parent.expression !== v ||
          v.parent.name.text !== field
        )
          return
        v = v.parent
      }
      const p = v.parent
      let use = clean(v)
      if (ts.isIfStatement(p) && p.expression === v) use = "if (" + use + ")"
      else if (ts.isConditionalExpression(p) && p.condition === v) use += " ? …"
      else if (ts.isCallExpression(p)) use = clean(p.expression) + "(…)"
      else if (ts.isBinaryExpression(p)) use = clean(p)
      else if (ts.isPropertyAccessExpression(p)) use = clean(p)
      uses.push({ at: site(v), use })
    })
    return uses
  }
  function destination(x) {
    const { kind, node, container: n, index: i, dest } = x
    function info(status, name = dest, place, fn, binding, field) {
      return {
        status,
        name,
        declaration: site(place),
        binding: site(binding),
        bindingName: clean(binding),
        uses: usage(fn, binding, field),
      }
    }
    if (kind === "jsx") {
      const tag = node.parent.parent.tagName
      if (ts.isJsxSpreadAttribute(node)) return info("展開")
      if (ts.isIdentifier(tag) && ts.isIntrinsicJsxName(tag.text)) return info("標準要素")
      const fn = targetFn(tag)
      if (!fn) return info("部品の宣言未解決")
      const pr = fn.parameters[0],
        key = clean(node.name),
        def = fieldDecl(fn, pr, key)
      if (!pr) return info("受け取り未解決", dest, def)
      let binding,
        field,
        rest = false
      if (ts.isObjectBindingPattern(pr.name)) {
        const b = pr.name.elements.find((v) => !v.dotDotDotToken && clean(v.propertyName || v.name) === key)
        binding = b?.name
        if (!b) {
          const tail = pr.name.elements.find((v) => v.dotDotDotToken)
          if (
            tail &&
            pr.name.elements.every((v) => !v.propertyName || !ts.isComputedPropertyName(v.propertyName))
          ) {
            binding = tail.name
            field = key
            rest = true
          }
        }
      } else if (ts.isIdentifier(pr.name)) {
        binding = pr.name
        field = key
      }
      const r = info("受け側", dest, def, fn, binding, field)
      if ((!binding || (field && !r.uses.length)) && !def) r.status = "属性の対応未解決"
      if (rest && r.uses.length) r.status = "残余引数の参照"
      return r
    }
    if (kind === "argument") {
      if (n.arguments.slice(0, i + 1).some(ts.isSpreadElement)) return info("展開後の位置未確定")
      const signature = checker.getResolvedSignature(n),
        decl = signature?.declaration
      const standard =
        decl &&
        ts.isFunctionLike(decl) &&
        !local(decl) &&
        /^lib[.].*[.]d[.]ts$/.test(path.basename(decl.getSourceFile().fileName))
      const fn = (standard || local(decl)) && ts.isFunctionLike(decl) ? decl : targetFn(n.expression)
      if (!fn) return info(decl ? "外部宣言" : "呼出先未解決")
      const params = fn.parameters.filter((p) => clean(p.name) !== "this")
      const pr = params[i] || (params.at(-1)?.dotDotDotToken ? params.at(-1) : null)
      if (!pr) return info("引数の対応未解決")
      const label = clean(n.expression) + "(" + (pr.dotDotDotToken ? "…" : "") + clean(pr.name) + ")"
      if (standard)
        return {
          ...info("標準型の引数", label),
          library: path.basename(decl.getSourceFile().fileName),
          bindingName: clean(pr.name),
          type: clean(pr.type),
        }
      return info("受け側", label, pr, fn, pr.name)
    }
    if (ts.isSpreadElement(node) || ts.isSpreadAssignment(node)) return info("展開")
    if (kind === "array" && n.elements.slice(0, i).some(ts.isSpreadElement))
      return info("展開後の位置未確定", "配列の要素")
    return info("記述位置", dest, node)
  }
  function source(n) {
    const implicit = !n
    n = expr(n)
    const path = [],
      seen = new Set()
    let v = n,
      stop = implicit ? "省略属性" : !v ? "空" : undefined
    while (v) {
      if (ts.isCallExpression(v) || ts.isNewExpression(v)) {
        const target = targetFn(v.expression)
        path.push({
          name: clean(v.expression),
          at: site(target?.name || target?.parent?.name || target),
          kind: "呼出し",
          value: raw(v),
        })
        stop = target ? "関数呼出し" : "呼出先未解決"
        break
      }
      if (!ts.isIdentifier(v) && !ts.isPropertyAccessExpression(v)) {
        stop =
          ts.isLiteralExpression(v) || [K.TrueKeyword, K.FalseKeyword, K.NullKeyword].includes(v.kind)
            ? "定数"
            : "式"
        break
      }
      const d = declaration(ts.isIdentifier(v) ? v : v.name)
      if (!local(d)) {
        stop = ts.isIdentifier(v) && v.text === "undefined" && !d ? "定数" : "定義未解決"
        break
      }
      if (seen.has(d)) {
        stop = "循環"
        break
      }
      seen.add(d)
      if (path.length >= 8) {
        stop = "上限"
        break
      }
      let init, kind
      if (ts.isVariableDeclaration(d) && d.initializer) {
        if (!(d.parent.flags & ts.NodeFlags.Const)) {
          stop = "再代入可能"
          path.push({ name: clean(v), at: site(d), kind: stop })
          break
        }
        init = expr(d.initializer)
        kind = "定義"
      } else if (ts.isParameter(d) || ts.isBindingElement(d)) {
        kind = "引数・分割代入"
      } else if (ts.isPropertySignature(d) || ts.isPropertyDeclaration(d)) {
        kind = "型宣言"
      } else if (ts.isFunctionLike(d)) {
        kind = "関数"
      } else {
        kind = "参照"
      }
      path.push({
        name: clean(v),
        at: site(d.name || d),
        span: site(d),
        kind,
        value: init ? raw(init) : null,
      })
      if (!init) {
        stop = kind
        break
      }
      v = init
    }
    return { name: implicit ? "true" : raw(n), expression: implicit ? "true" : raw(v), path, stop }
  }
  const all = []
  for (const [file, sf] of changedSources) {
    enumerate(sf, (x) => {
      const node = x.node
      if (!hit(node)) return
      const row = {
        side,
        file,
        start: node.getStart(),
        end: node.getEnd(),
        kind: x.kind,
        site: site(node),
        owner: nameOf(anc(node, ts.isFunctionLike)),
        source: source(x.value),
        target: destination(x),
      }
      if (x.kind === "argument") row.argument = x.index + 1
      if (x.kind === "assignment") row.operator = node.operatorToken.getText()
      if (
        x.kind === "jsx" &&
        ts.isJsxAttribute(node) &&
        node.initializer &&
        ts.isJsxExpression(node.initializer) &&
        !node.initializer.expression
      ) {
        row.source = { name: "∅", expression: "∅", stop: "空", path: [] }
      }
      all.push(row)
    })
  }
  return all
}
module.exports = { scan, enumerate }
