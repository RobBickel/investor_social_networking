const fs = require("fs");
const src = "/Users/robb/investor_social_networking/stl_vc_graph.html";
const out = "/Users/robb/investor_social_networking/stl_vc_network";
const KEY = "stl-vc-network-not-a-secret";
const L = fs.readFileSync(src, "utf8").split("\n");
// Locate sections by markers so edits to the page don't break the build.
const iData = L.findIndex(l => l.startsWith("const DATA = {"));
const iCode = L.findIndex(l => l.startsWith("const STATUS = {"));
const iEnd = L.lastIndexOf("</script>");
if (iData < 0 || iCode < 0 || iEnd < iCode) throw new Error("page markers not found");
const head = L.slice(0, iData - 1);      // everything before the inline <script>
const code = L.slice(iCode, iEnd);       // plain-text code
const tail = L.slice(iEnd);              // </script> onward
// The forEach statements that merge EXTRA_ORGS/EXTRA_EDGES/RESEARCH into DATA stay in plain code.
const mutStart = L.findIndex(l => l.startsWith("EXTRA_ORGS.forEach"));
let mutEnd = L.findIndex((l, i) => i > mutStart && l.startsWith("});")) + 1;
const mutation = L.slice(mutStart, mutEnd);
const pureData = L.slice(iData, mutStart).concat(L.slice(mutEnd, iCode)).join("\n");
const names = ["DATA","EXTRA_ORGS","EXTRA_EDGES","RESEARCH","EVENTS","PORTFOLIO","ADV","FORMD","LINKEDIN","HISTORY", "FOUNDERS"];
const obj = new Function(pureData + "\nreturn {" + names.join(",") + "};")();
const bytes = Buffer.from(JSON.stringify(obj), "utf8");
const k = Buffer.from(KEY, "utf8");
for (let i = 0; i < bytes.length; i++) bytes[i] ^= k[i % k.length];
fs.writeFileSync(out + "/data.js", "window.STL_ENC=\"" + bytes.toString("base64") + "\";\n");
const decrypt = `const KEY = "${KEY}";
const { ${names.join(", ")} } = (() => {
  const raw = Uint8Array.from(atob(window.STL_ENC), c => c.charCodeAt(0));
  const k = new TextEncoder().encode(KEY);
  for (let i = 0; i < raw.length; i++) raw[i] ^= k[i % k.length];
  return JSON.parse(new TextDecoder().decode(raw));
})();`;
const headOut = head.filter(l => !l.includes('claude:viewport'));
const html = ['<!doctype html>', '<html lang="en">', '<meta charset="utf-8">',
  '<meta name="viewport" content="width=device-width, initial-scale=1">']
  .concat(headOut, ['<script src="data.js?v=' + require('crypto').createHash('sha1').update(bytes).digest('hex').slice(0, 10) + '"></script>', '<script>', decrypt], mutation, code, tail);
fs.writeFileSync(out + "/index.html", html.join("\n"));
console.log("data.js", fs.statSync(out + "/data.js").size, "index.html", fs.statSync(out + "/index.html").size);
