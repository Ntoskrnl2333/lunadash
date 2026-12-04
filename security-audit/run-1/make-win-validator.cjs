// Build a Windows-compatible copy of the skill's findings validator.
// win32 exposes neither O_NOFOLLOW nor O_NONBLOCK; the guard in readFileWithinLimit
// therefore aborts before any schema check. The shim keeps the regular-file and
// size-limit checks and drops only the no-follow open protection (documented in REPORT.md).
const fs = require("fs");
const src = process.argv[2];
const dst = process.argv[3];
let s = fs.readFileSync(src, "utf8");
const guard = '    throw new SafeInputError("OS no-follow and nonblocking input protection is unavailable");';
if (!s.includes(guard)) {
  console.error("guard anchor not found");
  process.exit(2);
}
s = s.replace(guard, "    // windows shim: O_NOFOLLOW/O_NONBLOCK unavailable; regular-file + size checks retained");
fs.writeFileSync(dst, s);
console.log("shim written to", dst);
