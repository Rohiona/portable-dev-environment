#!/usr/bin/env node
// 入力: ルート、外部扱いのパスと inputs。{path, skip: true} は参照先の候補のみ。
// 出力: stdout の JSON 配列（入力と同順）。構文エラー時は stderr に「パス:行: 内容」を書き、
//       exitCode=2 で何も出力しない。
import { createHash } from 'node:crypto';
import { text as readText } from 'node:stream/consumers';
import ts from 'typescript';
import { createResolver } from './resolve.mjs';
import { databaseCollector } from './database.mjs';

const MODULE_OWNER = '<module>';
const ANONYMOUS = '<anonymous>';
const LOOP_KINDS = new Map([
  [ts.SyntaxKind.ForStatement, 'for'],
  [ts.SyntaxKind.ForOfStatement, 'for...of'],
  [ts.SyntaxKind.ForInStatement, 'for...in'],
  [ts.SyntaxKind.WhileStatement, 'while'],
  [ts.SyntaxKind.DoStatement, 'do while'],
]);
const SHORT_CIRCUIT_OPERATORS = new Set([
  ts.SyntaxKind.AmpersandAmpersandToken,
  ts.SyntaxKind.BarBarToken,
  ts.SyntaxKind.QuestionQuestionToken,
]);

// ---- ノード判定 ----

// 本体を持つ関数のみ対象（オーバーロード宣言や abstract メソッドは除く）。
const isFunctionNode = (node) =>
  (ts.isFunctionDeclaration(node) || ts.isFunctionExpression(node) || ts.isArrowFunction(node) ||
    ts.isMethodDeclaration(node) || ts.isConstructorDeclaration(node) || ts.isAccessor(node)) &&
  node.body !== undefined;

const isForAwait = (node) => ts.isForOfStatement(node) && node.awaitModifier !== undefined;

const isAwaitUsing = (node) =>
  ts.isVariableDeclarationList(node) && (node.flags & ts.NodeFlags.BlockScoped) === ts.NodeFlags.AwaitUsing;

function isBranch(node) {
  if (ts.isBinaryExpression(node)) return SHORT_CIRCUIT_OPERATORS.has(node.operatorToken.kind);
  return ts.isIfStatement(node) || ts.isConditionalExpression(node) || ts.isSwitchStatement(node) ||
    ts.isCatchClause(node) || LOOP_KINDS.has(node.kind);
}

function deepensNesting(node) {
  // else if は親の if と同じ深さとして扱う。
  if (ts.isIfStatement(node)) return !(ts.isIfStatement(node.parent) && node.parent.elseStatement === node);
  return ts.isTryStatement(node) || ts.isSwitchStatement(node) || LOOP_KINDS.has(node.kind);
}

// clock.now() / deps.clock.now() のように、clock という名前の受け手に対する now() 呼び出し。
function isClockRead(node) {
  if (!ts.isCallExpression(node) || !ts.isPropertyAccessExpression(node.expression)) return false;
  const { expression: receiver, name } = node.expression;
  if (name.text !== 'now') return false;
  if (ts.isIdentifier(receiver)) return receiver.text === 'clock';
  return ts.isPropertyAccessExpression(receiver) && receiver.name.text === 'clock';
}

// ---- await するループ ----

// 繰り返し評価される部分。for の初期化と for-of/in の右辺は一度しか評価されないので含めない。
function repeatedParts(loop) {
  if (ts.isForStatement(loop)) return [loop.condition, loop.incrementor, loop.statement];
  if (ts.isForOfStatement(loop) || ts.isForInStatement(loop)) return [loop.initializer, loop.statement];
  return [loop.expression, loop.statement]; // while / do while
}

// 関数境界を越えずに await（for await・await using を含む）があるか。
function containsAwait(node) {
  if (node === undefined || isFunctionNode(node)) return false;
  if (ts.isAwaitExpression(node) || isForAwait(node) || isAwaitUsing(node)) return true;
  return ts.forEachChild(node, containsAwait) ?? false;
}

