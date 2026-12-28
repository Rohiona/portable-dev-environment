// Comparisons are hints for review, never a claim of behavioral equivalence.
// Reuse the one filtered TypeScript program and the existing lexical suggestions.
"use strict"

const { ts } = require("../ast-try/lib.cjs")
const { parseChanges } = require("./ts-guards.cjs")
const K = ts.SyntaxKind
const skip = /(^|\/)(__tests__|__mocks__|__fixtures__|tests?|test-support|fixtures?|testing|specs?|e2e|mocks?|stories)\/|(^|[/.])(tests?|spec|fake|stories|mock)\./i

function functionOf(node) {
  if (ts.isFunctionDeclaration(node) && node.name && node.body) return node
  if (!ts.isVariableStatement(node) || !(node.declarationList.flags & ts.NodeFlags.Const) ||
      node.declarationList.declarations.length !== 1) return
  const { name, initializer } = node.declarationList.declarations[0]
  if (ts.isIdentifier(name) && initializer &&
      (ts.isArrowFunction(initializer) || ts.isFunctionExpression(initializer))) return initializer
}

// Serialize syntax, with explicit node boundaries. Only rename references to
// bindings introduced inside this range. A field named like an argument, a
// shorthand property key and an outer variable must keep their own meaning.
function signature(checker, nodes, { slots = new Map(), outputOnly = false } = {}) {
  const locals = new Map(), tokens = [], shape = []
  const start = nodes[0].getStart(), end = nodes.at(-1).end, src = nodes[0].getSourceFile()
  let operations = 0, jsx = false, methods = 0, indexed = false, conditional = false
  function identifier(id) {
    const parent = id.parent
    const shorthand = ts.isShorthandPropertyAssignment(parent) && parent.name === id
    const symbol = shorthand ? checker.getShorthandAssignmentValueSymbol(parent) : checker.getSymbolAtLocation(id)
    const decl = symbol?.valueDeclaration
    if (!decl || decl.getSourceFile() !== src || decl.getStart() < start || decl.end > end ||
        !(ts.isParameter(decl) || ts.isVariableDeclaration(decl) || ts.isBindingElement(decl))) return id.text
    if (!locals.has(symbol)) locals.set(symbol, locals.size)
    const key = shorthand || (ts.isBindingElement(decl) && decl.name === id && !decl.propertyName &&
      ts.isObjectBindingPattern(decl.parent))
    return (key ? id.text : "") + "#" + locals.get(symbol)
  }
  function push(token, masked = token) {
    tokens.push(token)
    shape.push(masked)
  }
  function visit(n) {
    if (ts.isTypeNode(n)) return
    if (outputOnly) {
      if (ts.isConditionalExpression(n.parent) && n.parent.condition === n) return push("condition")
      if (ts.isAsExpression(n) || ts.isNonNullExpression(n) || ts.isSatisfiesExpression(n)) return visit(n.expression)
      if (ts.isBlock(n) && ts.isFunctionLike(n.parent)) {
        const last = n.statements.at(-1)
        if (last && ts.isReturnStatement(last) && last.expression) return visit(last.expression)
      }
    }
    if (ts.isParenthesizedExpression(n)) return visit(n.expression)
    if (slots.has(n)) return push(slots.get(n))
    if (ts.isIdentifier(n)) return push("id:" + identifier(n))
    if (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n)) return push(n.kind + ":" + n.text, n.kind)
    if (ts.isLiteralExpression(n) || ts.isTemplateLiteralToken(n) || ts.isPrivateIdentifier(n))
      return push(n.kind + ":" + n.text)
    if (ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression)) methods++
    if (ts.isElementAccessExpression(n)) indexed = true
    if (ts.isConditionalExpression(n)) conditional = true
    if (ts.isJsxElement(n) || ts.isJsxSelfClosingElement(n) || ts.isJsxFragment(n)) jsx = true
    if (ts.isIfStatement(n) || ts.isConditionalExpression(n) || ts.isSwitchStatement(n) ||
        ts.isCallExpression(n) || ts.isNewExpression(n) || ts.isIterationStatement(n, false) ||
        (ts.isBinaryExpression(n) && n.operatorToken.kind !== K.EqualsToken)) operations++
    push(n.kind)
    if (ts.isPrefixUnaryExpression(n) || ts.isPostfixUnaryExpression(n)) push(n.operator)
    if (ts.isVariableDeclarationList(n)) push(n.flags & ts.NodeFlags.BlockScoped)
    ts.forEachChild(n, visit)
    push(-1)
  }
  for (const node of nodes) visit(node)
  return { tokens, shape: JSON.stringify(shape), exact: JSON.stringify(tokens), operations, jsx,
    guardedRead: methods >= 2 && indexed && conditional }
}

