// CuttleDB JavaScript SDK: how CSV and JSON are read and written, and which type a column of values gets. No server
// here: files.js sends what comes out. python/cuttledb/_formats.py does the same, and both are held to
// tests/formats.json.
import { esc } from "./sql.js";

const INT = /^(?:0|-?[1-9][0-9]*)$/;                        // no plus and no leading zero: those are codes, not amounts
const REAL = /^-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/;
const DATE = new RegExp("^([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})" +
    "(?:\\.([0-9]{1,9}))?)? ?(?:(Z)|([+-])([0-9]{2}):?([0-9]{2})?)?)?$");
const F32 = 3.4028234663852886e38;
const bare = (s) => s.replace(/^ +| +$/g, "");
const isNumber = (s) => REAL.test(s) && Number.isFinite(Number(s));

// ── CSV ──────────────────────────────────────────────────────────────

/** A tab when the first line has one outside quotes, else the one of , ; | that it has most of. */
export function delimiterOf(text) {
    const line = text.replace(/^[\r\n]+/, "").split("\n", 1)[0].replace(/"[^"]*"?/g, "");
    if (line.includes("\t")) return "\t";
    const count = (c) => line.split(c).length;
    return [",", ";", "|"].reduce((a, b) => count(b) > count(a) ? b : a);
}

const MAC = "a carriage return alone: save the file with usual line ends";

/** Each row with its line, `[line, cells]`. An empty cell (or one that is `none`) is null, a quoted empty one "". */
export function* csvRows(text, sep, none = "") {
    if (sep?.length !== 1 || '"\r\n'.includes(sep)) throw new Error(`no delimiter: ${JSON.stringify(sep)}`);
    const s = sep.replace(/[\\\]^|.$*+?()[{}-]/, "\\$&");
    const cell = new RegExp(`(?:"([^"]*(?:""[^"]*)*)"|([^"${s}\\r\\n][^${s}\\r\\n]*)?)(${s}|\\r?\\n|\\r?$)`, "y");
    const quoted = text.includes('"'), n = text.length, value = (c) => c && c !== none ? c : null;
    let pos = 0, line = 1;
    while (pos < n) {
        let end = text.indexOf("\n", pos);
        if (end < 0) end = n;
        let row = text.slice(pos, end), cells;
        const start = line;
        if (!quoted || !row.includes('"')) {
            if (row.endsWith("\r")) row = row.slice(0, -1);
            if (row.includes("\r")) throw new Error(`line ${line}: ${MAC}`);
            cells = row.split(sep).map(value);
            pos = end + 1;
        } else {
            cells = [];
            for (;;) {
                cell.lastIndex = pos;
                const m = cell.exec(text);
                if (!m) throw new Error(`line ${line}: ` + csvWrong(text, pos));
                if (m[1] === undefined) cells.push(value(m[2]));
                else { cells.push(m[1].replaceAll('""', '"')); line += m[1].split("\n").length - 1; }
                pos = cell.lastIndex;
                if (m[3] !== sep) break;
            }
        }
        line++;
        yield [start, cells];
    }
}

function csvWrong(text, pos) {
    if (text[pos] !== '"') return MAC;
    const whole = /"[^"]*(?:""[^"]*)*"/y;
    whole.lastIndex = pos;
    return whole.test(text) ? "a letter after the closing quote" : "a quote is opened and not closed";
}

/** A number of a REAL column, written so that it is read as one. */
const real = (v) => Number.isInteger(v) && Math.abs(v) < 1e21 ? v + ".0" : String(v);

export function dumpCsv(result, sep = ",", none = "") {
    const cell = (v, t) => {
        if (v === null) return none;
        if (typeof v === "number") return t === 1 ? real(v) : String(v);
        if (Array.isArray(v)) v = JSON.stringify(v);
        return v === "" || v === none || /["\r\n]/.test(v) || v.includes(sep) ? '"' + v.replaceAll('"', '""') + '"' : v;
    };
    const line = (row, types) => row.map((v, i) => cell(v, types[i])).join(sep) + "\n";
    return line(result.columns, []) + result.rows.map(r => line(r, result.types)).join("");
}

// ── JSON ─────────────────────────────────────────────────────────────

/** A number that JSON.parse would change: a whole one past 2^53, or one written as a fraction that is whole (1.0). */
class Written {
    constructor(text) { this.text = text; this.whole = !/[.eE]/.test(text); }
}
const MARK = "\u0001number:", MARKED = /"\\u0001number:([-+.0-9eE]+)"/g;

function parse(s, line) {
    // Such a number goes through JSON.parse as a marked text. A text is matched first, so none inside one is touched.
    if (/[0-9]{16}|[0-9][.eE]/.test(s)) {
        s = s.replace(/"(?:[^"\\]|\\.)*"|-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/g, (m) => {
            if (m[0] === '"' || /^-?0[0-9]/.test(m)) return m;
            const x = Number(m), kept = /[.eE]/.test(m) ? !Number.isInteger(x) : Number.isSafeInteger(x);
            return kept ? m : `"\\u0001number:${m}"`;
        });
    }
    try { return JSON.parse(s); }
    catch (e) { throw new Error((line ? `line ${line}: ` : "") + `not JSON: ${e.message}`); }
}

