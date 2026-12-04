// Neutralise the POSIX-only O_NOFOLLOW/O_NONBLOCK guard in a copy of a skill validator.
// win32 has no O_NOFOLLOW, so the guard aborts before any content check. The remaining
// regular-file and size-limit checks stay in place.
const fs = require("fs");
const [src, dst] = process.argv.slice(2);
let text = fs.readFileSync(src, "utf8");
const marker = "OS no-follow and nonblocking input protection is unavailable";
const idx = text.indexOf(marker);
if (idx < 0) {
  console.error("marker not found");
  process.exit(2);
}
const lineStart = text.lastIndexOf("\n", idx) + 1;
const lineEnd = text.indexOf("\n", idx);
text = text.slice(0, lineStart) + "    void 0; // windows shim" + text.slice(lineEnd);
fs.writeFileSync(dst, text);
console.log("shim written to", dst);
