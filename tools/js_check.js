// 画面のスクリプトの構文点検（node tools/js_check.js）。html の <script> と、static 直下・static/v2・static/pwa の .js を node --check に通す
const fs = require("fs"), os = require("os"), path = require("path"), cp = require("child_process");
const htmls = ["static/index.html", "static/login.html", ...fs.readdirSync("static/v2").filter((f) => f.endsWith(".html")).map((f) => "static/v2/" + f)];
const jss = ["static", "static/v2", "static/pwa"].flatMap((d) => fs.readdirSync(d).filter((f) => f.endsWith(".js")).map((f) => d + "/" + f));
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "jscheck-"));
let bad = 0;
const check = (name, file) => { try { cp.execFileSync("node", ["--check", file], {stdio: "pipe"}); } catch (e) { bad++; console.log("NG", name, String(e.stderr).slice(0, 400)); } };
for (const f of htmls) {
  const js = [...fs.readFileSync(f, "utf8").matchAll(/<script(?![^>]*(src|importmap|type=.module))[^>]*>([\s\S]*?)<\/script>/g)].map((m) => m[2]).join("\n");
  const tmp = path.join(tmpDir, f.replace(/\//g, "_") + ".js"); fs.writeFileSync(tmp, js);   // 普通のスクリプト
  check(f, tmp);
}
for (const f of jss) {
  const src = fs.readFileSync(f, "utf8"), isModule = /^\s*(import|export)\s/m.test(src);       // film.js は import を使う
  const tmp = path.join(tmpDir, f.replace(/\//g, "_").replace(/\.js$/, isModule ? ".mjs" : ".js")); fs.writeFileSync(tmp, src);
  check(f, tmp);
}
fs.rmSync(tmpDir, {recursive: true, force: true});
console.log(bad ? bad + " file(s) with syntax errors" : `all scripts OK（${htmls.length + jss.length} 個）`);
process.exit(bad ? 1 : 0);