/** The value of a key: a marked number as Written, everything else as it is. */
const unmark = (v) => typeof v === "string" && v.startsWith(MARK) ? new Written(v.slice(MARK.length)) : v ?? null;
const compact = (v) => v instanceof Written ? v.text : JSON.stringify(v).replace(MARKED, "$1");

/** `["object", rows]` for a list of objects or a single one, `["line", rows]` for an object a line; `rows()` gives
 *  `[number, object]`. */
export function objectsOf(text) {
    const trimmed = text.trimStart(), at = trimmed.indexOf("\n");
    const first = at < 0 ? trimmed : trimmed.slice(0, at);
    if (first.startsWith("{") && at >= 0 && trimmed.slice(at).trim()) {
        let line = true;
        try { JSON.parse(first); } catch { line = false; }          // one object over several lines
        if (line) return ["line", function* () {
            let n = 0;
            for (const s of text.split("\n")) if (n++, s.trim()) yield [n, parse(s, n)];
        }];
    }
    if (!first) return ["object", function* () {}];
    let whole = parse(text, 0);
    if (!Array.isArray(whole)) whole = [whole];
    return ["object", function* () { let n = 0; for (const o of whole) yield [++n, o]; }];
}

export const isObject = (o) => typeof o === "object" && o !== null && !Array.isArray(o);
export const valueAt = (o, key) => Object.hasOwn(o, key) ? unmark(o[key]) : null;

export function dumpJson(result, format) {
    const { columns, types, rows } = result;
    const twice = columns.find((c, i) => columns.indexOf(c) < i);
    if (twice !== undefined) throw new Error(`two columns are called ${twice}: name them with AS`);
    const names = columns.map(c => JSON.stringify(c) + ": ");
    const lines = rows.map(r => "{" + r.map((v, i) => names[i] +
        (types[i] === 1 && v !== null ? real(v) : JSON.stringify(v))).join(", ") + "}");
    if (format === "jsonl") return lines.map(s => s + "\n").join("");
    return lines.length ? "[\n" + lines.join(",\n") + "\n]\n" : "[]\n";
}

// ── Types ────────────────────────────────────────────────────────────

/** A name a table takes: letters, digits and _, 63 at most. */
export function cleanName(raw, place) {
    const name = raw.replace(/^[^A-Za-z0-9_]+|[^A-Za-z0-9_]+$/g, "").replace(/[^A-Za-z0-9_]+/g, "_").slice(0, 63);
    return name || `column_${place}`;
}

/** A date, or a date with a time, as the server reads it, in UTC; null when it is none or finer than a millisecond. */
export function dateOf(s) {
    const m = DATE.exec(s);
    if (!m) return null;
    const [y, mo, d, h, mi, sec] = [m[1], m[2], m[3], m[4], m[5], m[6]].map(x => Number(x || 0)), frac = m[7] || "";
    if (/[1-9]/.test(frac.slice(3)) || y === 0 || h > 23 || mi > 59 || sec > 59) return null;
    const t = new Date(0);
    t.setUTCFullYear(y, mo - 1, d);
    if (t.getUTCMonth() !== mo - 1 || t.getUTCDate() !== d) return null;
    let off = 0;
    if (m[9]) {
        off = Number(m[10]) * 60 + Number(m[11] || 0);
        if (off > 14 * 60 || Number(m[11] || 0) > 59) return null;
        if (m[9] === "-") off = -off;
    }
    t.setUTCHours(h, mi - off, sec, Number((frac + "000").slice(0, 3)));
    const year = t.getUTCFullYear();
    return year < 1 || year > 9999 ? null : t.toISOString();
}

/** A number that a double holds as it is written: 17 digits at most. */
function isReal(s) {
    if (!isNumber(s)) return false;
    let digits = s.split(/[eE]/)[0].replace("-", "");
    if (digits.includes(".")) digits = digits.replace(/0+$/, "").replace(".", "");
    return digits.replace(/^0+/, "").length <= 17;
}

const unwrap = (x) => { const v = unmark(x); return v instanceof Written ? Number(v.text) : v; };
/** The numbers of a list, or null when it is no list of numbers. */
function numbersOf(v) {
    if (!Array.isArray(v) || !v.length) return null;
    const out = v.map(unwrap);
    return out.every(x => typeof x === "number" && Math.abs(x) <= F32) ? out : null;
}