const awaitsRepeatedly = (loop) => isForAwait(loop) || repeatedParts(loop).some(containsAwait);
const loopKind = (loop) => (isForAwait(loop) ? 'for await...of' : LOOP_KINDS.get(loop.kind));

// ---- 正規化ハッシュ ----

// 「ノード種別・末端の字句」の組を順に走査した SHA-256。空白とコメントは字句に現れないため無視され、
// 文字列リテラルは 1 つの字句なので内部の空白は保持される。
function hashSyntax(node, sourceFile) {
  const hash = createHash('sha256');
  const walk = (current) => {
    const lexeme = ts.isToken(current) ? current.getText(sourceFile) : '';
    hash.update(JSON.stringify([ts.SyntaxKind[current.kind], lexeme]));
    current.getChildren(sourceFile).filter((child) => !ts.isJSDoc(child)).forEach(walk);
  };
  walk(node);
  return hash.digest('hex');
}

// ---- owner（位置情報に依存しない識別子） ----

const nameText = (name) =>
  (name && !ts.isComputedPropertyName(name) && !ts.isBindingPattern(name) ? name.text : null);

// 代入先の変数名・プロパティ名（const f = ..., { key: ... }, クラスフィールド, a.b = ...）。
function assignedName(node) {
  let child = node;
  while (ts.isParenthesizedExpression(child.parent)) child = child.parent;
  const parent = child.parent;
  if (ts.isVariableDeclaration(parent) || ts.isPropertyAssignment(parent) || ts.isPropertyDeclaration(parent)) {
    return parent.initializer === child ? nameText(parent.name) : null;
  }
  const isAssignment = ts.isBinaryExpression(parent) &&
    parent.operatorToken.kind === ts.SyntaxKind.EqualsToken && parent.right === child;
  if (!isAssignment) return null;
  if (ts.isIdentifier(parent.left)) return parent.left.text;
  return ts.isPropertyAccessExpression(parent.left) ? nameText(parent.left.name) : null;
}

// 匿名コールバック: 呼び出し先の式のハッシュと引数位置で識別する。
function callbackTag(node, sourceFile) {
  const call = node.parent;
  if (!ts.isCallExpression(call) && !ts.isNewExpression(call)) return null;
  const index = call.arguments?.indexOf(node) ?? -1;
  if (index < 0) return null;
  return `<callback:${hashSyntax(call.expression, sourceFile).slice(0, 12)}#${index}>`;
}

// owner に積む識別子。クラス・名前の付いたオブジェクト・関数以外は null。
function ownerSegment(node, sourceFile) {
  if (ts.isObjectLiteralExpression(node)) return assignedName(node);
  if (ts.isClassLike(node)) return nameText(node.name) ?? assignedName(node) ?? ANONYMOUS;
  if (!isFunctionNode(node)) return null;
  if (ts.isConstructorDeclaration(node)) return 'constructor';
  if (ts.isFunctionExpression(node) || ts.isArrowFunction(node)) {
    return nameText(node.name) ?? assignedName(node) ?? callbackTag(node, sourceFile) ?? ANONYMOUS;
  }
  return nameText(node.name) ?? ANONYMOUS;
}

// ---- 依存（import） ----

// 型専用を除いた静的 import の束縛数。
function countValueBindings(clause) {
  if (clause === undefined || clause.isTypeOnly) return 0;
  const { name, namedBindings } = clause;
  let named = 0;
  if (namedBindings !== undefined) {
    named = ts.isNamespaceImport(namedBindings)
      ? 1
      : namedBindings.elements.filter((element) => !element.isTypeOnly).length;
  }
  return (name ? 1 : 0) + named;
}

// 依存を表すノードなら {target: 指定子の式, values} を返す。values は静的 import 以外では常に 0。
function dependencyOf(node) {
  if (ts.isImportDeclaration(node)) {
    return { target: node.moduleSpecifier, values: countValueBindings(node.importClause) };
  }
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    return { target: node.moduleReference.expression, values: node.isTypeOnly ? 0 : 1 };
  }
  if (ts.isExportDeclaration(node) && node.moduleSpecifier !== undefined) {
    return { target: node.moduleSpecifier, values: 0 };
  }
  if (ts.isImportTypeNode(node)) {
    const target = ts.isLiteralTypeNode(node.argument) ? node.argument.literal : node.argument;
    return { target, values: 0 };
  }
  if (!ts.isCallExpression(node) || !node.arguments.length) return null;
  const isRequire = ts.isIdentifier(node.expression) && node.expression.text === 'require';
  return node.expression.kind === ts.SyntaxKind.ImportKeyword || isRequire
    ? { target: node.arguments[0], values: 0 }
    : null;
}

