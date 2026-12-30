// CuttleDB JavaScript SDK: CSV and JSON files, in and out (a part of cuttledb.js, which has the calls: importText,
// importFile, exportText, exportFile). docs/FILES.md says what is read how. python/cuttledb/_files.py is the same work
// in Python: a change here is made there too.
import {
    Column, cleanName, converter, csvRows, delimiterOf, dumpCsv, dumpJson, isObject, objectsOf, valueAt,
} from "./formats.js";

const LINE = 65533;             // the bytes one command line takes before its line end
const VALUES = 2730;            // the values one statement takes
const STATEMENTS = 2000;        // one transaction holds 2,048
const FORMATS = { csv: "csv", tsv: "csv", txt: "csv", json: "json", jsonl: "jsonl", ndjson: "jsonl" };
const TYPES = ["INTEGER", "REAL", "TEXT", "VECTOR", "DATETIME"];
const q = (name) => '"' + name.replaceAll('"', '""') + '"';
const lower = (s) => s.toLowerCase();
const thousands = (n) => String(n).replace(/\B(?=(\d{3})+$)/g, ",");
const utf8 = new TextEncoder();
const bytes = (s) => /^[\x00-\x7f]*$/.test(s) ? s.length : utf8.encode(s).length;

function known(format) {
    if (!["csv", "json", "jsonl"].includes(format)) throw new Error(`no such format: ${format} (csv, json or jsonl)`);
}

/** `{ rows, made }`: how many rows went in, and the CREATE TABLE when one was made. */
export async function importInto(db, hid, table, text, format, options = {}) {
    known(format);
    const { types, only, columns, delimiter, null: none = "", limits = {} } = options;
    if (text.startsWith("\ufeff")) text = text.slice(1);
    const there = await columnsOf(db, hid, table), guess = !there;
    if (there && types) throw new Error(`the table ${table} is there: its columns have their types`);
    let cols, rows, where = "line";
    if (format === "csv") {
        const sep = delimiter ?? delimiterOf(text);
        const [names, body] = headed(() => csvRows(text, sep, none), columns);
        cols = names.map(n => new Column(n));
        rows = body;
    } else {
        const [word, objects] = objectsOf(text), place = new Map();
        where = word; cols = [];
        let total = 0;
        for (const [n, o] of objects()) {
            total++;
            if (!isObject(o)) throw new Error(`${where} ${n}: not an object`);
            for (const k of Object.keys(o)) {
                if (!place.has(k)) { place.set(k, cols.length); cols.push(new Column(k, true)); }
                if (guess) cols[place.get(k)].see(valueAt(o, k));
            }
        }
        for (const c of cols) c.empty = total - c.seen;
        const order = [...place.keys()];
        rows = function* () { for (const [n, o] of objects()) yield [n, order.map(k => valueAt(o, k))]; };
    }
    if (!cols.length) throw new Error("no columns: the file is empty");
    const take = nameThem(cols, there, only, table);
    const kept = take.map(i => cols[i]);
    if (take.length < cols.length) {
        const all = rows;
        rows = function* () { for (const [n, cells] of all()) yield [n, take.map(i => cells[i])]; };
    }
    let made = null;
    if (guess) {
        if (format === "csv") for (const [, cells] of rows()) {
            for (let i = 0; i < kept.length; i++) if (cells[i]) kept[i].see(cells[i]); else kept[i].empty++;
        }
        const asked = new Map(Object.entries(types ?? {}).map(([k, v]) => [lower(k), v]));
        for (const c of kept) {
            c.type = asked.get(lower(c.name)) ?? asked.get(lower(c.raw)) ?? c.guess();
            asked.delete(lower(c.name)); asked.delete(lower(c.raw));
        }
        if (asked.size) throw new Error(`no column ${[...asked.keys()][0]} to give a type`);
        made = `CREATE TABLE ${q(table)} (${kept.map(c => `${q(c.name)} ${c.type}`).join(", ")})`;
    } else for (const c of kept) c.type = there.get(c.name);
    if (kept.length > 32) throw new Error(`${kept.length} columns: a table has 32 at most. only: [...] picks some`);
    return { rows: await put(db, hid, table, kept, rows, where, made, limits), made };
}

async function columnsOf(db, hid, table) {
    try {
        const r = await db.sql(hid, `SELECT * FROM ${q(table)} LIMIT 0`);
        return new Map(r.columns.map((n, i) => [n, TYPES[r.types[i]]]));
    } catch (e) {
        if (e.message.includes("no such table")) return null;
        throw e;
    }
}

/** The names of the columns, and the rows without the header and the blank lines, each as long as the header. */
function headed(rows, columns) {
    let first = 0, names = columns;
    if (!columns) {
        names = [];
        for (const [n, cells] of rows()) {
            if (cells.length > 1 || cells[0] !== null) { first = n; names = cells.map(c => c ?? ""); break; }
        }
    }
    return [names, function* () {
        for (const [n, cells] of rows()) {
            if (n <= first) continue;
            if (cells.length === names.length) yield [n, cells];
            else if (cells.length > 1 || cells[0] !== null) {
                throw new Error(`line ${n}: ${cells.length} values for ${names.length} columns`);
            }
        }
    }];
}

