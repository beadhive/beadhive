//! Unit checks of the wire module against literal Python output (copied from `CPython`
//! 3.12's `json.dumps` / `repr`). The differential against a live interpreter and the
//! recorded M3 corpus is `tests/wire_conformance.rs`.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use serde_json::{json, Map, Value};

use super::*;

#[test]
fn float_repr_matches_python() {
    for (value, python) in [
        (1e16, "1e+16"),
        (1e15, "1000000000000000.0"),
        (0.0001, "0.0001"),
        (0.00001, "1e-05"),
        (1.5e-7, "1.5e-07"),
        (123_456_789_012_345_678.0, "1.2345678901234568e+17"),
        (0.1, "0.1"),
        (-2.5, "-2.5"),
        (1e100, "1e+100"),
        (5e-324, "5e-324"),
        (f64::MAX, "1.7976931348623157e+308"),
        (100.0, "100.0"),
        (12345.678, "12345.678"),
        (0.0, "0.0"),
        (-0.0, "-0.0"),
        // Exact ties: the doubles are exactly ...393.25, ...915.25 and ...052.75, halfway
        // between two shortest candidates (the literals are Rust's own shortest form). Python
        // takes the even last digit both ways.
        (771_879_761_259_393.3, "771879761259393.2"),
        (674_944_801_076_915.3, "674944801076915.2"),
        (634_004_877_786_052.8, "634004877786052.8"),
        (f64::NAN, "NaN"),
        (f64::NEG_INFINITY, "-Infinity"),
    ] {
        assert_eq!(py_float_repr(value), python, "{value:e}");
    }
}

#[test]
fn compact_separators_ensure_ascii_and_order() {
    let v = parse(r#"{"a": [1, {}, []], "é": "\u007f😀—"}"#).unwrap();
    assert_eq!(
        Dumps::COMPACT.dumps(&v).unwrap(),
        r#"{"a": [1, {}, []], "\u00e9": "\u007f\ud83d\ude00\u2014"}"#
    );
    // Not sorted: `z` stays ahead of `a`.
    let v = parse(r#"{"z": 1, "a": 2}"#).unwrap();
    assert_eq!(Dumps::COMPACT.dumps(&v).unwrap(), r#"{"z": 1, "a": 2}"#);
}

#[test]
fn indent_layout_matches_python() {
    let v = json!({"a": [1, {}, []], "b": {"c": null}, "d": [[]]});
    assert_eq!(
        Dumps::JSONOUT.dumps(&v).unwrap(),
        "{\n  \"a\": [\n    1,\n    {},\n    []\n  ],\n  \"b\": {\n    \"c\": null\n  },\n  \"d\": [\n    []\n  ]\n}"
    );
    assert_eq!(Dumps::JSONOUT.dumps(&json!([])).unwrap(), "[]");
    assert_eq!(Dumps::JSONOUT.dumps(&json!({})).unwrap(), "{}");
}

#[test]
fn ensure_ascii_off_keeps_utf8_and_del_but_escapes_controls() {
    let v = Value::from("é\x7f\u{1}\n\"\\/");
    assert_eq!(
        Dumps::INDENT2_UTF8.dumps(&v).unwrap(),
        "\"é\x7f\\u0001\\n\\\"\\\\/\""
    );
}

#[test]
fn envelope_leads_and_a_payload_key_keeps_its_place() {
    let mut payload = Map::new();
    payload.insert("ok".into(), Value::from(true));
    payload.insert("command".into(), Value::from("shadowed"));
    let v = envelope("setup check", 1, payload);
    assert_eq!(
        emit(&v).unwrap(),
        "{\n  \"schema_version\": 1,\n  \"command\": \"shadowed\",\n  \"ok\": true\n}\n"
    );
}

#[test]
fn parse_refuses_what_it_cannot_re_emit() {
    for bad in [
        "NaN",
        "[Infinity]",
        "{\"a\": 1} trailing",
        r#""\ud800""#,
        "18446744073709551616",
        "[-9223372036854775809]",
        "{\"k\": 100000000000000000000}",
        "1e400",
    ] {
        assert!(parse(bad).is_err(), "{bad}");
    }
    // The widest integers that do fit, and an integer-looking string (with an escaped
    // quote before it), pass.
    for good in [
        "18446744073709551615",
        "-9223372036854775808",
        r#"{"a\"1": "100000000000000000000"}"#,
    ] {
        assert!(parse(good).is_ok(), "{good}");
    }
}

#[test]
fn every_schema_round_trips_its_urn() {
    for s in Schema::ALL {
        assert_eq!(Schema::for_urn(s.urn()), Some(s));
    }
    assert_eq!(Schema::for_urn(JSON_VALUE_V1), Some(Schema::JsonValue));
    assert_eq!(
        Schema::for_urn("urn:beadhive:wire-schema:bh.hive-ready:1"),
        None
    );
    assert!(Schema::JsonValue.parse("[1, \"x\", null]").is_ok());
}
