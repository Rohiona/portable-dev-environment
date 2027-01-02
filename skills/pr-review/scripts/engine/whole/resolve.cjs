"use strict"

const ts = require("typescript")
const { expr: strip } = require("../impact/context.cjs")

const unique = (xs) => [...new Set(xs)]
const callable = (n) => ts.isFunctionLike(n) && !!n.body &&
  !ts.isGetAccessorDeclaration(n) && !ts.isSetAccessorDeclaration(n) && !ts.isConstructorDeclaration(n)

function literal(n) {
  n = strip(n)
  if (n && (ts.isStringLiteralLike(n) || ts.isNumericLiteral(n))) return n.text
}
function key(n) {
  if (ts.isComputedPropertyName(n)) return literal(n.expression)
  return ts.isIdentifier(n) || ts.isPrivateIdentifier(n) ? n.text : literal(n)
}
function member(n) {
  if (ts.isPropertyAccessExpression(n)) return n.name.text
  if (ts.isElementAccessExpression(n)) return literal(n.argumentExpression)
}

// Values are syntax nodes, including intermediate objects and React ref/context
// allocations. Only concrete function bodies leave the resolver.
function makeResolver(ctx, files) {
  const { checker } = ctx
  const localFiles = new Set(files.filter(f => !f.isDeclarationFile &&
    !ctx.program.isSourceFileFromExternalLibrary(f)))
  const local = n => !!n && localFiles.has(n.getSourceFile())
  const memo = new WeakMap(), returning = new WeakMap(), reactNames = new WeakMap()
  const providers = new Map(), writes = new Map()
  const exceeded = Symbol("resolution limit"), limited = new WeakSet()
  let indexed = false

  // Keep the original import symbol. In a source-only snapshot all missing
  // external imports can share the checker's single "unknown" aliased symbol.
  function reactName(expr, depth = 0) {
    const n = strip(expr)
    if (!n || depth > 16) return
    if (reactNames.has(n)) return reactNames.get(n)
    let result
    if (ts.isIdentifier(n)) {
      const d = checker.getSymbolAtLocation(n)?.declarations?.[0]
      if (d && ts.isImportSpecifier(d)) {
        const clause = d.parent.parent
        if (!d.isTypeOnly && !clause.isTypeOnly && clause.parent.moduleSpecifier.text === "react")
          result = d.propertyName?.text || d.name.text
      } else if (d && (ts.isNamespaceImport(d) || ts.isImportClause(d))) {
        const clause = ts.isImportClause(d) ? d : d.parent
        if (!clause.isTypeOnly && clause.parent.moduleSpecifier.text === "react") result = "*"
      } else if (d && ts.isVariableDeclaration(d)) {
        result = reactName(d.initializer, depth + 1)
      } else if (d && ts.isBindingElement(d) && ts.isObjectBindingPattern(d.parent) &&
                 reactName(d.parent.parent.initializer, depth + 1) === "*") {
        result = key(d.propertyName || d.name)
      }
    } else if (member(n) !== undefined && reactName(n.expression, depth + 1) === "*") {
      result = member(n)
    }
    reactNames.set(n, result)
    return result
  }

  // Follow simple aliases to a particular allocation. Do not use a property
  // signature or the spelling of a variable as a provider/ref identifier.
  function origin(expr) {
    let n = strip(expr)
    for (let i = 0; n && i < 32; i++) {
      if (ts.isCallExpression(n) || ts.isObjectLiteralExpression(n)) return n
      if (!(ts.isIdentifier(n) || ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n))) return
      const d = ctx.declaration(n)
      if (!local(d)) return
      if (ts.isVariableDeclaration(d) || ts.isPropertyAssignment(d) || ts.isPropertyDeclaration(d))
        n = strip(d.initializer)
      else if (ts.isExportAssignment(d)) n = strip(d.expression)
      else if (ts.isShorthandPropertyAssignment(d)) n = d.name
      else return
    }
  }

  function index() {
    if (indexed) return
    indexed = true
    function add(map, target, expr) {
      const id = origin(target)
      if (!id || !expr) return
      if (!map.has(id)) map.set(id, [])
      map.get(id).push(expr)
    }
    function visit(n) {
      if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
        const tag = n.tagName
        if (ts.isPropertyAccessExpression(tag) && tag.name.text === "Provider") {
          const attr = n.attributes.properties.find(p => ts.isJsxAttribute(p) && p.name.text === "value")
          if (attr?.initializer && ts.isJsxExpression(attr.initializer))
            add(providers, tag.expression, attr.initializer.expression)
        }
      } else if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
        const lhs = strip(n.left)
        if (member(lhs) === "current") add(writes, lhs.expression, n.right)
      }
      ts.forEachChild(n, visit)
    }
    for (const f of localFiles) visit(f)
  }

  function returns(fn) {
    if (returning.has(fn)) return returning.get(fn)
    const out = []
    function visit(n) {
      if (ts.isFunctionLike(n) || ts.isClassLike(n)) return
      if (ts.isReturnStatement(n)) {
        if (n.expression) out.push(n.expression)
        return
      }
      ts.forEachChild(n, visit)
    }
    if (ts.isBlock(fn.body)) visit(fn.body)
    else out.push(fn.body)
    returning.set(fn, out)
    return out
  }

  function resolve(expr) {
    if (!expr || limited.has(expr)) return []
    if (ts.isIdentifier(expr) && expr.parent?.tagName === expr && ts.isIntrinsicJsxName(expr.text))
      return []
    // Charge cached fan-out and property scans too. Repeated spreads or
    // nested aliases can otherwise expand exponentially in a small file.
    let depth = 0, remaining = 4096, cuts = 0
    const active = new Set()
    function spend(amount = 1) {
      remaining -= amount
      if (remaining < 0) throw exceeded
    }
    function values(expr) {
      spend()
      const n = strip(expr)
      if (!local(n)) return []
      if (depth >= 64) throw exceeded
      if (active.has(n)) {
        cuts++
        return []
      }
      if (memo.has(n)) {
        const cached = memo.get(n)
        spend(cached.length)
        return cached
      }
      const before = cuts
      depth++
      active.add(n)
      const out = unique(evaluate(n))
      active.delete(n)
      depth--
      // Failed cyclic branches are path-dependent. Do not memoize them.
      if (before === cuts) memo.set(n, out)
      return out
    }
    function fromSymbol(n, receiver) {
      const s = ctx.symbol(n)
      return (s?.declarations || []).flatMap((d) => {
        spend()
        if (!local(d) || ts.isSourceFile(d)) return []
        if (ts.isFunctionLike(d) && !d.body) return []
        // A receiver annotated as "typeof someObject" can point at another
        // implementation. Its member symbol alone is not proof of identity.
        if (receiver && !(d.parent && ts.isClassLike(d.parent)) &&
            !(ctx.symbol(strip(receiver))?.flags & ts.SymbolFlags.Module)) return []
        return values(d)
      })
    }
    function invoke(expr, args = []) {
      return values(expr).flatMap(fn => {
        if (!callable(fn) || fn.asteriskToken || fn.modifiers?.some(m => m.kind === ts.SyntaxKind.AsyncKeyword))
          return []
        // Substitute a directly forwarded callback at this call site only.
        // The per-node cache retains the parameter, never callers' arguments.
        return returns(fn).flatMap(values).flatMap(value => {
          if (!ts.isParameter(value) || value.parent !== fn) return [value]
          const offset = fn.parameters[0]?.name?.text === "this" ? 1 : 0
          const i = fn.parameters.indexOf(value) - offset
          if (i < 0 || value.dotDotDotToken || args.slice(0, i + 1).some(ts.isSpreadElement)) return []
          return values(args[i] || value.initializer)
        })
      })
    }
    function read(obj, name, seen) {
      spend()
      if (seen.size > 32) throw exceeded
      if (seen.has(obj)) {
        cuts++
        return []
      }
      seen.add(obj)
      const result = []
      if (name === "current") {
        index()
        for (const rhs of writes.get(obj) || []) result.push(...values(rhs))
        if (ts.isCallExpression(obj) && reactName(obj.expression) === "useRef")
          result.push(...values(obj.arguments[0]))
      }
      if (ts.isArrayLiteralExpression(obj) && /^(0|[1-9]\d*)$/.test(name)) {
        const i = Number(name)
        if (i < obj.elements.length) spend(i + 1)
        if (i < obj.elements.length && !obj.elements.slice(0, i + 1).some(ts.isSpreadElement))
          result.push(...values(obj.elements[i]))
      }
      if (ts.isObjectLiteralExpression(obj)) {
        for (let i = obj.properties.length - 1; i >= 0; i--) {
          spend()
          const p = obj.properties[i]
          if (ts.isSpreadAssignment(p)) {
            for (const other of values(p.expression)) result.push(...read(other, name, seen))
          } else if (p.name && key(p.name) === name) {
            result.push(...values(p))
            break
          }
        }
      }
      seen.delete(obj)
      return result
    }
    function project(base, name) {
      if (name === undefined) return []
      return values(base).flatMap(obj => read(obj, name, new Set()))
    }
    function evaluate(n) {
      if (callable(n) || ts.isObjectLiteralExpression(n) || ts.isArrayLiteralExpression(n)) return [n]
      if (ts.isIdentifier(n)) return fromSymbol(n)
      if (ts.isParameter(n)) return [n]
      if (ts.isVariableDeclaration(n) || ts.isPropertyAssignment(n) || ts.isPropertyDeclaration(n))
        return values(n.initializer)
      if (ts.isShorthandPropertyAssignment(n)) return values(n.name)
      if (ts.isExportAssignment(n)) return values(n.expression)
      if (ts.isGetAccessorDeclaration(n) && n.body) return returns(n).flatMap(values)
      if (ts.isBindingElement(n)) {
        if (n.dotDotDotToken) return []
        const pattern = n.parent
        const name = ts.isArrayBindingPattern(pattern) ? String(pattern.elements.indexOf(n)) :
          key(n.propertyName || n.name)
        return project(pattern.parent, name).concat(values(n.initializer))
      }
      if (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n)) {
        const name = member(n)
        if (name === undefined) return []
        const out = project(n.expression, name)
        // Namespace imports, class instances and this.method can have a
        // concrete declaration without a corresponding literal receiver.
        return out.length ? out : fromSymbol(ts.isPropertyAccessExpression(n) ? n.name : n, n.expression)
      }
      if (ts.isCallExpression(n)) {
        const arg = n.arguments[0]
        switch (reactName(n.expression)) {
          case "useCallback":
          case "memo":
          case "forwardRef": return values(arg)
          case "useMemo": return invoke(arg)
          case "useRef":
          case "createContext": return [n]
          case "useContext": {
            const id = origin(arg)
            if (!id) return []
            index()
            const out = (providers.get(id) || []).flatMap(values)
            if (ts.isCallExpression(id) && reactName(id.expression) === "createContext")
              out.push(...values(id.arguments[0]))
            return out
          }
          default: return invoke(n.expression, n.arguments)
        }
      }
      if (ts.isConditionalExpression(n)) return values(n.whenTrue).concat(values(n.whenFalse))
      if (ts.isBinaryExpression(n)) {
        switch (n.operatorToken.kind) {
          case ts.SyntaxKind.QuestionQuestionToken:
          case ts.SyntaxKind.BarBarToken: return values(n.left).concat(values(n.right))
          case ts.SyntaxKind.AmpersandAmpersandToken:
          case ts.SyntaxKind.CommaToken:
          case ts.SyntaxKind.EqualsToken: return values(n.right)
        }
      }
      return []
    }
    try {
      const targets = values(expr).flatMap((v) => ts.isParameter(v) ? values(v.initializer) : [v])
      return unique(targets).filter(callable)
    } catch (error) {
      if (error !== exceeded) throw error
      // Returning only the prefix examined before a cutoff would make an
      // ambiguous call look as though it had a single proven destination.
      limited.add(expr)
      resolve.limits++
      return []
    }
  }
  resolve.limits = 0
  return resolve
}

module.exports = { makeResolver }
