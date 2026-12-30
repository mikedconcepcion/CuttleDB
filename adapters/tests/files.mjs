// CSV and JSON files through the JavaScript client (1.1.0). formats.json has what both clients must read alike, worked
// out by hand. python/tests/test_files.py has the rest: the CSV reader against Python's own, large files.
//   CUTTLEDB_PORT=7780 node tests/files.mjs
import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { CuttleDB } from "../cuttledb.js";
import { importInto } from "../files.js";
import { csvRows } from "../formats.js";

const HOST = process.env.CUTTLEDB_HOST || "127.0.0.1", PORT = Number(process.env.CUTTLEDB_PORT || 7780);
const CASES = JSON.parse(await readFile(new URL("formats.json", import.meta.url), "utf-8"));
const HARD = ["", " ", "plain", "a,b;c]d[e:f", "back\\slash", "\\N", "\\E", "\\", "line\nend\r\n", "\x1f", 
    "it's \"quoted\"", '"', '""', "'); DROP TABLE t; --", "Zażółć gęślą 😀 日本", "]", "\t\x01\x7f", "42", "007", "null", "2026-12-31", "\ufeffx",
    "[1,2]", "true"];

let passed = 0, failed = 0;
async function test(name, fn) {
    try { await fn(); passed++; if (!name.startsWith("  ")) console.log(`  ok    ${name}`); }
    catch (e) { failed++; console.log(`  FAIL  ${name}\n        ${e.stack}`); }
}

await test("rows of a CSV", () => {
    assert.deepEqual([...csvRows('a,b\n1,"x""y\nz"\n\n,""', ",")],
        [[1, ["a", "b"]], [2, ["1", 'x"y\nz']], [4, [null]], [5, [null, ""]]]);
});

const db = new CuttleDB({ transport: "tcp", host: HOST, port: PORT });
let up = true;
try { await db.connect(); } catch { up = false; console.log(`  skipped, no server at ${HOST}:${PORT}`); }
if (up) {
    const tables = async (h) => Object.fromEntries((await db.sql(h, "SHOW TABLES")).rows);
    const all = async (h, t = "t") => (await db.sql(h, `SELECT * FROM ${t}`)).rows;
    const fresh = async (fn) => {
        const h = await db.open();
        try { await fn(h); } finally { await db.closeHandle(h); }
    };

    for (const c of CASES) await test("  worked out by hand: " + c.name, () => fresh(async (h) => {
        if (c.table) await db.sql(h, c.table);
        const go = importInto(db, h, "t", c.text, c.format, c.options);
        if (c.error) {
            const told = await go.then(() => "nothing refused", (e) => e.message);
            assert.ok(told.includes(c.error), `${told}\n        wanted: ${c.error}`);
            assert.deepEqual(await tables(h), c.table ? { t: 0 } : {});
            await db.sql(h, "BEGIN"); await db.sql(h, "ROLLBACK");      // no transaction was left open
            return;
        }
        const { rows, made } = await go;
        assert.equal(made, c.create ?? null);
        assert.deepEqual(await all(h), c.rows);
        assert.equal(rows, c.rows.length);
    }));
    console.log(`        ${CASES.length} cases worked out by hand`);

    const dir = await mkdtemp(join(tmpdir(), "cuttledb-files-"));
    await test("there and back", () => fresh(async (h) => {
        const cols = "a INTEGER, b REAL, c TEXT, d DATETIME, v VECTOR(2)";
        for (const t of ["t", "u", "w", "x"]) await db.sql(h, `CREATE TABLE ${t} (${cols})`);
        await db.sqlMany(h, "INSERT INTO t VALUES (?, ?, ?, ?, ?)", HARD.map((s, i) => [
            i % 5 ? (i - 9) * 1e14 : null, [0.1, 3, 1e300, null, -2.5e-7][i % 5], i % 7 ? s : null,
            i % 4 ? new Date(Date.UTC(1900 + i * 7, i % 12, 1, i, 0, 0, i)) : null, [i / 3, 0.1]]));
        const want = await all(h);
        for (const [to, name] of [["u", "x.csv"], ["w", "x.json"], ["x", "x.jsonl"]]) {
            assert.equal(await db.exportFile(h, "t", join(dir, name)), HARD.length);
            assert.equal(await db.importFile(h, to, join(dir, name)), HARD.length);
            assert.deepEqual(await all(h, to), want, name);
        }
        assert.equal(await db.exportFile(h, "SELECT c, a FROM t LIMIT 2", join(dir, "y.tsv")), 2);
        assert.deepEqual((await readdir(dir)).sort(), ["x.csv", "x.json", "x.jsonl", "y.tsv"]);
    }));
    await test("all or nothing past one transaction", () => fresh(async (h) => {
        const ids = (line, odd) => Array.from({ length: 99 }, (_, i) => (i + 2 === line ? odd : i + 1) + "\n");
        const text = (line, odd) => "id\n" + ids(line, odd).join("");
        const how = { types: { id: "INTEGER PRIMARY KEY" }, limits: { statements: 3, values: 10 } }, { limits } = how;
        assert.equal(await db.importText(h, "t", text(), "csv", how), 99);
        await assert.rejects(db.importText(h, "u", text(96, "5"), "csv", how), /^Error: line 96: .*there already: id$/);
        assert.deepEqual(await tables(h), { t: 99 });
        await db.sql(h, "DELETE FROM t");
        await assert.rejects(db.importText(h, "t", text(96, "5"), "csv", { limits }),
            /^Error: line 96: .*\(the first 90 rows are in\)$/);
        assert.deepEqual(await tables(h), { t: 90 });
    }));
    await test("the longest row", () => fresh(async (h) => {
        const head = `SQL ${h} INSERT INTO "t" ("a") VALUES (?)\x1fs`.length;
        const row = (n) => "a\nshort\n" + "é".repeat(n >> 1) + "x".repeat(n & 1) + "\n";
        assert.equal(await db.importText(h, "t", row(65533 - head), "csv"), 2);
        await assert.rejects(db.importText(h, "t", row(65534 - head), "csv"),
            /line 3: longer than one command takes \(65,533 bytes\)/);
        assert.deepEqual(await tables(h), { t: 2 });
    }));
    await test("files and their letters", () => fresh(async (h) => {
        const p = join(dir, "z.csv");
        await writeFile(p, Buffer.from("a,b\n1,caf\xe9\n", "latin1"));
        await assert.rejects(db.importFile(h, "t", p), /line 2: not written in utf-8; .*windows-1252/);
        assert.equal(await db.importFile(h, "t", p, { encoding: "windows-1252" }), 1);
        await writeFile(p, Buffer.from("\ufeffa\tb\n2\tnaïve\n", "utf16le"));
        assert.equal(await db.importFile(h, "t", p), 1);
        assert.deepEqual(await all(h), [[1, "café"], [2, "naïve"]]);
        await assert.rejects(db.importFile(h, "t", join(dir, "x.dat")), /which format/);
        assert.equal(await db.exportText(h, "t", "jsonl"), '{"a": 1, "b": "café"}\n{"a": 2, "b": "naïve"}\n');
        assert.equal(await db.exportText(h, "SELECT a, a FROM t"), "a,a\n1,1\n2,2\n");
        await assert.rejects(db.exportText(h, "SELECT a, a FROM t", "json"), /two columns are called a/);
    }));
    await rm(dir, { recursive: true });
    db.close();
}
console.log(`files: ${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