// ---- ファイル単位の抽出 ----

// 関数（またはモジュール直下）ごとの集計枠。関数境界で深さとループ状態がリセットされる。
function createFrame(outermost) {
  const frame = {
    branches: 0, nesting: 0, clockReads: 0, depth: 0, insideAwaitingLoop: false,
    ownLines: new Set(),    // 自身のノードが始まる・終わる行
    nestedLines: new Set(), // 直下にネストした関数が占める行
  };
  frame.outermost = outermost ?? frame;
  return frame;
}

// 末尾の改行の後ろにできる空行は数えない。
function countLines(sourceFile) {
  const starts = sourceFile.getLineStarts();
  return starts.at(-1) === sourceFile.text.length ? starts.length - 1 : starts.length;
}

function extractFile(path, sourceFile, resolveImport, database) {
  const references = database && new Map();
  const lineOf = (position) => sourceFile.getLineAndCharacterOfPosition(position).line + 1;
  const firstLine = (node) => lineOf(node.getStart(sourceFile));
  const imports = [];
  const loops = [];
  const functions = [];
  const owner = [];
  const moduleFrame = createFrame(null);
  let frame = moduleFrame;

  const collectImport = (node) => {
    if (!resolveImport) return;
    const dependency = dependencyOf(node);
    if (dependency === null) return;
    const { target, values } = dependency;
    const entry = { spec: ts.isStringLiteralLike(target) ? target.text : null, line: firstLine(node), values };
    if (entry.spec === null) entry.expression = hashSyntax(target, sourceFile);
    else Object.assign(entry, resolveImport(entry.spec, entry.line));
    imports.push(entry);
    references?.set(node, entry);
  };

  const visitFunction = (node) => {
    const [first, last] = [firstLine(node), lineOf(node.getEnd())];
    for (let line = first; line <= last; line += 1) frame.nestedLines.add(line);
    const outer = frame;
    frame = createFrame(outer === moduleFrame ? null : outer.outermost);
    frame.ownLines.add(first).add(last);
    const record = { name: owner.at(-1), owner: [...owner], line: first };
    functions.push(record); // 入る時点で積み、出力をソース順にする
    ts.forEachChild(node, visit);
    // ネストした関数だけが占める行を除く（外側のコードと同居する行は残す）。
    const nestedOnly = [...frame.nestedLines].filter((line) => !frame.ownLines.has(line)).length;
    const { branches, nesting, clockReads } = frame;
    Object.assign(record, { lines: last - first + 1 - nestedOnly, branches, nesting, clockReads });
    frame = outer;
  };

  const visitInFrame = (node) => {
    frame.ownLines.add(firstLine(node)).add(lineOf(node.getEnd()));
    if (isClockRead(node)) frame.outermost.clockReads += 1;
    if (isBranch(node)) frame.branches += 1;
    // 同じ関数内で入れ子の場合は、一番外側のループだけを報告する。
    const reportsLoop = LOOP_KINDS.has(node.kind) && !frame.insideAwaitingLoop && awaitsRepeatedly(node);
    if (reportsLoop) {
      loops.push({ kind: loopKind(node), line: firstLine(node), owner: owner.length > 0 ? [...owner] : [MODULE_OWNER] });
      frame.insideAwaitingLoop = true;
    }
    const deepens = deepensNesting(node);
    if (deepens) {
      frame.depth += 1;
      frame.nesting = Math.max(frame.nesting, frame.depth);
    }
    ts.forEachChild(node, visit);
    if (deepens) frame.depth -= 1;
    if (reportsLoop) frame.insideAwaitingLoop = false;
  };

  function visit(node) {
    collectImport(node);
    const segment = ownerSegment(node, sourceFile);
    if (segment !== null) owner.push(segment);
    if (isFunctionNode(node)) visitFunction(node);
    else visitInFrame(node);
    if (segment !== null) owner.pop();
  }

  ts.forEachChild(sourceFile, visit);
  const row = { path, lines: countLines(sourceFile), imports, loops, functions };
  database?.collect(sourceFile, row, references);
  return row;
}

