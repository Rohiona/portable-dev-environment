// Derive operations from DB bindings. Work exclusively on the syntax trees of this snapshot.
import ts from 'typescript';

const operations = new Map(Object.entries({
  selectFrom: 'SELECT', select: 'SELECT', selectDistinct: 'SELECT', selectDistinctOn: 'SELECT', $count: 'SELECT',
  insertInto: 'INSERT', insert: 'INSERT', updateTable: 'UPDATE', update: 'UPDATE',
  deleteFrom: 'DELETE', delete: 'DELETE', replaceInto: 'REPLACE', mergeInto: 'MERGE',
}));
const factories = new Set(['drizzle', 'createPool', 'createConnection', 'withReplicas', 'Kysely']);
const methods = new Set([...operations.keys(), 'query', 'execute', 'executeQuery', 'transaction']);
const joins = /^(?:(?:inner|left|right|full|cross|outer|straight|natural|leftOuter|rightOuter|fullOuter)Join|join)(?:Lateral)?$/;
const builderCallbacks = new Set(['where', 'whereRef', 'having', 'select', 'orderBy', 'groupBy', 'returning',
  'set', 'values', 'on', 'onConflict', 'filterWhere', 'limit', 'offset', 'expression', 'from', 'selectFrom']);
const dbCallbacks = new Set(['method:query', 'method:transaction', 'callback']);
const isBuilder = role => ['builder', 'drizzle-builder', 'borrowed-builder'].includes(role);
const method = name => 'method:' + name;
const text = node => node && ts.isStringLiteralLike(node) ? node.text : undefined;
const property = node => ts.isPropertyAccessExpression(node) ? node.name.text :
  ts.isElementAccessExpression(node) ? text(node.argumentExpression) : undefined;
const exported = node => node.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword);
const isFunction = node => ts.isArrowFunction(node) || ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node);
const unwrap = node => {
  while (node && (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isNonNullExpression(node) ||
    ts.isAwaitExpression(node) || ts.isSatisfiesExpression(node) || ts.isTypeAssertionExpression(node))) node = node.expression;
  return node;
};

function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, child => walk(child, visit));
}

// Ignore anonymous callbacks (including the callback passed to a query wrapper) but keep
// a handler name such as POST even when it is declared through a route factory.
function ownerOf(node) {
  const names = [];
  for (let p = node.parent; p; p = p.parent) {
    if (ts.isClassLike(p) || ts.isMethodDeclaration(p) || isFunction(p)) {
      let name = p.name?.text;
      if (!name || ts.isFunctionExpression(p)) {
        let expr = p;
        while (ts.isParenthesizedExpression(expr.parent) || ts.isCallExpression(expr.parent) ||
               ts.isAsExpression(expr.parent) || ts.isSatisfiesExpression(expr.parent)) expr = expr.parent;
        const parent = expr.parent;
        if (parent.initializer === expr && ((!name && expr === p) || /^(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)$/.test(parent.name?.text)))
          name = parent.name?.text;
      }
      if (name) names.push(name);
    }
  }
  return names.reverse().join('.') || '<module>';
}

// Local symbol binding distinguishes an imported client from a parameter or block-local of the
// same name. No standard library, filesystem reads, dependency loading or project type check.
function symbols(files) {
  const sources = new Map(files.map(({source}) => [source.fileName, source]));
  const program = ts.createProgram([...sources.keys()], {
    noResolve: true, noLib: true, types: [], allowJs: true, jsx: ts.JsxEmit.Preserve,
    target: ts.ScriptTarget.Latest, moduleDetection: ts.ModuleDetectionKind.Force,
  }, {
    getSourceFile: path => sources.get(path), getCurrentDirectory: () => '',
    getCanonicalFileName: path => path, useCaseSensitiveFileNames: () => true,
    getDefaultLibFileName: () => '', getNewLine: () => '\n',
    fileExists: () => false, readFile: () => undefined,
  });
  if (program.getSourceFiles().length !== files.length) throw new Error('DB 検査の対象が一致しません。');
  return program.getTypeChecker();
}

