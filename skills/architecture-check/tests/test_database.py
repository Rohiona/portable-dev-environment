"""Database boundaries, using only invented source files and the real checker."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CHECK = Path(__file__).resolve().parents[1] / "scripts/check.py"
LAYERS = {
    "view": ["view", "store/repository"],
    "store/repository": ["store/kysely", "store/drizzle"],
    "store/kysely": ["store/kysely"],
    "store/drizzle": ["store/drizzle"],
}
CLIENT = "import {db as conn, tables} from '../store/drizzle/client.ts';\n"
WRAPPER = "import q from '../store/kysely/index.ts';\n"


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("store/drizzle/client.ts", """
            export const db = {};
            export const nightSky = mysqlTable("night_sky", {});
            export const tables = { nightSky };
        """)
        self.write("store/kysely/index.ts", "export default {};")
        self.policy = {"source": "src", "layers": LAYERS}

    def write(self, path, text):
        target = self.root / "src" / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(text)

    def run_cli(self, *args):
        config = self.root / "policy.json"
        config.write_text(json.dumps(self.policy))
        return subprocess.run([sys.executable, "-B", str(CHECK), str(self.root),
                               "--json", "--config", str(config), *args],
                              text=True, capture_output=True)

    def rows(self, *args):
        result = self.run_cli(*args)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual(result.returncode, int(any(r["severity"] == "error" for r in rows)))
        return [r["key"] for r in rows if r["rule"].startswith("db-")]

    def ops(self):
        result = self.run_cli()
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return [[r["owner"], *r["key"][2:]] for r in json.loads(result.stdout) if r["rule"] == "db-operation"]

    def repository_source(self, source):
        self.write("store/repository/example.ts", (CLIENT + WRAPPER).replace("../store", "..") + source)

    def test_exports_caller_sql(self):
        self.repository_source("export const run = (text: string) => conn.execute(text);")
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", "run"]])

    def test_exports_caller_raw_sql(self):
        self.repository_source("""
            import {sql as statement} from 'drizzle-orm';
            export async function run(text: string) {
              const input = text;
              const raw = statement.raw(input);
              await conn.execute(raw);
            }
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", "run"]])

    def test_exports_caller_builder(self):
        self.repository_source("""
            import type {RawBuilder} from 'kysely';
            export const run = (part: RawBuilder<unknown>) => q.query(db => part.execute(db));
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", "run"]])

    def test_exports_caller_raw_builder(self):
        self.repository_source("""
            import {sql as statement} from 'kysely';
            export const run = (text: string) => q.query(db => statement.raw(text).execute(db));
            export function repeat(text: string) {
              const input = text;
              const command = statement.raw(input);
              return q.query(db => command.execute(db));
            }
            export const fixed = (label: string) => q.query(db => statement.raw("SELECT 1").execute(db));
            export const bound = (id: number) =>
              q.query(db => statement`SELECT * FROM stars WHERE id=${id}`.execute(db));
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", name]
                                       for name in ("run", "repeat")])

    def test_exports_destructured_caller_sql(self):
        self.repository_source("""
            import {sql} from 'kysely';
            export const run = ({text}: {text: string}) => q.query(db => sql.raw(text).execute(db));
            export function renamed({text: query}: {text: string}) {
              const input = query;
              return q.query(db => sql.raw(input).execute(db));
            }
            export const bound = ({text}: {text: string}) =>
              q.query(db => sql`SELECT * FROM stars WHERE name=${text}`.execute(db));
            export const fixed = ({text}: {text: string}) => q.query(db => {
              const text = "SELECT 1";
              return sql.raw(text).execute(db);
            });
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", name]
                                       for name in ("run", "renamed")])

    def test_exports_raw_sql_in_template(self):
        self.repository_source("""
            import {sql as statement} from 'kysely';
            export const run = (t: string) => q.query(db => statement`${statement.raw(t)}`.execute(db));
            export const nested = (t: string) => {
              const fragment = statement.raw(t);
              const clause = statement`WHERE ${fragment}`;
              return conn.execute(statement`SELECT * FROM stars ${clause}`);
            };
            export const bound = (id: number) => q.query(db =>
              statement`SELECT * FROM ${statement.raw("stars")} WHERE id=${id}`.execute(db));
            export const sorted = (desc: boolean) => q.query(db =>
              statement`SELECT * FROM stars ORDER BY id ${statement.raw(desc ? "DESC" : "ASC")}`.execute(db));
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/example.ts", name]
                                       for name in ("run", "nested")])

    def test_local_object_client(self):
        self.write("view/route.ts", WRAPPER + """
            const wipe = async ({ db }: { db: any }) => { await db.deleteFrom("stars").execute() }
            export const run = () => q.query(db => wipe({ db }))
        """)
        self.assertEqual(self.ops(), [["wipe", "DELETE", "stars"]])

    def test_later_object_destructuring(self):
        self.write("view/route.ts", WRAPPER + """
            const wipe = async (ctx: any) => {
              const {db} = ctx;
              await db.deleteFrom("stars").execute();
              const alias = ctx;
              const {db: session, cache} = alias;
              cache.delete("unrelated");
              await session.deleteFrom("moons").execute();
            }
            export const run = () => q.query(db => wipe({db, cache: new Set()}));
        """)
        self.assertEqual(self.ops(), [["wipe", "DELETE", "stars"], ["wipe", "DELETE", "moons"]])

    def test_object_client_alias_and_unrelated_property(self):
        self.write("view/route.ts", WRAPPER + """
            const wipe = ({client: tx, cache}) => {
              cache.delete('local');
              return tx.deleteFrom("stars").execute();
            }
            const middle = params => wipe(params);
            export const run = () => q.query(db => {
              const options = {cache: new Set(), client: db};
              return middle(options);
            })
        """)
        self.assertEqual(self.ops(), [["wipe", "DELETE", "stars"]])

    def test_external_object_client(self):
        self.write("view/other.ts", "export const wipe = ({db}) => db.deleteFrom('stars').execute();")
        self.write("view/route.ts", WRAPPER + """
            import {wipe} from './other.ts';
            export const run = () => q.query(db => wipe({db}))
            wipe({db: new Set()});
        """)
        self.assertEqual(self.ops(), [["run", "PASS", "<connection>"]])

    def test_private_constructor_client(self):
        self.write("view/route.ts", WRAPPER + """
            class Store {
              constructor(private db: any) {}
              wipe() { return this.db.deleteFrom("stars").execute() }
            }
            export const run = () => q.query(db => new Store(db).wipe());
        """)
        self.assertEqual(self.ops(), [["Store.wipe", "DELETE", "stars"]])

    def test_constructor_assigns_client(self):
        self.write("view/route.ts", WRAPPER + """
            class Store {
              private db: any;
              static db = new Set();
              static clear() { this.db.delete("unrelated"); }
              constructor(db: any) { this.db = db; }
              wipe() { return this.db.deleteFrom("stars").execute() }
            }
            class Cache {
              private db: any;
              static db = q;
              static wipe() { return this.db.deleteFrom("moons").execute() }
              constructor(db: any) { this.db = db; }
              clear() { this.db.delete("unrelated"); }
            }
            new Cache(new Map()).clear();
            export const run = () => q.query(db => new Store(db).wipe());
        """)
        self.assertEqual(self.ops(), [["Store.wipe", "DELETE", "stars"], ["Cache.wipe", "DELETE", "moons"]])

    def test_constructor_assigns_destructured_client(self):
        self.write("view/route.ts", WRAPPER + """
            class Store {
              private session: any;
              private cache: any;
              constructor({db, cache}: any) { this.session = db; this.cache = cache; }
              wipe() { this.cache.delete("unrelated"); return this.session.deleteFrom("stars").execute() }
            }
            export const run = () => q.query(db => new Store({db, cache: new Map()}).wipe());
        """)
        self.assertEqual(self.ops(), [["Store.wipe", "DELETE", "stars"]])

    def test_destructuring_assigned_client_from_this(self):
        self.write("view/route.ts", WRAPPER + """
            class Store {
              private db: any;
              private cache = new Map();
              static db = new Set();
              constructor(connection: any) { this.db = connection; }
              wipe() {
                const {db, cache} = this;
                cache.delete("unrelated");
                return db.deleteFrom("stars").execute();
              }
              clear() {
                const self = this;
                const {db: session} = self;
                return session.deleteFrom("moons").execute();
              }
              static clear() { const {db} = this; db.delete("unrelated"); }
            }
            export const run = () => q.query(db => new Store(db).wipe());
        """)
        self.assertEqual(self.ops(), [["Store.wipe", "DELETE", "stars"], ["Store.clear", "DELETE", "moons"]])

    def test_dialect_setup_is_not_external_handoff(self):
        self.write("store/kysely/pool.ts", """
            import {Kysely, MysqlDialect as Dialect} from "kysely";
            import mysql from "mysql2";
            const pool = mysql.createPool({});
            const primary = new Kysely({dialect: new Dialect({pool})});
            const replica = new Kysely({dialect: new Dialect({pool: backup ?? pool})});
        """)
        self.assertEqual(self.rows(), [])

    def test_external_constructor_with_connection_is_handoff(self):
        self.write("view/external.ts", "export class MysqlDialect { constructor(options) {} }")
        self.write("view/work.ts", CLIENT + """
            import {MysqlDialect} from './external.ts';
            const run = () => new MysqlDialect({pool: conn});
        """)
        self.assertEqual(self.ops(), [["run", "PASS", "<connection>"]])

    def test_constant_reexport(self):
        self.write("store/kysely/helpers.ts", "export const MAX_ROWS = 100;")
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("""
            import {MAX_ROWS} from '../kysely/index.ts';
            export const LIMITS = {max: MAX_ROWS};
        """)
        self.assertEqual(self.rows(), [])

    def test_error_class_reexport(self):
        self.write("store/kysely/helpers.ts", "export class DuplicateError extends Error {}")
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {DuplicateError} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_array_constant_reexport(self):
        self.write("store/kysely/helpers.ts", """
            export const skyBands = ["red", "blue", ["green", null]] as const;
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("""
            import {skyBands} from '../kysely/index.ts';
            export const colors = {bands: skyBands};
        """)
        self.assertEqual(self.rows(), [])

    def test_object_constant_reexport(self):
        self.write("store/kysely/helpers.ts", """
            export const aperture = {low: 1, high: 10, units: {metric: true}} as const;
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {aperture as lens} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_enum_reexport(self):
        self.write("store/kysely/helpers.ts", """
            export enum Band { Red = "red", Blue = "blue" }
            export enum Exposure { Short, Medium, Long }
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {Band, Exposure} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_negative_literal_data_reexport(self):
        self.write("store/kysely/helpers.ts", """
            export const range = {x: [-1, 1], y: {low: -0.5}} as const;
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {range} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_negative_enum_reexport(self):
        self.write("store/kysely/helpers.ts", """
            export const enum Direction { Up = 1, Down = -1 }
            export enum Shift { Left = -1, Right = 1 }
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {Direction, Shift} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_indirect_error_class_reexport(self):
        self.write("store/kysely/helpers.ts", """
            class SkyError extends Error {}
            export class StarError extends SkyError {}
            export class FaintStar extends StarError {}
        """)
        self.write("store/kysely/index.ts", "export * from './helpers.ts';")
        self.repository_source("export {StarError, FaintStar} from '../kysely/index.ts';")
        self.assertEqual(self.rows(), [])

    def test_data_reexports_require_literal_values(self):
        self.write("store/kysely/helpers.ts", """
            import {db} from '../drizzle/client.ts';
            export const clients = ["blue", {nested: [db]}] as const;
            export const settings = {bands: ["red"], credentials: process.env.DB_PASSWORD} as const;
            export const handles = {db} as const;
            export const spread = ["red", ...db] as const;
            export const computed = {[db.key]: 1} as const;
            export enum Dynamic { Value = db.value() }
            export enum Extended { Blue }
            export namespace Extended { export const client = db; }
        """)
        names = ["clients", "settings", "handles", "spread", "computed", "Dynamic", "Extended"]
        self.repository_source("export {" + ", ".join(names) + "} from '../kysely/helpers.ts';")
        self.assertCountEqual([r[-1] for r in self.rows() if r[0] == "db-export"], names)

    def test_error_reexports_check_every_base(self):
        self.write("store/kysely/helpers.ts", """
            import {db} from '../drizzle/client.ts';
            class Exposed extends Error { session = db; }
            export class Inherited extends Exposed {}
            class Assigned extends Error {
              public session: any;
              constructor() { super(); this.session = db; }
            }
            export class Listed extends Assigned {}
            class Implicit extends Error { constructor() { super(); this.session = db; } }
            export class ExposedSession extends Implicit {}
            class Base extends Error {}
            export class Own extends Base { get client() { return db; } }
            class First extends Second {}
            export class Second extends First {}
        """)
        self.write("store/kysely/shadow.ts", """
            class Error {}
            export class Unknown extends Error {}
        """)
        self.repository_source("""
            export {Inherited, Listed, ExposedSession, Own, Second} from '../kysely/helpers.ts';
            export {Unknown} from '../kysely/shadow.ts';
        """)
        self.assertCountEqual([r[-1] for r in self.rows() if r[0] == "db-export"],
                              ["Inherited", "Listed", "ExposedSession", "Own", "Second", "Unknown"])

    def test_unsafe_names_do_not_become_safe(self):
        self.write("store/kysely/helpers.ts", """
            import {db} from '../drizzle/client.ts';
            export const MAX_ROWS = db;
            export class DuplicateError extends Error { public session = db; }
        """)
        self.repository_source("export {DuplicateError, MAX_ROWS} from '../kysely/helpers.ts';")
        self.assertCountEqual([r[-1] for r in self.rows() if r[0] == "db-export"], ["MAX_ROWS", "DuplicateError"])

    def test_legitimate_repository_arguments(self):
        self.write("store/repository/other.ts", "export function send(tx: any) {}")
        self.repository_source("""
            import {sql} from 'drizzle-orm';
            import type {Kysely, Transaction} from 'kysely';
            import {send} from './other.ts';
            export const filter = where => q.query(db => db.selectFrom('stars').where(where).execute());
            export const read = (tx?: Kysely<Sky>) => {
                const load = (c: Kysely<Sky>) => c.selectFrom('stars').execute();
                return tx ? load(tx) : q.query(load);
            };
            export const forward = (tx: Transaction<Sky>) => send(tx);
            export const readStar = (id: number) => conn.execute(sql`SELECT * FROM stars WHERE id=${id}`);
            export const fixed = (name: string) => conn.execute(sql.raw("SELECT id FROM stars"));
            export const event = (cmd: any) => cmd.execute(1);
        """)
        self.assertEqual(self.rows(), [])

    def test_public_db_capabilities(self):
        forms = [
            "export const run = <R>(fn: (db: any) => R) => q.query(fn)",
            "export async function run(fn) {const callback = fn; await q.transaction(callback)}",
            "const forward = (fn) => q.query(db => fn(db)); export {forward}",
            "export const build = () => q.query(async db => ({q: db.selectFrom('stars').selectAll()}))",
            "export class Store { constructor(public readonly session = q) {} }",
            "export class Store { constructor(readonly session = q) {} }",
            "export default class Store { run(fn) {return q.query(fn)} }",
        ]
        for i, code in enumerate(forms):
            self.write(f"store/repository/w{i}.ts", WRAPPER.replace("../store", "..") + code)
        self.assertCountEqual([r[1] for r in self.rows() if r[0] == "db-export"],
                              [f"src/store/repository/w{i}.ts" for i in range(len(forms))])

    def test_safe_helpers_through_barrels_and_concrete_results(self):
        self.write("store/kysely/helpers.ts", """
            export const encode = (value: string) => value.trim();
            export function total() {return 'count(*)'}
        """)
        self.write("store/kysely/index.ts", "export default {}; export * from './helpers.ts';")
        self.write("store/repository/util.ts", """
            import client, {encode as serialize, total} from '../kysely/index.ts';
            export {encode} from '../kysely/index.ts';
            export const columns = {count: total, serialize};
            export const list = () => client.query(db => db.selectFrom('stars').execute());
            export class Query {
              constructor(private session = client) {}
              async first() { return this.session.query(db => db.selectFrom('stars').executeTakeFirst()); }
            }
        """)
        self.write("store/repository/unsafe.ts", """
            import client from '../kysely/index.ts';
            export const serialize = client;
        """)
        self.assertEqual(self.rows(), [["db-export", "src/store/repository/unsafe.ts", "serialize"]])

    def test_propagation_through_local_functions_and_cross_file_boundary(self):
        self.write("view/consumer.ts", WRAPPER + """
            import {remote} from './other.ts';
            type Session = Parameters<Parameters<typeof q.query>[0]>[0];
            function local(text: string, cx: any) { return cx.deleteFrom("stars").execute(); }
            const mid = (session: Session) => local('id', session);
            const via = (db: any) => mid(db);
            q.query(db => via(db));
            q.query(db => remote(db));
            q.transaction(tx => Promise.resolve(1));
        """)
        self.write("view/other.ts", "export const remote = (arg: any) => arg;")
        self.assertEqual(self.ops(), [["local", "DELETE", "stars"], ["<module>", "PASS", "<connection>"],
                                      ["<module>", "TRANSACTION", "<connection>"]])

    def test_join_and_subquery_provenance(self):
        self.write("view/query.ts", CLIENT + """
            function read() {
              const base = conn.selectFrom("stars as s");
              return base.innerJoin('moons as m', 's.id', 'm.id')
                .leftJoin('paths', j => j.onRef('s.id', '=', 'paths.id'))
                .where(e => e.exists(e.selectFrom('paths as p').select('id'))).execute();
            }
            conn.select().from(tables.nightSky).leftJoin(tables.nightSky, cond);
            const formatter = {innerJoin(a) { return a; }};
            formatter.innerJoin("none");
        """)
        self.assertCountEqual(self.ops(), [
            ["read", "SELECT", "stars"], ["read", "JOIN", "moons"], ["read", "JOIN", "paths"],
            ["read", "SELECT", "paths"], ["<module>", "SELECT", "night_sky"],
            ["<module>", "JOIN", "night_sky"]])

    def test_extra_packages_have_exact_boundaries(self):
        self.write("view/pkgs.ts", """
            import type {PrismaClient} from '@prisma/client';
            import 'mysql';
            import 'pg';
            import 'better-sqlite3';
            import '@prisma/client/runtime';
            import '@prisma/client-tools';
            import '@prisma/other';
            import 'mysql-tools';
            import 'pg-format';
        """)
        self.assertEqual([r[2] for r in self.rows()], ["@prisma/client", "mysql", "pg", "better-sqlite3",
                                                      "@prisma/client/runtime"])

    def test_client_construction_and_borrowed_builders_do_not_export_a_connection(self):
        self.write("store/drizzle/pool.ts", """
            import mysql from 'mysql2';
            import {drizzle} from 'drizzle-orm/mysql2';
            const pool = mysql.createPool({});
            export const db = drizzle(pool);
        """)
        self.write("store/repository/store.ts", WRAPPER.replace("../store", "..") + """
            export function order(query) { return query.orderBy("id"); }
            export const list = () => q.query(db => order(db.selectFrom("stars")).execute());
        """)
        self.assertEqual(self.rows(), [])

    def test_wrappers_transactions_alias_and_subquery(self):
        self.write("view/window.ts", WRAPPER + """
            const client = q;
            export const POST = route(async () => client.transaction(async session => {
              const writer = session;
              await writer.insertInto('stars').values({}).execute();
              await session.updateTable("stars as s").set({}).execute();
              await session['deleteFrom']("moons").execute();
              return session.selectFrom("stars as s").select("id")
                .where(eb => eb.exists(eb.selectFrom("moons"))).execute();
            }));
        """)
        self.assertEqual(self.ops(), [["POST", kind, table] for kind, table in
                         [("TRANSACTION", "<connection>"), ("INSERT", "stars"), ("UPDATE", "stars"),
                          ("DELETE", "moons"), ("SELECT", "stars"), ("SELECT", "moons")]])

    def test_drizzle_table_identity_and_methods(self):
        self.write("view/window.ts", CLIENT + """
            class Sky {
              async load() {
                const {nightSky: sky} = tables;
                await conn.query.nightSky.findFirst({});
                await conn.select({}).from(sky);
                await conn.transaction(async tx => {
                  await tx.insert(sky).values([]);
                  await tx.update(tables.nightSky).set({});
                  await tx.delete(sky);
                });
              }
            }
        """)
        self.assertEqual(self.ops(), [["Sky.load", op, "<connection>" if op == "TRANSACTION" else "night_sky"]
                                     for op in ("SELECT", "SELECT", "TRANSACTION", "INSERT", "UPDATE", "DELETE")])

    def test_package_edges_including_types_and_subpaths(self):
        self.write("view/window.ts", """
            import type {Kysely} from "kysely";
            export type {A} from "drizzle-orm/mysql-core";
            type B = import("mysql2/promise").Pool;
            const driver = require("mysql2");
            await import("drizzle-orm");
            import unrelated from "kysely-extra";
        """)
        packages = [row[2] for row in self.rows() if row[0] == "db-package"]
        self.assertEqual(packages, ["kysely", "drizzle-orm/mysql-core", "mysql2/promise",
                                   "mysql2", "drizzle-orm"])

    def test_unclassified_file_and_dynamic_reference(self):
        self.write("gate.ts", """
            import q from './store/kysely/index.ts';
            const k = require("kysely");
            q.query(db => db.selectFrom("moons"));
            import(target);
        """)
        result = self.run_cli()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertCountEqual([r["rule"] for r in json.loads(result.stdout)],
                              ["unknown-layer", "dependency", "db-operation", "db-package", "dynamic-import"])

    def test_connection_setup_allowed_but_queries_in_adapter_rejected(self):
        self.write("store/kysely/pool.ts", """
            import {Kysely as Engine} from "kysely";
            import mysql from "mysql2/promise";
            const pool = mysql.createPool({});
            const client = new Engine({});
            const getClient = () => client;
            export function lookup() { return getClient().selectFrom("stars").execute(); }
            export function change() { return pool.query("UPDATE stars SET size=3"); }
            export function load() {
              return client.transaction().execute(tx => tx.deleteFrom("stars").execute());
            }
        """)
        self.assertEqual(self.rows(), [["db-operation", "src/store/kysely/pool.ts", *triplet] for triplet in [
            ["SELECT", "stars"], ["UPDATE", "stars"], ["TRANSACTION", "<connection>"], ["DELETE", "stars"]]])

    def test_exported_handle_and_reexports(self):
        bodies = [
            "export * from '../drizzle/client.ts';",
            "export {default as run} from '../kysely/index.ts';",
            "export * as api from '../kysely/index.ts';",
            "export {db as leaked} from '../drizzle/client.ts';",
            "export {conn as leaked};",
            "export default conn;",
            "const c = conn; export const ref = c;",
            "export function expose() {return conn;}",
            "module.exports = conn;",
            "export const ref = {conn};",
            "export const run = conn.select;",
            "const store = {conn}; export {store};",
            "export const storage = { getHandle() {return conn;} };",
            "export const get = () => ({session: conn});",
            "export default class Service { getHandle() {return conn;} }",
            "export const bound = conn.query.bind(conn);",
            "export const {select: find} = conn;",
        ]
        for n, body in enumerate(bodies):
            self.write(f"store/repository/item{n}.ts", CLIENT.replace("../store", "..") + body)
        self.assertCountEqual([r[1] for r in self.rows() if r[0] == "db-export"],
                              [f"src/store/repository/item{i}.ts" for i in range(len(bodies))])

    def test_safe_repository_and_lexically_shadowed_names(self):
        self.write("store/repository/sky.ts", CLIENT.replace("../store", "..") + """
            import type {SQL} from "drizzle-orm";
            import {sql} from "kysely";
            export const find = () => conn.select().from(tables.nightSky);
            export async function count() { return conn.query.nightSky.findMany(); }
            export type {SQL};
        """)
        self.write("view/window.ts", CLIENT + """
            const editor = {delete() {}, update() {}, select() {}};
            const changes = new Set();
            changes.delete("x");
            function show(conn) { conn.select(); }
            const text = 'conn.delete(stars)';
            { const conn = editor; conn.update(); }
        """)
        self.assertEqual(self.rows(), [])

    def test_dynamic_import_and_direct_type_annotation(self):
        self.write("view/window.ts", """
            import type {Kysely as Engine} from "kysely";
            async function show(db: Engine<Data>) {
              const {db: other} = await import('../store/drizzle/client.ts');
              await other.query.nightSky.findMany();
              return db.selectFrom("moons");
            }
        """)
        self.assertEqual(self.ops(), [["show", "SELECT", "night_sky"], ["show", "SELECT", "moons"]])

    def test_connection_callbacks_and_type_queries(self):
        self.write("view/window.ts", CLIENT + """
            function list(cx: typeof conn) { return cx.selectFrom("stars"); }
            function store(tx) { return (tx ?? conn).insert(tables.nightSky); }
            function read(tx) { return (tx ? tx : conn).query.nightSky.findMany(); }
            function count() { return conn.$count(tables.nightSky); }
            const get = () => conn.connection().execute(c => c.selectFrom("records").execute());
            const lookup = session => session.selectFrom("moons");
            conn.query(lookup);
            await conn.$client.execute("delete from stars");
            await conn.transaction().setIsolationLevel("serializable").execute(t => t.insertInto('stars'));
            const query = conn.query.bind(conn);
            query(c => c.selectFrom('planets'));
        """)
        self.assertEqual(self.ops(), [
            ["list", "SELECT", "stars"], ["store", "INSERT", "night_sky"], ["read", "SELECT", "night_sky"],
            ["count", "SELECT", "night_sky"], ["get", "SELECT", "records"], ["lookup", "SELECT", "moons"],
            ["<module>", "DELETE", "stars"], ["<module>", "TRANSACTION", "<connection>"],
            ["<module>", "INSERT", "stars"], ["<module>", "SELECT", "planets"]])

    def test_raw_execution_and_client_aliases(self):
        self.write("view/page.ts", CLIENT + """
            import {sql} from "kysely";
            async function run() {
              const statement = sql`select id from stars`;
              await statement.execute(conn);
              await conn.execute(sql`delete from moons where id = ${id}`);
              await conn.execute(queryText);
              await conn.selectFrom(unstable()).execute();
              await conn.query("INSERT INTO stars (id) VALUES (5)");
            }
        """)
        self.assertEqual(self.ops(), [["run", op, table] for op, table in [
            ("SELECT", "stars"), ("DELETE", "moons"), ("SQL", "<dynamic>"),
            ("SELECT", "<dynamic>"), ("INSERT", "stars")]])

    def test_infrastructure_operations_through_local_clients(self):
        self.write("store/drizzle/adapter.ts", """
            import {drizzle} from 'drizzle-orm/mysql2';
            import type {MySql2Database} from 'drizzle-orm/mysql2';
            const client = drizzle(pool);
            export const db = new Proxy({} as MySql2Database, {});
            export const query = () => db.query.nightSky.findMany();
            export const store = () => client.insert(tables.nightSky);
        """)
        self.assertEqual(self.ops(), [["query", "SELECT", "night_sky"], ["store", "INSERT", "night_sky"]])

    def test_does_not_treat_query_results_as_connections(self):
        self.write("store/repository/safe.ts", CLIENT.replace("../store", "..") + """
            const state = { current: null };
            state.current = state;
            export const helpers = { run() { return conn.query.nightSky.findFirst(); }, state };
            export const find = conn => conn.update();
            export function wrapper() {return {run: () => conn.select().from(tables.nightSky)};}
            export class Store {
              private readonly session = conn;
              load() { return this.session.query.nightSky.findFirst(); }
            }
        """)
        self.assertEqual(self.rows(), [])

    def test_policy_activation(self):
        self.write("view/window.ts", WRAPPER + 'q.query(db => db.deleteFrom("stars"));')
        self.policy["database"] = False
        self.assertEqual(self.rows(), [])
        del self.policy["database"]
        self.policy["layers"] = {**LAYERS, "extra": ["store/kysely"]}
        self.assertEqual(self.rows(), [])
        self.policy["database"] = {"repositories": ["store/repository"],
                                   "infrastructure": ["store/drizzle", "store/kysely"]}
        self.assertEqual(self.ops(), [["<module>", "DELETE", "stars"]])
        status = json.loads(self.run_cli("--status").stdout)
        self.assertEqual(status["database"]["mode"], "explicit")
        self.assertEqual(status["severity"]["db-operation"], "error")

    def test_invalid_roles_fail(self):
        for invalid in (True, None, {}, {"repositories": ["view"], "infrastructure": ["view"]},
                        {"repositories": ["unknown"], "infrastructure": ["view"]}):
            self.policy["database"] = invalid
            self.assertEqual(self.run_cli().returncode, 2)

    def test_local_handles_and_http_wrapper(self):
        self.write("view/handler.ts", CLIENT + """
            const storage = {session: conn};
            const POST = route(async function submit() {
              const source = "stars";
              return storage.session.selectFrom(source).execute();
            });
            class Sky {
              private db = conn;
              list() { return this.db.query.nightSky.findMany(); }
            }
            class Painter {
              private db = new Set();
              clear() { return this.db.delete("stars"); }
            }
        """)
        self.assertEqual(self.ops(), [["POST", "SELECT", "stars"], ["Sky.list", "SELECT", "night_sky"]])

    def test_closed_boundary_is_not_inferred_from_folder_names(self):
        self.policy["layers"] = {"view": ["view"], "store": ["store"]}
        self.write("view/handler.ts", CLIENT + "conn.insert(tables.nightSky);")
        self.assertEqual(self.rows(), [])
        self.assertIsNone(json.loads(self.run_cli("--status").stdout)["database"])

    def test_reject_connection_driver_in_repository_only(self):
        self.write("store/repository/new.ts", 'import pool from "mysql2/promise";')
        self.write("store/drizzle/new.ts", 'import pool from "mysql2/promise";')
        self.assertEqual(self.rows(), [["db-package", "src/store/repository/new.ts", "mysql2/promise"]])

    def test_alias_and_js_dynamic_import(self):
        self.write("view/handler.js", """
            async function run() {
              const {default: data} = await import("@store/kysely");
              return data.query(client => client.selectFrom("records"));
            }
        """)
        (self.root / "tsconfig.json").write_text(json.dumps({
            "compilerOptions": {"paths": {"@store/*": ["./src/store/*"]}}
        }))
        self.assertEqual(self.ops(), [["run", "SELECT", "records"]])
