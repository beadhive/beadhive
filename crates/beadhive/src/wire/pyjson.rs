//! Python's `json.dumps` bytes from `serde_json` (bh-j2yucg).
//!
//! What differs from `serde_json`'s own formatters, all reproduced here:
//!
//! - **Separators.** Without `indent`, Python writes `", "` and `": "`; with it, `","` at
//!   line ends and `": "`. `serde_json`'s compact form writes `","` and `":"`.
//! - **`ensure_ascii`** (Python's default). Every non-ASCII code point and DEL (0x7f) is
//!   `\uXXXX`, lowercase hex, a UTF-16 surrogate pair above U+FFFF. Off, they are raw.
//!   Both modes escape `"`, `\`, `\b \f \n \r \t` short and other controls as `\u00XX`,
//!   which `serde_json` already does.
//! - **Floats** are `float.__repr__` ([`py_float_repr`]): `1e-05`, `1e+16`, `1.0`.
//!
//! Integers, `true`, `false`, `null`, and empty containers (`[]`, `{}`) agree already.

use std::io;

use serde::Serialize;
use serde_json::ser::Formatter;
use serde_json::Value;

/// The `json.dumps` parameters this crate reproduces. Python's `separators` default with
/// them; `sort_keys` stays off (insertion order), as every bh emitter uses it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Dumps {
    /// `indent=`: `None` for one line, `Some(n)` for `n` spaces per level.
    pub indent: Option<usize>,
    /// `ensure_ascii=`.
    pub ensure_ascii: bool,
}

impl Dumps {
    /// `json.dumps(obj)`: one line, ASCII only. `bh hive context --hook-json` and
    /// `bh work show --json` print this.
    pub const COMPACT: Self = Self {
        indent: None,
        ensure_ascii: true,
    };

    /// `json.dumps(obj, indent=2)`: what `jsonout.emit` prints (its `default=str` has
    /// nothing to convert in a [`Value`]).
    pub const JSONOUT: Self = Self {
        indent: Some(2),
        ensure_ascii: true,
    };

    /// `json.dumps(obj, indent=2, ensure_ascii=False)`: the layout of bd's own `--json`,
    /// which `bh bd`, `bh work issue`, `bh work list` and `bh work ready` pass through.
    pub const INDENT2_UTF8: Self = Self {
        indent: Some(2),
        ensure_ascii: false,
    };

    /// `value` as `json.dumps` with these parameters writes it (no trailing newline).
    ///
    /// # Errors
    ///
    /// Only if serialization fails, which a [`Value`] does not: its keys are strings and
    /// its numbers finite.
    pub fn dumps(self, value: &Value) -> Result<String, serde_json::Error> {
        let mut out = Vec::new();
        let mut ser = serde_json::Serializer::with_formatter(&mut out, PyFormatter::new(self));
        value.serialize(&mut ser)?;
        // The formatter writes only ASCII escapes and fragments of valid `str`s.
        String::from_utf8(out).map_err(|e| serde_json::Error::io(io::Error::other(e)))
    }
}

/// `float.__repr__(value)`, the shortest digits that read back as `value`:
/// positional when the decimal exponent is in `-4..16`, else `d.ddde±XX`.
///
/// Non-finite values print as Python's `json.dumps` would (`NaN`, `Infinity`,
/// `-Infinity`); `serde_json` never hands one to a formatter.
#[must_use]
pub fn py_float_repr(value: f64) -> String {
    if value.is_nan() {
        return "NaN".to_string();
    }
    if value.is_infinite() {
        return if value < 0.0 { "-Infinity" } else { "Infinity" }.to_string();
    }
    if value == 0.0 {
        return if value.is_sign_negative() {
            "-0.0"
        } else {
            "0.0"
        }
        .to_string();
    }
    let (digits, exp) = shortest_digits(value.abs());
    let sign = if value < 0.0 { "-" } else { "" };
    // Python's `decpt`: the value is 0.<digits> x 10^decpt.
    let decpt = exp + 1;
    let n = i64::try_from(digits.len()).unwrap_or(i64::MAX);
    let zeros = |k: i64| "0".repeat(usize::try_from(k).unwrap_or(0));
    if decpt <= -4 || decpt > 16 {
        let (head, tail) = digits.split_at(1.min(digits.len()));
        let dot = if tail.is_empty() { "" } else { "." };
        let esign = if exp < 0 { '-' } else { '+' };
        format!("{sign}{head}{dot}{tail}e{esign}{:02}", exp.abs())
    } else if decpt <= 0 {
        format!("{sign}0.{}{digits}", zeros(-decpt))
    } else if decpt >= n {
        format!("{sign}{digits}{}.0", zeros(decpt - n))
    } else {
        let (int, frac) = digits.split_at(usize::try_from(decpt).unwrap_or(0));
        format!("{sign}{int}.{frac}")
    }
}