function member(base, name) {
  if (!base || !name) return;
  if (base === 'expression' && name === 'selectFrom') return method(name);
  if (isBuilder(base) && joins.test(name)) return 'join';
  if (base.startsWith('adapter:')) base = 'adapter';
  if (base === 'tables') return 'table:' + name;
  if (base === 'method:query' && name !== 'bind') return 'relation:' + name;
  if (base === 'driver' || base === 'adapter') {
    if (name === 'sql') return 'sql';
    if (base === 'driver' && ['MysqlDialect', 'PostgresDialect', 'SqliteDialect', 'MssqlDialect'].includes(name))
      return 'dialect';
    if (factories.has(name) || /^get\w*(?:Db|Pool|Connection)$/i.test(name)) return 'factory';
    if (base === 'driver') return name === 'default' ? base : undefined;
    if (name === 'tables') return 'tables';
    if (methods.has(name)) return method(name);
    return 'client';
  }
  if (base === 'client' && name === '$client') return 'client';
  if (base === 'client' && methods.has(name)) return method(name);
  if (base === 'transaction' && name === 'execute') return 'callback';
  if (base === 'sql' && name === 'raw') return 'raw';
  if (base.startsWith('relation:') && (name === 'findFirst' || name === 'findMany')) return 'find:' + base.slice(9);
}

function isHandle(kind) {
  return kind && (['client', 'driver', 'factory', 'adapter', 'callback', 'transaction', 'builder'].includes(kind) ||
    kind.startsWith('adapter:') ||
    kind.startsWith('method:') || kind.startsWith('relation:') || kind.startsWith('find:'));
}