function describe(checker, fn) {
  let body = fn.body
  if (ts.isBlock(body) && body.statements.length === 1) {
    const statement = body.statements[0]
    if (ts.isIfStatement(statement) && !statement.elseStatement &&
        (ts.isReturnStatement(statement.thenStatement) || ts.isThrowStatement(statement.thenStatement))) return
    if (ts.isReturnStatement(statement) && statement.expression) body = statement.expression
  }
  const result = signature(checker, [...fn.parameters, body])
  // Suppress getters, trivial guards, one-line forwarding and JSX scaffolding.
  if (result.jsx || result.operations < 3) return
  const prefix = (fn.modifiers?.some(m => m.kind === K.AsyncKeyword) ? "async" : "") +
    (fn.asteriskToken ? "*" : "")
  result.exact = prefix + result.exact
  result.shape = prefix + result.shape
  // For compact helpers the checks can differ much more than the calculation.
  // Compare the returned expression without predicates, retaining methods,
  // arguments, selectors, literals, and BOTH possible results of the check.
  if (result.guardedRead) {
    const output = signature(checker, [...fn.parameters, body], { outputOnly: true })
    if (output.guardedRead) result.output = "output:" + prefix + output.exact
  }
  return result
}

// The existing 'like' score only measures vocabulary. Demand shared ordered
// syntax as well, so two unrelated uses of the same API stay in the notes.
function related(a, b) {
  if (Math.min(a.operations, b.operations) < 4) return false
  const grams = new Map()
  const [short, long] = a.tokens.length < b.tokens.length ? [a.tokens, b.tokens] : [b.tokens, a.tokens]
  if (long.length > 2 * short.length) return false
  for (let i = 5; i < short.length; i++) {
    const key = JSON.stringify(short.slice(i - 5, i + 1))
    grams.set(key, (grams.get(key) || 0) + 1)
  }
  let matches = 0
  for (let i = 5; i < long.length; i++) {
    const key = JSON.stringify(long.slice(i - 5, i + 1))
    if (grams.get(key)) {
      grams.set(key, grams.get(key) - 1)
      matches++
    }
  }
  return matches >= (short.length - 5) * 0.65
}

function append(index, key, value) {
  if (!index.has(key)) index.set(key, [])
  index.get(key).push(value)
}

// Within a single statement list, look for a field read, one or more
// transformations and a guarded assignment. Mask only the field selectors
// of the read and the destination, not the tests, conversions or constants.
function repeatedBlocks(L, checker, src, rangeOf, changed) {
  const matches = []
  function uses(expression, declaration) {
    let found = false
    L.walk(expression, id => {
      if (ts.isIdentifier(id) && checker.getSymbolAtLocation(id)?.valueDeclaration === declaration)
        found = true
    })
    return found
  }
  L.walk(src, block => {
    if (!ts.isBlock(block) || block.statements.length < 6 || !changed(rangeOf(block))) return
    let owner = block.parent
    while (owner && !ts.isFunctionLike(owner)) owner = owner.parent
    if (!owner) return
    const name = owner.name?.text || owner.parent.name?.text || "(匿名関数)"
    const span = node => ({ ...rangeOf(node), name })
    const groups = new Map(), declarations = []
    for (const statement of block.statements) {
      if (ts.isVariableStatement(statement) && statement.declarationList.declarations.length === 1) {
        const decl = statement.declarationList.declarations[0]
        if (decl.initializer && ts.isIdentifier(decl.name)) {
          declarations.push(statement)
          if (declarations.length > 5) declarations.shift()
          continue
        }
      }
      const prefix = declarations.splice(0)
      if (prefix.length < 2 || !ts.isIfStatement(statement) || statement.elseStatement) continue
      let body = statement.thenStatement
      if (ts.isBlock(body) && body.statements.length === 1) body = body.statements[0]
      if (!body || !ts.isExpressionStatement(body)) continue
      const expr = body.expression
      if (!ts.isBinaryExpression(expr) || expr.operatorToken.kind !== K.EqualsToken) continue
      const target = expr.left
      const destination = ts.isPropertyAccessExpression(target) ? target.name :
        ts.isElementAccessExpression(target) ? target.argumentExpression : target
      if (!ts.isIdentifier(destination) && !ts.isStringLiteralLike(destination)) continue
      // Each intermediate value must feed the next step, all the way to
      // the assigned result. Adjacency alone is not evidence of a pipeline.
      if (!uses(statement.expression, prefix.at(-1).declarationList.declarations[0])) continue
      let use = expr.right
      for (let i = prefix.length - 1; i >= 0; i--) {
        const first = prefix[i].declarationList.declarations[0]
        if (!uses(use, first)) break
        use = first.initializer
        if (i === prefix.length - 1) continue
        const selectors = []
        L.walk(first.initializer, node => {
          const p = node.parent
          if ((ts.isPropertyAccessExpression(p) && p.name === node &&
              !(ts.isCallExpression(p.parent) && p.parent.expression === p)) ||
              (ts.isElementAccessExpression(p) && p.argumentExpression === node &&
                (ts.isStringLiteralLike(node) || ts.isIdentifier(node))) ||
              (ts.isCallExpression(p) && ts.isStringLiteralLike(node))) {
            selectors.push(node)
          }
        })
        // Preserve fallbacks and other arguments. A single field may vary.
        const selector = selectors.find(ts.isStringLiteralLike) || selectors.at(-1)
        if (!selector) continue
        const slots = new Map([[destination, "write"], [selector, "read:" + selector.kind]])
        const range = [...prefix.slice(i), statement]
        const key = signature(checker, range, { slots }).exact
        append(groups, key, { ...span(prefix[i]), to: span(statement).to })
        break
      }
    }
    for (const group of groups.values()) {
      if (group.length > 1 && group.some(changed)) matches.push(group)
    }
  })
  return matches
}

