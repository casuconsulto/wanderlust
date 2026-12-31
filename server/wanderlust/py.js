// python-semantics helpers for the javascript (bun) port
// (oz 2026-12-31 python->js): json.dumps shape (separators
// ", " / ": ", ensure_ascii, float repr with trailing .0),
// round-half-even, and a PyFloat marker so sqlite REAL values
// keep their float identity through json (1234.0, not 1234) —
// the api/export bytes match the python service, and rollback
// reads the same stores.

export class PyFloat {
  constructor(value) { this.value = Number(value); }
  valueOf() { return this.value; }
  toString() { return pyFloatRepr(this.value); }
  [Symbol.toPrimitive]() { return this.value; }
}
export const F = (v) => (v === null || v === undefined ? null : new PyFloat(v));
export const num = (v) => (v instanceof PyFloat ? v.value : v);

export function pyFloatRepr(n) {
  // python repr(float): shortest round-trip, always "." or exponent.
  if (Number.isNaN(n)) return "nan";
  if (!Number.isFinite(n)) return n > 0 ? "inf" : "-inf";
  let s = String(n);
  if (/^-?\d+$/.test(s)) s += ".0";
  return s.replace(/e([+-])(\d)$/, "e$10$2");
}

function pyJsonString(s) {
  let out = '"';
  for (const ch of s) {
    const c = ch.codePointAt(0);
    if (ch === '"') out += '\\"';
    else if (ch === "\\") out += "\\\\";
    else if (ch === "\n") out += "\\n";
    else if (ch === "\r") out += "\\r";
    else if (ch === "\t") out += "\\t";
    else if (ch === "\b") out += "\\b";
    else if (ch === "\f") out += "\\f";
    else if (c < 0x20) out += "\\u" + c.toString(16).padStart(4, "0");
    else if (c < 0x7f) out += ch;
    else if (c <= 0xffff) out += "\\u" + c.toString(16).padStart(4, "0");
    else {
      const v = c - 0x10000;
      out += "\\u" + (0xd800 + (v >> 10)).toString(16) +
             "\\u" + (0xdc00 + (v & 0x3ff)).toString(16);
    }
  }
  return out + '"';
}

export function pyJson(obj) {
  if (obj === null || obj === undefined) return "null";
  if (obj instanceof PyFloat) {
    const n = obj.value;
    if (!Number.isFinite(n))
      return Number.isNaN(n) ? "NaN" : n > 0 ? "Infinity" : "-Infinity";
    return pyFloatRepr(n);
  }
  if (typeof obj === "boolean") return obj ? "true" : "false";
  if (typeof obj === "number") {
    if (!Number.isFinite(obj))
      return Number.isNaN(obj) ? "NaN" : obj > 0 ? "Infinity" : "-Infinity";
    return Number.isInteger(obj) && Math.abs(obj) < 1e16
      ? String(obj) : pyFloatRepr(obj);
  }
  if (typeof obj === "string") return pyJsonString(obj);
  if (Array.isArray(obj)) return "[" + obj.map(pyJson).join(", ") + "]";
  const parts = [];
  for (const [k, v] of Object.entries(obj)) {
    if (v === undefined) continue;
    parts.push(pyJsonString(k) + ": " + pyJson(v));
  }
  return "{" + parts.join(", ") + "}";
}

// python json.dump(obj, indent=1): separators (",", ": "), one
// space per level, empty containers inline.
export function pyJsonIndent(obj, indent = 1) {
  const pad = (level) => " ".repeat(indent * level);
  const render = (value, level) => {
    if (Array.isArray(value)) {
      if (!value.length) return "[]";
      return "[\n" + value.map((v) => pad(level + 1) + render(v, level + 1))
        .join(",\n") + "\n" + pad(level) + "]";
    }
    if (value && typeof value === "object" && !(value instanceof PyFloat)) {
      const entries = Object.entries(value).filter(([, v]) => v !== undefined);
      if (!entries.length) return "{}";
      return "{\n" + entries.map(([k, v]) =>
        pad(level + 1) + pyJson(k) + ": " + render(v, level + 1))
        .join(",\n") + "\n" + pad(level) + "}";
    }
    return pyJson(value);
  };
  return render(obj, 0);
}

// python round(x, ndigits): round-half-even of the exact binary
// double (round(2.675, 2) == 2.67, the stored double is below the
// tie). computed exactly with BigInt rational arithmetic on the
// double's mantissa/exponent, so .xx5 boundaries match python.
export function pyRoundScaledInt(x, ndigits = 0) {
  const v = num(x);
  if (v === 0) return 0n;
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, Math.abs(v));
  const bits = view.getBigUint64(0);
  const expBits = Number((bits >> 52n) & 0x7ffn);
  let mantissa = bits & ((1n << 52n) - 1n);
  let exp;
  if (expBits === 0) exp = -1074;
  else { mantissa |= 1n << 52n; exp = expBits - 1075; }
  // |v| = mantissa * 2**exp; scaled = |v| * 10**ndigits
  let numerator = mantissa, denominator = 1n;
  if (ndigits >= 0) numerator *= 10n ** BigInt(ndigits);
  else denominator *= 10n ** BigInt(-ndigits);
  if (exp >= 0) numerator <<= BigInt(exp);
  else denominator <<= BigInt(-exp);
  let quotient = numerator / denominator;
  const remainder = numerator % denominator;
  const twice = remainder * 2n;
  if (twice > denominator ||
      (twice === denominator && quotient % 2n === 1n))
    quotient += 1n;
  return v < 0 ? -quotient : quotient;
}

export function pyRound(x, ndigits = 0) {
  const v = num(x);
  if (!Number.isFinite(v)) return v;
  const scaled = pyRoundScaledInt(v, ndigits);
  return Number(scaled) / 10 ** ndigits;
}
export const pyRoundInt = (x) => Number(pyRoundScaledInt(x, 0));

// python f"{v:.2f}" etc: fixed-point, half-even on the exact double.
export function fmtFixed(v, digits) {
  const scaled = pyRoundScaledInt(v, digits);
  const sign = scaled < 0n ? "-" : "";
  const digitsStr = String(scaled < 0n ? -scaled : scaled)
    .padStart(digits + 1, "0");
  if (digits === 0) return sign + digitsStr;
  return sign + digitsStr.slice(0, -digits) + "." + digitsStr.slice(-digits);
}

// python repr() for the segment dedupe key: None / float / int.
// a plain integer number is a python int, PyFloat a python float —
// repr(1234) != repr(1234.0) and the dedupe key knows it.
export function pyRepr(v) {
  if (v === null || v === undefined) return "None";
  if (v instanceof PyFloat) return pyFloatRepr(v.value);
  if (typeof v === "number")
    return Number.isInteger(v) ? String(v) : pyFloatRepr(v);
  return String(v);
}

// python 3.12+ sum() over floats: Neumaier compensated summation,
// not naive left-to-right — averages at .xx5 boundaries differ.
export function pySum(values) {
  let sum = 0.0, c = 0.0;
  for (const raw of values) {
    const x = num(raw);
    const t = sum + x;
    if (Math.abs(sum) >= Math.abs(x)) c += (sum - t) + x;
    else c += (x - t) + sum;
    sum = t;
  }
  return sum + c;
}

// python html.escape(s, quote=True)
export function esc(value) {
  return String(value)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

// python f"{int(v):,}"
export function fmtIntComma(v) {
  const n = Math.trunc(num(v));
  const sign = n < 0 ? "-" : "";
  return sign + String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}