function analyze({source, edges, row}, checker, tables, helpers) {
  const results = row.database;
  const lineOf = node => source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
  const cache = new Map();
  const declaration = id => checker.getSymbolAtLocation(id)?.declarations?.[0];
  const parameters = new Map();
  const clientFields = new Map();
  let fieldCount = 0;
  const calls = [];
  const assignments = [];
  function lookup(base, name) {
    if (helpers.get(base)?.has(name)) return 'helper';
    return member(base, name);
  }

  function localValue(node) {
    const seen = new Set();
    node = unwrap(node);
    while (node && ts.isIdentifier(node) && !seen.has(node)) {
      seen.add(node);
      const decl = declaration(node);
      if (!decl) break;
      if (ts.isFunctionDeclaration(decl)) return decl;
      if (!ts.isVariableDeclaration(decl) || !decl.initializer) break;
      node = unwrap(decl.initializer);
    }
    return node;
  }

  function binding(decl) {
    if (!decl) return;
    if (ts.isImportSpecifier(decl)) {
      if (decl.isTypeOnly || decl.parent.parent.isTypeOnly) return;
      return lookup(edges.get(decl.parent.parent.parent), (decl.propertyName ?? decl.name).text);
    }
    if (ts.isNamespaceImport(decl)) return edges.get(decl.parent.parent);
    if (ts.isImportClause(decl)) return lookup(edges.get(decl.parent), 'default');
    if (ts.isImportEqualsDeclaration(decl)) return edges.get(decl);
    if (ts.isBindingElement(decl)) {
      const parent = decl.parent.parent;
      const name = (decl.propertyName ?? decl.name).text;
      if (clientFields.get(parent)?.has(name)) return 'client';
      // Destructuring may read a parameter or this through a local alias.
      if (ts.isVariableDeclaration(parent) && parent.initializer && ts.isObjectBindingPattern(decl.parent)) {
        const source = localValue(parent.initializer);
        if (ts.isIdentifier(source) && clientFields.get(declaration(source))?.has(name)) return 'client';
        if (source.kind === ts.SyntaxKind.ThisKeyword) return localMember(source, name);
      }
      return lookup(binding(parent), name);
    }
    if (parameters.has(decl)) return parameters.get(decl);
    if (ts.isParameter(decl) || ts.isVariableDeclaration(decl) || ts.isPropertyDeclaration(decl)) {
      return kind(decl.initializer) ?? annotated(decl.type);
    }
    if (ts.isFunctionDeclaration(decl)) return returned(decl);
  }

  function annotated(type) {
    if (!type) return;
    if (ts.isTypeQueryNode(type)) return kind(type.exprName);
    if (ts.isUnionTypeNode(type)) return type.types.map(annotated).find(Boolean);
    if (!ts.isTypeReferenceNode(type)) return;
    const decl = declaration(type.typeName);
    if (decl && ts.isImportSpecifier(decl) && edges.has(decl.parent.parent.parent) &&
        /^(Kysely|Transaction|Pool|Connection|.*Database|.*Transaction)$/.test((decl.propertyName ?? decl.name).text))
      return 'client';
  }

  // An exported function that supplies the caller's callback with a connection is itself
  // a capability, even when the callback's return value is discarded.
  function forwards(fn, node) {
    if (!fn.parameters.length || !ts.isCallExpression(node)) return false;
    const fromCaller = expr => {
      const value = localValue(expr);
      if (!value || !ts.isIdentifier(value)) return false;
      let decl = declaration(value);
      while (decl && ts.isBindingElement(decl)) decl = decl.parent.parent;
      return fn.parameters.includes(decl);
    };
    const callee = kind(node.expression);
    const first = localValue(node.arguments[0]);
    // Only raw() treats an interpolated value as SQL. Aliased fragments can form cycles.
    function callerRaw(value, seen = new Set()) {
      if (!value || seen.has(value)) return false;
      if (ts.isCallExpression(value) && kind(value.expression) === 'raw' && fromCaller(value.arguments[0])) return true;
      if (!ts.isTaggedTemplateExpression(value) || kind(value.tag) !== 'sql' ||
          !ts.isTemplateExpression(value.template)) return false;
      seen.add(value);
      return value.template.templateSpans.some(span => callerRaw(localValue(span.expression), seen));
    }
    if (callee === 'method:execute' || callee === 'method:executeQuery') {
      if (fromCaller(first)) return true;
      if (callerRaw(first)) return true;
    }
    if (property(node.expression) === 'execute' && kind(first) === 'client') {
      const builder = localValue(node.expression.expression);
      if (fromCaller(builder) || callerRaw(builder)) return true;
    }
    return (dbCallbacks.has(callee) && fromCaller(node.arguments[0])) ||
      (fromCaller(node.expression) && node.arguments.some(arg => kind(arg) === 'client'));
  }

  function returned(fn) {
    if (!fn.body) return;
    function find(node) {
      if (ts.isFunctionLike(node)) return;
      if (ts.isReturnStatement(node)) return leaks(node.expression);
      return ts.forEachChild(node, find);
    }
    const passesThrough = node => forwards(fn, node) || ts.forEachChild(node, passesThrough);
    if (fn.parameters.length && passesThrough(fn.body)) return 'factory';
    if (annotated(fn.type) || (ts.isBlock(fn.body) ? find(fn.body) : leaks(fn.body))) return 'factory';
  }

  function kind(node) {
    node = unwrap(node);
    if (!node) return;
    if (!cache.has(node)) {
      cache.set(node, undefined); // cyclic local aliases
      cache.set(node, infer(node));
    }
    return cache.get(node);
  }

  const isStatic = node => !!node.modifiers?.some(m => m.kind === ts.SyntaxKind.StaticKeyword);
  function enclosingMember(node) {
    // Arrow functions preserve the enclosing this. Ordinary nested functions do not.
    const scope = ts.findAncestor(node, p => ts.isClassElement(p) || (ts.isFunctionLike(p) && !ts.isArrowFunction(p)));
    if (scope && ts.isClassLike(scope.parent)) return scope;
  }

  function classField(cls, name, staticAccess = false) {
    const prop = cls.members.find(p => p.name?.text === name && isStatic(p) === staticAccess);
    if (prop || staticAccess) return prop;
    const ctor = cls.members.find(ts.isConstructorDeclaration);
    return ctor?.parameters.find(p => p.name.text === name && ts.isParameterPropertyDeclaration(p, ctor));
  }

  function localMember(node, name) {
    if (!name) return;
    const object = localValue(node);
    if (ts.isIdentifier(object) && clientFields.get(declaration(object))?.has(name)) return 'client';
    const scope = object.kind === ts.SyntaxKind.ThisKeyword ? enclosingMember(object) : undefined;
    if (scope && !isStatic(scope) && clientFields.get(scope.parent)?.has(name)) return 'client';
    const prop = scope ? classField(scope.parent, name, isStatic(scope)) :
      ts.isObjectLiteralExpression(object) ? object.properties.find(p => p.name?.text === name) : undefined;
    if (!prop) return;
    if (ts.isParameter(prop)) return binding(prop);
    if (ts.isShorthandPropertyAssignment(prop))
      return binding(checker.getShorthandAssignmentValueSymbol(prop)?.declarations?.[0]);
    return kind(prop.initializer) ?? annotated(prop.type);
  }

  function infer(node) {
    if (edges.has(node)) return edges.get(node);
    if (ts.isIdentifier(node)) return binding(declaration(node));
    if (ts.isConditionalExpression(node)) return kind(node.whenTrue) ?? kind(node.whenFalse);
    if (ts.isBinaryExpression(node) && [ts.SyntaxKind.QuestionQuestionToken, ts.SyntaxKind.BarBarToken]
      .includes(node.operatorToken.kind)) return kind(node.left) ?? kind(node.right);
    if (ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node)) {
      const name = property(node);
      return lookup(kind(node.expression), name) ?? localMember(node.expression, name);
    }
    if (isFunction(node)) return returned(node);
    if (ts.isNewExpression(node) && node.expression.text === 'Proxy') return annotated(node.arguments?.[0]?.type);
    if (ts.isCallExpression(node) || ts.isNewExpression(node)) {
      const callee = kind(node.expression);
      if (callee === 'factory') return 'client';
      if (callee === 'method:transaction' && !node.arguments?.length) return 'transaction';
      if (dbCallbacks.has(callee) && node.arguments?.length && kind(node.arguments[0]) === 'factory')
        return 'client';
      if (callee?.startsWith('method:') && operations.has(callee.slice(7))) {
        return /^(selectFrom|insertInto|replaceInto|updateTable|deleteFrom|mergeInto)$/.test(callee.slice(7))
          ? 'builder' : 'drizzle-builder';
      }
      if (callee === 'raw') return 'statement';
      const name = property(node.expression);
      if (!name) return;
      const receiver = kind(node.expression.expression);
      if (name === 'bind') return receiver;
      if (isBuilder(receiver) && !/^(execute.*|stream|then|catch|finally|compile|toSQL|run|all|get|valuesList)$/.test(name))
        return receiver;
      if (receiver === 'transaction' && ['setIsolationLevel', 'setAccessMode'].includes(name)) return 'transaction';
      if (receiver === 'client' && name === 'connection') return 'transaction';
      if (receiver === 'client' && ['withSchema', 'withPlugin', 'withoutPlugins', '$withAuth', 'with', 'withRecursive',
        'getConnection', 'promise'].includes(name)) return 'client';
    }
    if (ts.isTaggedTemplateExpression(node) && kind(node.tag) === 'sql') return 'statement';
  }

  function table(arg) {
    arg = unwrap(arg);
    if (!arg) return '<dynamic>';
    const literal = text(localValue(arg));
    if (literal) return literal.trim().split(/\s+/)[0] || '<dynamic>';
    const id = kind(arg);
    const name = id?.startsWith('table:') ? id.slice(6) : property(arg) ?? arg.text;
    return tables.get(name) ?? name ?? '<dynamic>';
  }

  function operation(node) {
    const fn = node.expression;
    const role = kind(fn);
    const arg = unwrap(node.arguments[0]);
    const location = fn.name ?? fn.argumentExpression ?? fn;
    function emit(op, name) {
      results.operations.push({line: lineOf(location), owner: ownerOf(node), op, table: name});
    }
    if (role === 'join') return emit('JOIN', table(arg));
    if (role === 'dialect' && ts.isNewExpression(node)) return; // configuring the driver with its pool
    if (role === 'method:transaction') return emit('TRANSACTION', '<connection>');
    if (role?.startsWith('find:')) {
      const name = role.slice(5);
      return emit('SELECT', tables.get(name) ?? name);
    }
    const verb = role?.startsWith('method:') ? role.slice(7) : undefined;
    if (operations.has(verb)) {
      const from = node.parent;
      const select = verb.startsWith('select') && verb !== 'selectFrom';
      const target = select ? (property(from) === 'from' && ts.isCallExpression(from.parent)
        ? from.parent.arguments[0] : undefined) : arg;
      return emit(operations.get(verb), table(target));
    }
    const statement = property(fn) === 'execute' && kind(fn.expression) === 'statement';
    const bindingMethod = property(fn) === 'bind' && isHandle(kind(fn.expression));
    if (!statement && !bindingMethod && role !== 'factory' && !localCallee(node) &&
        node.arguments.some(a => kind(a) === 'client' || connectionFields(a)?.size) &&
        !dbCallbacks.has(role) && !(ts.isIdentifier(fn) && declaration(fn) && ts.isParameter(declaration(fn)))) {
      emit('PASS', '<connection>');
    }
    if (!statement && !['query', 'execute', 'executeQuery'].includes(verb)) return;
    if (verb === 'query' && arg && isFunction(localValue(arg))) return; // count its client calls instead
    const value = localValue(statement ? fn.expression : arg);
    const sql = text(value) ?? value?.template?.head?.text ?? text(value?.template) ?? text(value?.arguments?.[0]);
    const match = sql?.match(/^\s*(select\b[\s\S]*?\bfrom|delete\s+from|insert\s+into|update|replace\s+into)\s+[\x60"]?([\w.]+)/i);
    emit(match ? match[1].split(/\s+/)[0].toUpperCase() : 'SQL', match?.[2] ?? '<dynamic>');
  }

  const hidden = p => p?.name && (ts.isPrivateIdentifier(p.name) || p.modifiers?.some(m =>
    m.kind === ts.SyntaxKind.PrivateKeyword || m.kind === ts.SyntaxKind.ProtectedKeyword));
  const checking = new Set();
  function leaks(expr) {
    expr = unwrap(expr);
    if (!expr || checking.has(expr)) return false;
    checking.add(expr);
    try {
      if (ts.isIdentifier(expr) && isHandle(kind(expr))) return true;
      const value = localValue(expr);
      if (ts.isObjectLiteralExpression(value) || ts.isClassLike(value)) {
        // JavaScript constructors can create a public field without a declaration.
        if (ts.isClassLike(value)) for (const name of clientFields.get(value) ?? [])
          if (!hidden(classField(value, name))) return true;
        return (value.properties ?? value.members).some(p => {
          if (hidden(p)) return false;
          if (ts.isShorthandPropertyAssignment(p)) {
            const decl = checker.getShorthandAssignmentValueSymbol(p)?.declarations?.[0];
            return isHandle(binding(decl)) || leaks(decl?.initializer);
          }
          if (ts.isConstructorDeclaration(p)) return p.parameters.some(param =>
            ts.isParameterPropertyDeclaration(param, p) &&
            !hidden(param) &&
            isHandle(binding(param)));
          if (ts.isMethodDeclaration(p) || ts.isGetAccessorDeclaration(p)) return returned(p);
          return leaks(p.initializer ?? p.expression);
        });
      }
      if (ts.isArrayLiteralExpression(value)) return value.elements.some(leaks);
      return isHandle(kind(value));
    } finally {
      checking.delete(expr);
    }
  }

  function checkExport(node) {
    const report = name => results.exports.push({line: lineOf(node), name});
    if (ts.isExportDeclaration(node) && !node.isTypeOnly) {
      const clause = node.exportClause;
      if (!clause || ts.isNamespaceExport(clause)) {
        if (edges.has(node)) report(clause?.name.text ?? '*');
        return;
      }
      for (const part of clause.elements) {
        if (part.isTypeOnly) continue;
        const name = part.propertyName ?? part.name;
        const decl = node.moduleSpecifier ? null : checker.getExportSpecifierLocalTargetSymbol(part)?.declarations?.[0];
        const exposed = node.moduleSpecifier ? lookup(edges.get(node), name.text) : binding(decl);
        if (isHandle(exposed) || leaks(decl?.initializer)) report(part.name.text);
      }
    } else if (ts.isExportAssignment(node) && leaks(node.expression)) report('default');
    else if (ts.isVariableStatement(node) && exported(node)) {
      for (const decl of node.declarationList.declarations)
        if (leaks(decl.initializer)) report(decl.name.getText(source));
    } else if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) && exported(node) && leaks(node)) {
      report(node.name?.text ?? 'default');
    } else if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
               /^(module\.exports(?:$|\.)|exports\.)/.test(node.left.getText(source)) && leaks(node.right)) {
      report(node.left.getText(source));
    }
  }

  function localFunction(expr) {
    const fn = localValue(expr);
    if (!fn) return;
    if (isFunction(fn)) return fn;
    const name = property(fn);
    if (!name) return;
    const object = localValue(fn.expression);
    const members = ts.isObjectLiteralExpression(object) ? object.properties :
      object.kind === ts.SyntaxKind.ThisKeyword ? ts.findAncestor(fn, ts.isClassLike)?.members : undefined;
    const m = members?.find(p => p.name?.text === name);
    if (m && ts.isMethodDeclaration(m)) return m;
    return m?.initializer && isFunction(m.initializer) ? m.initializer : undefined;
  }

  function localCallee(node) {
    if (!ts.isNewExpression(node)) return localFunction(node.expression);
    const value = localValue(node.expression);
    const cls = ts.isIdentifier(value) ? declaration(value) : value;
    if (cls && ts.isClassLike(cls)) return cls.members.find(m => ts.isConstructorDeclaration(m) && m.body);
  }

  // Keep provenance on individual fields. A neighbouring Map.delete() is unrelated.
  function connectionFields(expr) {
    const value = localValue(expr);
    if (ts.isIdentifier(value)) return clientFields.get(declaration(value));
    if (!ts.isObjectLiteralExpression(value)) return;
    const names = new Set();
    for (const entry of value.properties) {
      const name = entry.name?.text;
      if (!name) continue;
      const role = ts.isShorthandPropertyAssignment(entry)
        ? binding(checker.getShorthandAssignmentValueSymbol(entry)?.declarations?.[0])
        : kind(entry.initializer);
      if (role === 'client') names.add(name);
      else names.delete(name);
    }
    return names;
  }

  function bindFields(owner, fields) {
    const known = clientFields.get(owner) ?? new Set();
    const previousSize = known.size;
    for (const name of fields) known.add(name);
    fieldCount += known.size - previousSize;
    clientFields.set(owner, known);
  }

  // Propagate bindings monotonically. A helper can precede its caller, have erased types,
  // or receive a connection through several other functions declared in this file.
  function bindCall(node) {
    const assign = (parameter, role) => {
      if (parameter && !parameters.has(parameter)) parameters.set(parameter, role);
    };
    const fn = localCallee(node);
    if (fn) node.arguments.forEach((arg, i) => {
      const param = fn.parameters[i];
      if (!param) return;
      const fields = connectionFields(arg);
      if (fields?.size) bindFields(param, fields);
      const role = kind(arg);
      if (role === 'client' || role === 'expression') assign(fn.parameters[i], role);
      // A sorting helper that only decorates a caller's builder grants no new DB capability.
      if (isBuilder(role)) assign(fn.parameters[i], 'borrowed-builder');
    });
    const role = kind(node.expression);
    if (dbCallbacks.has(role)) assign(localFunction(node.arguments[0])?.parameters[0], 'client');
    const name = property(node.expression);
    if (!name) return;
    const receiver = kind(node.expression.expression);
    if (receiver === 'client' && (name === 'with' || name === 'withRecursive'))
      assign(localFunction(node.arguments[1])?.parameters[0], 'client');
    if ((isBuilder(receiver) && (builderCallbacks.has(name) || joins.test(name))) ||
        (receiver === 'client' && name === 'selectFrom')) {
      for (const arg of node.arguments) assign(localFunction(arg)?.parameters[0], 'expression');
    }
  }

  walk(source, node => {
    if ((ts.isCallExpression(node) || ts.isNewExpression(node)) && node.arguments?.length) calls.push(node);
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
        property(node.left) && node.left.expression.kind === ts.SyntaxKind.ThisKeyword) {
      const member = enclosingMember(node);
      if (member && ts.isConstructorDeclaration(member))
        assignments.push({cls: member.parent, name: property(node.left), value: node.right});
    }
  });
  let previous;
  do {
    previous = parameters.size + fieldCount;
    cache.clear();
    calls.forEach(bindCall);
    for (const {cls, name, value} of assignments)
      if (kind(value) === 'client') bindFields(cls, [name]);
  } while (parameters.size + fieldCount !== previous);
  walk(source, node => {
    if (ts.isCallExpression(node) || (ts.isNewExpression(node) && node.arguments?.length)) operation(node);
    checkExport(node);
  });

  // Classify helpers by their definitions, never by an allowlist of exported names.
  const safe = helpers.get('adapter:' + row.path);
  if (safe) {
    const isScalar = node => node && (ts.isStringLiteralLike(node) || ts.isNumericLiteral(node) ||
      (ts.isPrefixUnaryExpression(node) && node.operator === ts.SyntaxKind.MinusToken && ts.isNumericLiteral(node.operand)) ||
      [ts.SyntaxKind.TrueKeyword, ts.SyntaxKind.FalseKeyword, ts.SyntaxKind.NullKeyword].includes(node.kind));
    function isLiteralData(expr) {
      const value = unwrap(expr);
      if (!value || isScalar(value)) return !!value;
      if (ts.isArrayLiteralExpression(value)) return value.elements.every(isLiteralData);
      // An empty object can stand in for an opaque client. Require explicit data fields.
      return ts.isObjectLiteralExpression(value) && value.properties.length > 0 &&
        value.properties.every(p => ts.isPropertyAssignment(p) && !ts.isComputedPropertyName(p.name) &&
          isLiteralData(p.initializer));
    }
    function isErrorClass(node) {
      const seen = new Set();
      while (!seen.has(node)) {
        seen.add(node);
        const base = node.heritageClauses?.find(c => c.token === ts.SyntaxKind.ExtendsKeyword)?.types[0]?.expression;
        if (!base || !ts.isIdentifier(base)) return false;
        const parent = declaration(base);
        if (!parent) return base.text === 'Error';
        if (!ts.isClassDeclaration(parent) || leaks(parent)) return false;
        node = parent;
      }
      return false;
    }
    const remember = (name, value) => {
      const fn = localFunction(value);
      if (name && fn && !returned(fn)) safe.add(name);
    };
    for (const stmt of source.statements) {
      if (exported(stmt) && ts.isFunctionDeclaration(stmt)) remember(stmt.name?.text, stmt);
      if (exported(stmt) && ts.isVariableStatement(stmt)) {
        for (const d of stmt.declarationList.declarations) {
          remember(d.name.text, d.initializer);
          if (d.name.text && (stmt.declarationList.flags & ts.NodeFlags.Const) && isLiteralData(d.initializer))
            safe.add(d.name.text);
        }
      }
      // A merged namespace can add arbitrary values to a literal enum.
      if (exported(stmt) && ts.isEnumDeclaration(stmt) && checker.getSymbolAtLocation(stmt.name)?.declarations?.length === 1 &&
          stmt.members.every(m => !ts.isComputedPropertyName(m.name) && (!m.initializer || isScalar(unwrap(m.initializer)))))
        safe.add(stmt.name.text);
      if (exported(stmt) && ts.isClassDeclaration(stmt) && stmt.name && isErrorClass(stmt) && !leaks(stmt))
        safe.add(stmt.name.text);
      if (ts.isExportDeclaration(stmt) && !stmt.moduleSpecifier && stmt.exportClause && ts.isNamedExports(stmt.exportClause))
        for (const e of stmt.exportClause.elements) remember(e.name.text, e.propertyName ?? e.name);
    }
  }
}