module.exports = function collect(L, diff, sources, likes = [], users = new Map()) {
  const changes = parseChanges(diff), checker = L.prog.getTypeChecker()
  const issues = [], warnings = [], functions = [], byNode = new Map()
  let overlapping = 0
  for (const [file, lines] of changes) changes.set(file, [...lines].sort((a, b) => a - b))
  const changed = ({ file, from, to }) => {
    const lines = changes.get(file)
    if (!lines?.length) return false
    let lo = 0, hi = lines.length
    while (lo < hi) {
      const mid = (lo + hi) >>> 1
      if (lines[mid] < from) lo = mid + 1
      else hi = mid
    }
    return lines[lo] <= to
  }
  function add(kind, left, right, others = [], score) {
    const issue = { kind, left, right }
    if (others.length) issue.others = others
    if (score !== undefined) issue.score = +score.toFixed(3)
    issues.push(issue)
  }
  for (const [file, src] of sources) {
    if (skip.test(file) || src.isDeclarationFile || !/\.[cm]?tsx?$/.test(file)) continue
    const span = n => ({ file, from: L.line(n), to: src.getLineAndCharacterOfPosition(n.end - 1).line + 1 })
    if (changes.get(file)?.length) {
      for (const group of repeatedBlocks(L, checker, src, span, changed)) {
        const left = group.find(changed)
        const peers = group.filter(s => left.to < s.from || left.from > s.to)
        overlapping += group.length - 1 - peers.length
        if (peers.length) add("block", left, peers[0], peers.slice(1))
      }
    }
    for (const node of src.statements) {
      const fn = functionOf(node)
      if (!fn) continue
      const site = { ...span(node), name: L.nameOf(node) }, touched = changed(site)
      const exported = node.modifiers?.some(m => m.kind === K.ExportKeyword)
      const popularity = (users.get(node)?.size || 0) * 2 + (exported ? 1 : 0)
      functions.push({ node, fn, site, touched, popularity })
    }
  }
  // Index changed shapes first. Keep only matching unchanged code and the
  // already shortlisted lexical pairs. Never compare all function pairs.
  const shapes = new Map(), suggested = new Set(likes.map(([, other]) => other))
  const similar = new Map()
  const preferShared = (a, b) => a.touched - b.touched || b.popularity - a.popularity
  function suggest(left, right, score) {
    if (!similar.has(left)) similar.set(left, new Map())
    similar.get(left).set(right, score)
  }
  functions.sort((a, b) => b.touched - a.touched || b.popularity - a.popularity)
  for (const item of functions) {
    if (!item.touched && !shapes.size) break
    const descriptor = describe(checker, item.fn)
    if (!descriptor) continue
    const match = { ...item, ...descriptor }
    for (const key of [match.shape, match.output]) {
      if (!key) continue
      if (item.touched && !shapes.has(key)) shapes.set(key, new Map())
      if (shapes.has(key)) append(shapes.get(key), match.exact, match)
    }
    if (item.touched || suggested.has(item.node)) byNode.set(item.node, match)
  }
  for (const [key, variants] of shapes) {
    for (const group of variants.values()) {
      if (key !== group[0].shape || group.length < 2 || !group[0].touched) continue
      const [left, ...peers] = group
      const right = peers.find(t => !t.touched) || peers[0]
      add("exact", left.site, right.site, peers.filter(t => t !== right).map(t => t.site))
    }
    if (variants.size > 1) {
      const all = [...variants.values()].flat().sort(preferShared)
      const left = all.find(t => t.touched && t.exact !== all[0].exact) || all.find(t => t.touched)
      for (const peer of all) if (peer.exact !== left.exact) suggest(left, peer)
    }
  }
  for (const [node, peer, score] of likes) {
    const a = byNode.get(node), b = byNode.get(peer)
    if (a?.touched && b && a.exact !== b.exact && (similar.get(a)?.has(b) || related(a, b)))
      suggest(a, b, score)
  }
  for (const [left, peers] of similar) {
    const [right, ...others] = [...peers.keys()].sort(preferShared)
    add("similar", left.site, right.site, others.map(t => t.site), peers.get(right))
  }
  if (overlapping) warnings.push(`重複候補のうち行範囲が重なる ${overlapping} 件は比較できません。`)
  return { issues, warnings }
}
