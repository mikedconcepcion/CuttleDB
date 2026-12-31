// SQL through the JavaScript client (1.1.0): values beside the statement, rows read back as JavaScript values.
//   CUTTLEDB_PORT=7780 node tests/sql.mjs     (over TCP and over WebSocket)
import assert from "node:assert/strict";
import { CuttleDB, SqlResult } from "../cuttledb.js";
import { parseSql, sqlLine } from "../sql.js";

const HOST = process.env.CUTTLEDB_HOST || "127.0.0.1", PORT = Number(process.env.CUTTLEDB_PORT || 7780);
const HARD = ["", " ", "plain", "a,b;c]d[e:f", "back\\slash", "\\N", "\\E", "\\", "line\nend\r\n", "\x1f", "it's \"quoted\"",
    "?1 $2 -- /* */", "'); DROP TABLE notes; --", "Zażółć gęślą 😀 日本", "]", "x]", "\t\x01\x7f"];

let passed = 0, failed = 0;
async function test(name, fn) {
    try { await fn(); passed++; console.log(`  ok    ${name}`); }
    catch (e) { failed++; console.log(`  FAIL  ${name}\n        ${e.stack}`); }
}

await test("a line", () => {
    assert.equal(sqlLine(2, "SELECT ?\n", [null, true, -7, 0.5, 10n, -0, "a\nb", [1, 2.5], new Float32Array([1, 2])]),
        "SQL 2 SELECT ?\\n\x1fn\x1fi1\x1fi-7\x1ff0.5\x1fi10\x1fi0\x1fsa\\nb\x1fs[1,2.5]\x1fs[1,2]");
    assert.throws(() => sqlLine(0, "SELECT ?", [NaN]), RangeError);
    assert.throws(() => sqlLine(0, "SELECT ?", [{}]), TypeError);
    assert.throws(() => sqlLine(0, "SELECT ?", "abc"), TypeError);
});

await test("answers read", () => {
    assert.deepEqual({ ...parseSql("3 17") }, { columns: [], types: [], rows: [], changed: 3, lastId: 17 });
    const r = parseSql("[a:0,b\\,c:2;1,\\N;\\N,x]y\\;]");
    assert.deepEqual([r.columns, r.types, r.rows], [["a", "b,c"], [0, 2], [[1, null], [null, "x]y;"]]]);
    assert.throws(() => parseSql("[a:2;x;\\Esql: a text is too long"), /broke off: sql: a text is too long/);
    assert.throws(() => parseSql("[a:2;x\\n"), /not whole/);
});

for (const [name, opts] of [["tcp", { transport: "tcp", host: HOST, port: PORT }], ["ws", { transport: "ws", url: `ws://${HOST}:${PORT}` }]]) {
    if (name === "ws" && !globalThis.WebSocket) { console.log("  ws: skipped, this Node has no WebSocket"); continue; }
    const db = new CuttleDB(opts);
    try { await db.connect(); } catch (e) { console.log(`  ${name}: skipped, no server at ${HOST}:${PORT}`); continue; }
    const hid = await db.open(), q = (s, v) => db.sql(hid, s, v);
    await q("CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT, body TEXT, stars REAL, at DATETIME)");
    await q("CREATE TABLE seen (id INTEGER PRIMARY KEY, title TEXT, body TEXT, v VECTOR(3))");

    await test(`${name}: what a user typed stays a value`, async () => {
        for (const [i, s] of HARD.entries()) {
            assert.equal((await q("INSERT INTO notes (title, body) VALUES (?, ?)", [s, s])).lastId, i + 1);
            assert.deepEqual((await q("SELECT id, title FROM notes WHERE body = ?", [s])).rows, [[i + 1, s]]);
        }
        assert.deepEqual([...await q("SELECT title FROM notes ORDER BY id")].map(r => r[0]), HARD);
        assert.equal((await q("DELETE FROM notes")).changed, HARD.length);
    });

    await test(`${name}: write and read`, async () => {
        const at = new Date("2026-12-30T21:05:00.250Z");
        let r = await q("INSERT INTO notes (title, body, stars, at) VALUES (?, ?, ?, ?), ('b', 'a red sky', 2, NULL)",
            ["a", "the red fox", 4.5, at]);
        assert.deepEqual([r.changed, r.lastId, r.length], [2, 2, 0]);
        r = await q("SELECT * FROM notes ORDER BY id");
        assert.ok(r instanceof SqlResult);
        assert.deepEqual(r.rows, [[1, "a", "the red fox", 4.5, at.toISOString()], [2, "b", "a red sky", 2, null]]);
        assert.deepEqual((await q("SELECT COUNT(*) AS n, NULL AS x FROM notes")).objects(), [{ n: 2, x: null }]);
        await q("INSERT INTO seen VALUES (1, 'a', 'the red fox', ?), (2, 'b', 'a red sky', '[0,0,1]')", [[1, 0, 0]]);
        r = await q("SELECT title, SCORE() AS s FROM seen WHERE body MATCH ? ORDER BY s DESC LIMIT 5", ["red fox"]);
        assert.deepEqual(r.rows.map(x => x[0]), ["a", "b"]);
        assert.deepEqual((await q("SELECT title, v FROM seen WHERE body MATCH 'red' ORDER BY v <=> ? LIMIT 1", [[0.1, 0, 0.9]])).rows, [["b", [0, 0, 1]]]);
    });

    await test(`${name}: refusals, many, transactions`, async () => {
        await assert.rejects(q("SELECT * FROM nowhere"), /sql: no such table, near "nowhere"/);
        await q("DELETE FROM notes");
        const ins = "INSERT INTO notes (id, title) VALUES (?, ?)";
        assert.equal(await db.sqlMany(hid, ins, Array.from({ length: 1200 }, (_, i) => [i + 1, `t${i}`])), 1200);
        await assert.rejects(db.sqlMany(hid, ins, [[2000, "x"], [5, "twice"], [2001, "y"]]));
        assert.equal(await db.ping(), "PONG");
        assert.deepEqual((await q("SELECT COUNT(*) FROM notes WHERE id > 1200")).rows, [[2]]);
        await assert.rejects(db.transaction(async () => { await q("DELETE FROM notes"); throw new Error("back"); }), /back/);
        assert.deepEqual((await q("SELECT COUNT(*) FROM notes")).rows, [[1202]]);
    });

    await test(`${name}: a long answer, and one that breaks off`, async () => {
        const s = "0123456789,;".repeat(80);
        await q("DELETE FROM notes");
        await db.sqlMany(hid, "INSERT INTO notes (title) VALUES (?)", Array(3000).fill([s]));
        const r = await q("SELECT title FROM notes");
        assert.ok(r.length === 3000 && r.rows.every(x => x[0] === s));
        await q("DELETE FROM notes");
        for (const n of [30000, 30000, 40000]) await q("INSERT INTO notes (title) VALUES (?)", ["x".repeat(n)]);
        await assert.rejects(q("SELECT title || title FROM notes"), /too long/);
        assert.equal(await db.ping(), "PONG");
    });
    await db.closeHandle(hid);
    db.close();
}
console.log(`Result: ${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