function forwardHelpers(files, helpers) {
  let changed;
  do {
    changed = false;
    for (const {edges, row} of files) {
      const safe = helpers.get('adapter:' + row.path);
      for (const [node, role] of edges) {
        const via = helpers.get(role);
        if (!via || !ts.isExportDeclaration(node) || node.isTypeOnly) continue;
        const count = safe.size;
        if (!node.exportClause) {
          for (const name of via) if (name !== 'default') safe.add(name);
        } else if (ts.isNamedExports(node.exportClause)) {
          for (const e of node.exportClause.elements)
            if (!e.isTypeOnly && via.has((e.propertyName ?? e.name).text)) safe.add(e.name.text);
        }
        if (count !== safe.size) changed = true;
      }
    }
  } while (changed);
}

export function databaseCollector(options) {
  const adapters = new Set(options.adapters);
  const tables = new Map();
  const files = [];
  return {
    collect(source, row, references) {
      row.database = {operations: [], exports: []};
      const edges = new Map();
      for (const [node, item] of references) {
        if (adapters.has(item.resolved)) {
          edges.set(node, /\/tables\.[cm]?[jt]sx?$/.test(item.resolved) ? 'tables' : 'adapter:' + item.resolved);
        } else if (!item.resolved && item.spec) {
          const spec = item.spec.split('?', 1)[0];
          const pkg = spec.split('/').slice(0, spec.startsWith('@') ? 2 : 1).join('/');
          if (options.packages.includes(pkg)) {
            item.dbPackage = spec;
            item.dbRoot = pkg;
            edges.set(node, 'driver');
          }
        }
      }
      if (adapters.has(row.path)) {
        for (const stmt of source.statements) {
          if (!ts.isVariableStatement(stmt)) continue;
          for (const {name, initializer: init} of stmt.declarationList.declarations) {
            if (!init || !ts.isCallExpression(init) || !/^(mysql|pg|sqlite)Table$/.test(init.expression.text)) continue;
            const table = text(init.arguments[0]);
            if (table) tables.set(name.text, tables.has(name.text) && tables.get(name.text) !== table ? null : table);
          }
        }
      }
      if (edges.size || adapters.has(row.path)) files.push({source, row, edges});
    },
    finish() {
      if (!files.length) return;
      const checker = symbols(files);
      const helpers = new Map([...adapters].map(path => ['adapter:' + path, new Set()]));
      const infrastructure = files.filter(f => adapters.has(f.row.path));
      for (const file of infrastructure) analyze(file, checker, tables, helpers);
      forwardHelpers(infrastructure, helpers);
      for (const file of files) if (!adapters.has(file.row.path)) analyze(file, checker, tables, helpers);
    },
  };
}
