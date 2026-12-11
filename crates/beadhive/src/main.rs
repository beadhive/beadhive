//! The `bh` multicall binary. All logic lives in the library so tests can reach it.

use std::env;
use std::process::ExitCode;

fn main() -> ExitCode {
    beadhive::run(env::args_os().collect())
}