/// The shortest significant digits that read back as `value` (positive, finite) and the
/// decimal exponent of the first: `("12345", 2)` for 123.45.
///
/// Rust's `{:e}` is shortest round-trip as Python's `repr` is, but the two break an exact
/// tie differently: when the value lies exactly halfway between two shortest candidates
/// (`771879761259393.25`), Rust rounds the last digit up (`...393.3`) and Python's dtoa
/// rounds it to even (`...393.2`). The tie is detected on the exact expansion and settled
/// Python's way.
fn shortest_digits(value: f64) -> (String, i64) {
    let split = |sci: &str| -> (String, i64) {
        let (mantissa, exp) = sci.split_once('e').unwrap_or((sci, "0"));
        let digits = mantissa.chars().filter(char::is_ascii_digit).collect();
        (digits, exp.parse().unwrap_or(0))
    };
    let (digits, exp) = split(&format!("{value:e}"));
    // Every finite f64 has an exact decimal expansion of at most 767 significant digits.
    let (exact, exact_exp) = split(&format!("{value:.800e}"));
    let exact = exact.trim_end_matches('0');
    let n = digits.len();
    if exact_exp != exp || exact.len() != n + 1 || !exact.ends_with('5') {
        return (digits, exp);
    }
    // Halfway between `lower` and `lower + 1` in the last place: take the even one.
    let lower = exact.get(..n).unwrap_or_default();
    let even = if lower.ends_with(['0', '2', '4', '6', '8']) {
        Some(lower.to_string())
    } else {
        increment(lower)
    };
    match even {
        Some(even) if even.len() == n && reads_back(&even, exp, value) => (even, exp),
        _ => (digits, exp),
    }
}

/// `digits` plus one in the last place, `None` when it carries into a new digit.
fn increment(digits: &str) -> Option<String> {
    let mut out: Vec<u8> = digits.bytes().collect();
    for d in out.iter_mut().rev() {
        if *d == b'9' {
            *d = b'0';
        } else {
            *d += 1;
            return String::from_utf8(out).ok();
        }
    }
    None
}

/// Whether `0.d1d2... x 10^(exp + 1)` parses back to exactly `value`.
fn reads_back(digits: &str, exp: i64, value: f64) -> bool {
    let (head, tail) = digits.split_at(1.min(digits.len()));
    format!("{head}.{tail}0e{exp}").parse::<f64>() == Ok(value)
}

/// The `serde_json` [`Formatter`] behind [`Dumps`].
#[derive(Debug)]
struct PyFormatter {
    opts: Dumps,
    depth: usize,
    has_value: bool,
}

impl PyFormatter {
    fn new(opts: Dumps) -> Self {
        Self {
            opts,
            depth: 0,
            has_value: false,
        }
    }

    fn newline<W: ?Sized + io::Write>(&self, w: &mut W) -> io::Result<()> {
        if let Some(width) = self.opts.indent {
            w.write_all(b"\n")?;
            for _ in 0..self.depth * width {
                w.write_all(b" ")?;
            }
        }
        Ok(())
    }

    fn open<W: ?Sized + io::Write>(&mut self, w: &mut W, bracket: &[u8]) -> io::Result<()> {
        self.depth += 1;
        self.has_value = false;
        w.write_all(bracket)
    }

    fn close<W: ?Sized + io::Write>(&mut self, w: &mut W, bracket: &[u8]) -> io::Result<()> {
        self.depth = self.depth.saturating_sub(1);
        if self.has_value {
            self.newline(w)?;
        }
        w.write_all(bracket)
    }

    fn item<W: ?Sized + io::Write>(&self, w: &mut W, first: bool) -> io::Result<()> {
        if !first {
            w.write_all(if self.opts.indent.is_some() {
                b","
            } else {
                b", "
            })?;
        }
        self.newline(w)
    }
}

impl Formatter for PyFormatter {
    fn write_f64<W: ?Sized + io::Write>(&mut self, w: &mut W, value: f64) -> io::Result<()> {
        w.write_all(py_float_repr(value).as_bytes())
    }

    fn write_f32<W: ?Sized + io::Write>(&mut self, w: &mut W, value: f32) -> io::Result<()> {
        self.write_f64(w, f64::from(value))
    }

    fn write_string_fragment<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        fragment: &str,
    ) -> io::Result<()> {
        if !self.opts.ensure_ascii {
            return w.write_all(fragment.as_bytes());
        }
        let mut units = [0u16; 2];
        for c in fragment.chars() {
            if c.is_ascii() && c != '\x7f' {
                let mut buf = [0u8; 1];
                w.write_all(c.encode_utf8(&mut buf).as_bytes())?;
            } else {
                for unit in c.encode_utf16(&mut units) {
                    write!(w, "\\u{unit:04x}")?;
                }
            }
        }
        Ok(())
    }

    fn begin_array<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        self.open(w, b"[")
    }

    fn end_array<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        self.close(w, b"]")
    }

    fn begin_array_value<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.item(w, first)
    }

    fn end_array_value<W: ?Sized + io::Write>(&mut self, _w: &mut W) -> io::Result<()> {
        self.has_value = true;
        Ok(())
    }

    fn begin_object<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        self.open(w, b"{")
    }

    fn end_object<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        self.close(w, b"}")
    }

    fn begin_object_key<W: ?Sized + io::Write>(
        &mut self,
        w: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.item(w, first)
    }

    fn begin_object_value<W: ?Sized + io::Write>(&mut self, w: &mut W) -> io::Result<()> {
        w.write_all(b": ")
    }

    fn end_object_value<W: ?Sized + io::Write>(&mut self, _w: &mut W) -> io::Result<()> {
        self.has_value = true;
        Ok(())
    }
}
