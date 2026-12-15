import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
const config = new URL("../next.config.mjs", import.meta.url).href;
function load(vercel, origin) {
  const env = { ...process.env, VERCEL: vercel };
  delete env.API_INTERNAL_URL;
  if (origin !== undefined) env.API_INTERNAL_URL = origin;
  return spawnSync(process.execPath, ["--input-type=module", "-e", `const {default:c} = await import(${JSON.stringify(config)}); console.log(JSON.stringify(await c.rewrites()));`], {env, encoding:"utf8"});
}
test("local fallback remains available", () => {
  const r = load("0"); assert.equal(r.status, 0, r.stderr); assert.match(r.stdout, /localhost:8000/);
});
test("Docker internal origin remains available", () => {
  const r = load("0", "http://api:8000"); assert.equal(r.status, 0, r.stderr); assert.match(r.stdout, /http:\/\/api:8000/);
});
test("Vercel requires a configured HTTPS origin", () => {
  for (const origin of [undefined, "", "http://localhost:8000", "https://127.0.0.1", "https://example.com/path", "https://user:pass@example.com"]) {
    assert.notEqual(load("1", origin).status, 0, String(origin));
  }
});
test("valid origin preserves API rewrite", () => {
  const r = load("1", "https://api.example.com/"); assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(JSON.parse(r.stdout), [{source:"/api/:path*", destination:"https://api.example.com/api/:path*"}]);
});
