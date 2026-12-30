// CuttleDB JavaScript SDK: SQL (a part of cuttledb.js, which has the calls: sql, sqlMany).
// PROTOCOL.md has the command, docs/SQL.md what it understands.

/** What a statement answered. A SELECT: `rows`, arrays of values, under the names in `columns`; the result itself
 *  can be looped over, a row at a time. Anything else has no rows: `changed` is how many it inserted, updated or
 *  deleted, `lastId` the last id an INSERT gave (0 when the table has no INTEGER PRIMARY KEY). */
export class SqlResult {
    constructor(columns, types, rows, changed = 0, lastId = 0) {
        this.columns = columns;
        this.types = types;             // the ColType numbers; 5 for a column that is NULL alone
        this.rows = rows;
        this.changed = changed;
        this.lastId = lastId;
    }

    /** The rows as objects. Of two columns with one name the later stays: name them with AS. */
    objects() { return this.rows.map(r => Object.fromEntries(this.columns.map((c, i) => [c, r[i]]))); }

    get length() { return this.rows.length; }
    [Symbol.iterator]() { return this.rows[Symbol.iterator](); }
}

const ESC = { "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\x1f": "\\s" };
export const esc = (s) => s.replace(/[\\\n\r\x1f]/g, c => ESC[c]);

/** One value behind the statement: its kind's letter, then the value. It is never read as SQL. */
function sqlValue(v) {
    if (v === null || v === undefined) return "n";
    if (typeof v === "string") return "s" + esc(v);
    if (typeof v === "boolean") return v ? "i1" : "i0";
    if (typeof v === "bigint") return "i" + v;
    if (typeof v === "number") {
        if (!Number.isFinite(v)) throw new RangeError(`not a finite number: ${v}`);
        return (Number.isSafeInteger(v) ? "i" : "f") + (Object.is(v, -0) ? "0" : v);
    }
    if (v instanceof Date) return "s" + v.toISOString();
    if (Array.isArray(v) || (ArrayBuffer.isView(v) && !(v instanceof DataView))) {
        const nums = Array.from(v, Number);
        if (!nums.every(Number.isFinite)) throw new RangeError("a vector is a list of finite numbers");
        return "s[" + nums.join(",") + "]";
    }
    throw new TypeError("no SQL value: null, a boolean, number, bigint, string, Date or a list of numbers");
}

export function sqlLine(hid, statement, values = []) {
    if (!Array.isArray(values)) throw new TypeError("values is an array: one value alone is [value]");
    return [`SQL ${hid} ${esc(statement)}`, ...values.map(sqlValue)].join("\x1f");
}

const cell = (s, t) => t === 0 || t === 1 ? Number(s) : t === 3 ? s.split("|").map(Number) : s;

/** `[name:type,...;v,...;...]` or `<changed> <last id>`. NULL is `\N`; `\E` ends an answer that the server had to
 *  break off, and the reason follows it. */
export function parseSql(body) {
    if (!body.startsWith("[")) {
        const [changed, last] = body.split(" ");
        return new SqlResult([], [], [], Number(changed), Number(last || 0));
    }
    const raw = !body.includes("\\") && body.endsWith("]")      // nothing escaped: the plain splits are exact
        ? body.slice(1, -1).split(";").map(r => r.split(","))
        : walk(body);
    const columns = [], types = [];
    for (const h of raw[0]) {
        const at = h.lastIndexOf(":");
        columns.push(h.slice(0, at)); types.push(Number(h.slice(at + 1)));
    }
    return new SqlResult(columns, types, raw.slice(1).map(r => r.map((v, i) => v === null ? null : cell(v, types[i]))));
}

function walk(body) {
    const rows = [], stop = /[\\,;\]]/g, n = body.length;
    let row = [], cur = "", nul = false, i = 1;
    while (i < n) {
        stop.lastIndex = i;
        const m = stop.exec(body);
        if (!m) break;
        const j = m.index, c = m[0];
        cur += body.slice(i, j);
        if (c === "\\") {
            const e = body[j + 1];
            if (e === "E") throw new Error("the answer broke off: " + body.slice(j + 2));
            if (e === "N") nul = true;
            else cur += e === "n" ? "\n" : e === "r" ? "\r" : e;
            i = j + 2;
            continue;
        }
        if (c === "]" && j < n - 1) { cur += c; i = j + 1; continue; }      // one inside a text
        row.push(nul ? null : cur); cur = ""; nul = false;
        if (c !== ",") { rows.push(row); row = []; }
        if (c === "]") return rows;
        i = j + 1;
    }
    throw new Error("the answer is not whole");
}