/** Gives each column its name in the table; the places of the columns to take. */
function nameThem(cols, there, only, table) {
    const want = only && new Map(only.map(o => [lower(o), o]));
    const have = there && new Map([...there.keys()].map(n => [lower(n), n]));
    const used = new Set(), take = [];
    cols.forEach((c, i) => {
        let name = cleanName(c.raw, i + 1);
        if (want) {
            const hit = [lower(c.raw), lower(name)].filter(k => want.has(k));
            if (!hit.length) return;
            hit.forEach(k => want.delete(k));
        }
        if (have) {
            const real = have.get(lower(c.raw.trim())) ?? have.get(lower(name));
            const has = [...there.keys()].join(", ");
            if (!real) throw new Error(`the table ${table} has no column ${c.raw || name} (it has ${has})`);
            if (used.has(real)) throw new Error(`two columns of the file go to ${real}`);
            name = real;
            used.add(real);
        } else {
            const base = name.slice(0, 60);
            for (let k = 2; used.has(lower(name)); k++) name = `${base}_${k}`;
            used.add(lower(name));
        }
        c.name = name;
        take.push(i);
    });
    if (want?.size) throw new Error(`the file has no column ${[...want.values()][0]}`);
    return take;
}

/** All rows, in statements packed full and as few transactions as hold them: one, for most files. */
async function put(db, hid, table, cols, rows, where, made, limits) {
    const head = `SQL ${hid} INSERT INTO ${q(table)} (${cols.map(c => q(c.name)).join(", ")}) VALUES `;
    const one = "(" + cols.map(() => "?").join(",") + ")", to = cols.map(c => converter(c.type));
    const most = Math.floor((limits.values ?? VALUES) / cols.length), room = LINE + 1 - bytes(head);
    let batch = [], lines = [], size = 0, done = 0, put = 0, statements = 0;
    const flush = async () => {
        if (!batch.length) return;
        if (statements === (limits.statements ?? STATEMENTS)) {
            await db.send(`SQL ${hid} COMMIT`); done = put;
            await db.send(`SQL ${hid} BEGIN`); statements = 0;
        }
        try {
            await db.send(head + batch.map(() => one).join(",") + "\x1f" + batch.join("\x1f"));
        } catch (e) {                                           // which row was it? one at a time says it
            for (let i = 0; i < batch.length; i++) {
                try { await db.send(head + one + "\x1f" + batch[i]); }
                catch (e1) { throw new Error(`${where} ${lines[i]}: ${e1.message}`); }
            }
            throw e;
        }
        put += batch.length; statements++;
        batch = []; lines = []; size = 0;
    };
    await db.send(`SQL ${hid} BEGIN`);
    try {
        if (made) await db.send(`SQL ${hid} ${made}`);
        for (const [n, cells] of rows()) {
            const row = cells.map((v, i) => {
                try { return to[i](v); }
                catch (e) { throw new Error(`${where} ${n}, ${cols[i].name}: ${e.message}`); }
            }).join("\x1f");
            const more = bytes(row) + one.length + 2;
            if (more > room) throw new Error(`${where} ${n}: longer than one command takes (${thousands(LINE)} bytes)`);
            if (size + more > room || batch.length === most) await flush();
            batch.push(row); lines.push(n); size += more;
        }
        await flush();
        await db.send(`SQL ${hid} COMMIT`);
    } catch (e) {
        await db.send(`SQL ${hid} ROLLBACK`).catch(() => {});
        if (made && done) await db.send(`SQL ${hid} DROP TABLE ${q(table)}`).catch(() => {});
        if (done && !made) throw new Error(`${e.message} (the first ${thousands(done)} rows are in)`);
        throw e;
    }
    return put;
}

/** `{ text, rows }`: a table, or the answer of a SELECT, as CSV or JSON. */
export async function exportFrom(db, hid, what, format, { delimiter = ",", null: none = "" } = {}) {
    known(format);
    const r = await db.sql(hid, /^\s*select\b/i.test(what) ? what : `SELECT * FROM ${q(what)}`);
    return { text: format === "csv" ? dumpCsv(r, delimiter, none) : dumpJson(r, format), rows: r.rows.length };
}

// ── Files, in Node ───────────────────────────────────────────────────

function named(path, options) {
    const end = lower(/\.([A-Za-z]+)$/.exec(path)?.[1] ?? ""), format = options.format ?? FORMATS[end];
    if (!format) throw new Error(`which format is ${path}? Say format: "csv", "json" or "jsonl"`);
    known(format);
    return [format, end === "tsv" ? { delimiter: "\t", ...options } : options];
}

/** The first line that is not UTF-8. */
function lineOf(data) {
    const reader = new TextDecoder("utf-8", { fatal: true });
    for (let line = 1, pos = 0; pos < data.length; line++) {
        const end = data.indexOf(10, pos);
        try { reader.decode(data.subarray(pos, end < 0 ? data.length : end)); } catch { return line; }
        if (end < 0) break;
        pos = end + 1;
    }
    return "?";
}

export async function importPath(db, hid, table, path, options = {}) {
    const [format, how] = named(String(path), options);
    const data = await (await import("node:fs/promises")).readFile(path);
    let encoding = options.encoding ?? "utf-8";
    if (encoding === "utf-8" && data[0] === 0xff && data[1] === 0xfe) encoding = "utf-16le";
    let text;
    try { text = new TextDecoder(encoding, { fatal: true }).decode(data); }
    catch (e) {
        if (e instanceof RangeError) throw e;                   // no such encoding
        const line = encoding === "utf-8" ? `line ${lineOf(data)}: ` : "";
        throw new Error(`${line}not written in ${encoding}; ` +
            'a file from an older Excel is often encoding: "windows-1252"');
    }
    return importInto(db, hid, table, text, format, how);
}

export async function exportPath(db, hid, what, path, options = {}) {
    const [format, how] = named(String(path), options), fs = await import("node:fs/promises");
    const { text, rows } = await exportFrom(db, hid, what, format, how);
    await fs.writeFile(path + ".part", text);
    await fs.rename(path + ".part", path);
    return rows;
}