function unparenthesized(node) {
  while (ts.isParenthesizedExpression(node)) node = node.expression;
  return node;
}

function literal(node) {
  if (ts.isPrefixUnaryExpression(node)) {
    return (node.operator === ts.SyntaxKind.MinusToken || node.operator === ts.SyntaxKind.PlusToken) &&
      ts.isNumericLiteral(unparenthesized(node.operand));
  }
  return ts.isStringLiteralLike(node) || ts.isNumericLiteral(node) ||
    node.kind === ts.SyntaxKind.TrueKeyword || node.kind === ts.SyntaxKind.FalseKeyword ||
    ts.isArrayLiteralExpression(node) || ts.isObjectLiteralExpression(node);
}

// Keep counts and rule decisions on the same AST. A nested assertion on a property
// does not apply to the enclosing object.
function constants(source) {
  if (source.isDeclarationFile || !/\.(?:ts|tsx|mts|cts)$/.test(source.fileName)) return [];
  const results = [];
  for (const stmt of source.statements) {
    if (!ts.isVariableStatement(stmt) ||
        (stmt.declarationList.flags & ts.NodeFlags.BlockScoped) !== ts.NodeFlags.Const ||
        stmt.modifiers?.some(m => m.kind === ts.SyntaxKind.DeclareKeyword)) continue;
    for (const decl of stmt.declarationList.declarations) {
      if (!ts.isIdentifier(decl.name) || !/^[A-Z][A-Z0-9_]*$/.test(decl.name.text) || !decl.initializer) continue;
      let expr = unparenthesized(decl.initializer);
      let state = 'missing';
      if (ts.isSatisfiesExpression(expr)) {
        state = 'satisfies';
        expr = unparenthesized(expr.expression);
      }
      if (ts.isAsExpression(expr) || ts.isTypeAssertionExpression(expr)) {
        const type = expr.type;
        state = ts.isTypeReferenceNode(type) && ts.isIdentifier(type.typeName) && type.typeName.text === 'const'
          ? 'asserted' : 'other-assertion';
        expr = unparenthesized(expr.expression);
      }
      if (decl.type) state = 'typed';
      if (!literal(expr)) continue;
      const line = source.getLineAndCharacterOfPosition(decl.name.getStart(source)).line + 1;
      results.push({name: decl.name.text, line, state});
    }
  }
  return results;
}

// ---- エントリポイント ----

function syntaxErrors(path, sourceFile) {
  return sourceFile.parseDiagnostics.map((diagnostic) => {
    const line = sourceFile.getLineAndCharacterOfPosition(diagnostic.start ?? 0).line + 1;
    return `${path}:${line}: ${ts.flattenDiagnosticMessageText(diagnostic.messageText, ' ')}`;
  });
}

try {
  const project = JSON.parse(await readText(process.stdin));
  const forFile = project.resolveImports === false ? undefined : createResolver(project);
  const results = [];
  // DB に関係するファイルだけ名前の照合が終わるまで保持する。
  const database = project.database && databaseCollector(project.database);
  for (const { path, text, skip, constantsOnly } of project.inputs) {
    if (skip) continue;
    const sourceFile = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true);
    const errors = syntaxErrors(path, sourceFile);
    if (errors.length) throw new Error(errors.join('\n'));
    const row = constantsOnly ? {path, constantsOnly} : extractFile(path, sourceFile, forFile?.(path), database);
    if (project.checkConstants) row.constants = constants(sourceFile);
    results.push(row);
  }
  database?.finish();
  process.stdout.write(`${JSON.stringify(results)}\n`);
} catch (error) {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 2;
}