/** Whether a 32-bit number holds x, as it is or in the digits it is written with. */
function held(x) {
    const f = Math.fround(x);
    return f === x || [6, 7, 8, 9].some(k => Number(f.toPrecision(k)) === x);
}

/** One column of a file, and what its values were so far. */
export class Column {
    constructor(raw, json = false) {
        this.raw = raw; this.json = json; this.name = raw; this.type = "";
        this.text = false;              // nothing but TEXT is left: no need to look further
        this.kinds = new Set();
        this.seen = this.empty = 0;
        this.size = 0;                  // of its lists; -1 when they differ
        this.held = true;               // 32 bits are enough for each number of its lists
    }

    see(v) {
        if (v === null) return;
        this.seen++;
        if (this.text) return;
        let kind;
        if (typeof v === "string") kind = this.#text(v);
        else if (typeof v === "boolean") kind = "b";
        else if (v instanceof Written) kind = v.whole ? "s" : "f";
        else if (typeof v === "number") kind = Number.isInteger(v) ? "i" : "f";
        else kind = this.#list(v);
        this.kinds.add(kind);
        if (kind === "s") this.text = true;
    }

    #text(s) {
        if (this.json) return dateOf(s) ? "d" : "s";
        const t = bare(s);
        if (INT.test(t)) return Number.isSafeInteger(Number(t)) ? "i" : "s";
        if (isReal(t)) return "f";
        if (dateOf(t)) return "d";
        if (t[0] === "[" && t.endsWith("]")) try { return this.#list(JSON.parse(t)); } catch { /* a text */ }
        return "s";
    }

    #list(v) {
        const nums = numbersOf(v);
        if (!nums) return "s";
        const n = nums.length;
        this.size = this.size === 0 || this.size === n ? n : -1;
        if (n < 16 && this.held) this.held = nums.every(held);
        return "l";
    }

    guess() {
        const only = (...k) => this.kinds.size > 0 && [...this.kinds].every(x => k.includes(x));
        if (only("i", "b")) return "INTEGER";
        if (only("i", "f")) return "REAL";
        if (only("d")) return "DATETIME";
        if (only("l") && this.size > 1 && this.held && !this.empty) return `VECTOR(${this.size})`;
        return "TEXT";
    }
}

function show(v) {
    const s = typeof v === "string" ? v : compact(v);
    return "'" + (s.length < 40 ? s : s.slice(0, 37) + "...") + "'";
}
const nothing = (v) => v === null || v === "";

const TO = {
    s: (v) => v === null ? "n" : "s" + esc(typeof v === "string" ? v : compact(v)),
    i: (v) => {
        if (nothing(v)) return "n";
        if (typeof v === "boolean") return v ? "i1" : "i0";
        const x = v instanceof Written ? Number(v.text) : typeof v === "string" && INT.test(bare(v)) ? Number(v) : v;
        if (Number.isSafeInteger(x)) return "i" + (x || 0);
        throw new Error(`${show(v)} is no whole number under 2^53`);
    },
    f: (v) => {
        if (nothing(v)) return "n";
        const x = v instanceof Written ? Number(v.text) : typeof v === "string" && isNumber(bare(v)) ? Number(v) : v;
        if (typeof x === "number" && Number.isFinite(x)) return "f" + x;
        throw new Error(`${show(v)} is no number`);
    },
    d: (v) => {
        if (nothing(v)) return "n";
        const t = typeof v === "string" ? bare(v) : null, d = t === null ? null : dateOf(t);
        if (d) return "s" + d;
        const ms = t !== null && INT.test(t) ? Number(t) : v;       // milliseconds since 1970
        if (Number.isSafeInteger(ms)) return "i" + ms;
        throw new Error(`${show(v)} is no date like 2026-12-31 or 2026-12-31T23:59:59Z`);
    },
    l: (v) => {
        if (nothing(v)) return "n";
        let w = v;
        if (typeof v === "string") try { w = JSON.parse(v); } catch { w = null; }
        const nums = numbersOf(w);
        if (nums) return "s[" + nums.join(",") + "]";
        throw new Error(`${show(v)} is no list of numbers`);
    },
};
const BASE = {
    i: "INTEGER INT BIGINT SMALLINT TINYINT BOOLEAN BOOL", f: "REAL FLOAT DOUBLE NUMERIC DECIMAL",
    d: "DATETIME TIMESTAMP", s: "TEXT VARCHAR CHAR CHARACTER STRING", l: "VECTOR",
};

/** From a cell or a JSON value to the value behind a statement, for a column of this type; throws when it is none. */
export function converter(type) {
    const word = (/^\s*([A-Za-z]+)/.exec(type)?.[1] ?? "").toUpperCase();
    const base = word && Object.keys(BASE).find(k => BASE[k].split(" ").includes(word));
    if (!base) throw new Error(`no such type: ${JSON.stringify(type)}`);
    return TO[base];
}
