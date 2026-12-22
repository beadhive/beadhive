// Runs cache_write_probe.py `save` with this action's environment (bh-jai6x3).  The runner
// passes inputs as INPUT_<NAME>; the token stays in the child's environment, never in argv.
const { spawnSync } = require("child_process");
const path = require("path");

const script = path.join(__dirname, "cache_write_probe.py");
const args = ["-I", script, "save", "--key", process.env.INPUT_KEY || "",
  "--summary", process.env.INPUT_SUMMARY || ""];
const done = spawnSync("python3", args, { stdio: "inherit", env: process.env });
process.exit(done.status === null ? 1 : done.status);
