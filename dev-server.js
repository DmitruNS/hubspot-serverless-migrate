// dev-server.js - run project endpoint functions locally.
// Usage, from the project root: node dev-server.js [port]
// Serves every src/app/functions/*-hsmeta.json at http://localhost:<port>/hs/serverless/<path>
// and reloads your code on each request, so a save is live on the next call.
const http = require("http");
const fs = require("fs");
const path = require("path");

const PORT = Number(process.argv[2]) || 3000;
const SRC = path.join(process.cwd(), "src");
const FN_DIR = path.join(SRC, "app", "functions");

// Secrets: process.env.NAME on HubSpot, a local .env file here (never commit it).
if (fs.existsSync(".env")) {
  for (const line of fs.readFileSync(".env", "utf8").split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/);
    if (m) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
}

function routes() {
  const map = {};
  for (const f of fs.readdirSync(FN_DIR).filter((f) => f.endsWith("-hsmeta.json"))) {
    const { config } = JSON.parse(fs.readFileSync(path.join(FN_DIR, f), "utf8"));
    map[config.endpoint.path] = { file: path.join(SRC, config.entrypoint), methods: config.endpoint.methods };
  }
  return map;
}

http.createServer((req, res) => {
  const url = new URL(req.url, `http://localhost:${PORT}`);
  const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type" };
  if (req.method === "OPTIONS") return res.writeHead(204, cors).end();
  const route = routes()[url.pathname.replace(/^\/hs\/serverless\//, "")];
  if (!route) return res.writeHead(404, cors).end("no such endpoint");
  if (!route.methods.includes(req.method)) return res.writeHead(405, cors).end("method not allowed");

  let raw = "";
  req.on("data", (c) => (raw += c));
  req.on("end", async () => {
    const params = {};
    for (const [k, v] of url.searchParams) (params[k] = params[k] || []).push(v); // arrays of strings, as on HubSpot
    let body = {};
    try { if (raw) body = JSON.parse(raw); } catch { return res.writeHead(400, cors).end("send JSON"); }

    for (const k of Object.keys(require.cache)) if (k.startsWith(FN_DIR)) delete require.cache[k]; // pick up edits
    try {
      const out = await require(route.file).main({ params, body, headers: req.headers });
      const resBody = typeof out.body === "string" ? out.body : JSON.stringify(out.body);
      res.writeHead(out.statusCode || 200, { "Content-Type": "application/json", ...cors, ...out.headers }).end(resBody);
    } catch (err) {
      console.error(err);
      res.writeHead(500, cors).end(String(err.stack || err));
    }
  });
}).listen(PORT, () => console.log(`http://localhost:${PORT}/hs/serverless/<path>`));
