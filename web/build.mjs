// Build the hosted upload web app (D-035) into dist/. No dependencies: Node 18+ only.
//
// Env (set in the Vercel project; none are secrets):
//   DEEPHOLD_API_URL  the API origin, e.g. https://deephold-api-dev.onrender.com (required)
//   WEB_APP_URL       this site's https origin; defaults to Vercel's production domain
//                     (VERCEL_PROJECT_PRODUCTION_URL). Must equal WEB_APP_URL on the API.
//
// Writes index.html (API URL, OAuth client and CSP in <meta> tags), app.js, app.css and the OAuth
// Client ID Metadata Document at /client-metadata.json, whose client_id is its own URL.
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, "src");
const out = join(here, "dist");

function httpsOrigin(name, value) {
  let url;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${name} is not a URL: ${value}`);
  }
  if (url.protocol !== "https:" || (url.pathname !== "/" && url.pathname !== "") || url.search ||
      url.hash || url.username || url.password || /:\d+\/?$/.test(value.trim()) ||
      !/^[a-z0-9.-]+$/.test(url.hostname)) {
    throw new Error(`${name} must be an https origin with no path or port, got ${value}`);
  }
  return url.origin;
}

const apiRaw = process.env.DEEPHOLD_API_URL;
const siteRaw =
  process.env.WEB_APP_URL ||
  (process.env.VERCEL_PROJECT_PRODUCTION_URL && `https://${process.env.VERCEL_PROJECT_PRODUCTION_URL}`);
if (!apiRaw) throw new Error("set DEEPHOLD_API_URL (e.g. https://deephold-api-dev.onrender.com)");
if (!siteRaw) throw new Error("set WEB_APP_URL (this site's https origin)");
const api = httpsOrigin("DEEPHOLD_API_URL", apiRaw);
const site = httpsOrigin("WEB_APP_URL", siteRaw);

// Scripts and styles from this origin only; fetches to the API and B2 (presigned PUTs).
// frame-ancestors cannot be set from a <meta> tag; vercel.json sends it as a header.
const csp = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self'",
  `connect-src ${api} https://*.backblazeb2.com`,
  "form-action 'self'",
  "base-uri 'none'",
].join("; ");

const metadata = {
  client_id: `${site}/client-metadata.json`,
  client_name: "Deephold",
  client_uri: `${site}/`,
  redirect_uris: [`${site}/`],
  grant_types: ["authorization_code"],
  response_types: ["code"],
  token_endpoint_auth_method: "none",
};

const escapeAttr = (s) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

rmSync(out, { recursive: true, force: true });
mkdirSync(out);
// The API fills the same placeholders when it serves this page at /upload (api/upload_page.py).
const fill = {
  __CSP__: csp,
  __API_URL__: api,
  __CLIENT_ID__: metadata.client_id,
  __REDIRECT_URI__: metadata.redirect_uris[0],
  __BASE__: "",
};
let html = readFileSync(join(src, "index.html"), "utf8");
for (const [key, value] of Object.entries(fill)) html = html.replaceAll(key, () => escapeAttr(value));
if (html.includes("__")) throw new Error("index.html has an unfilled placeholder");
writeFileSync(join(out, "index.html"), html);
copyFileSync(join(src, "app.js"), join(out, "app.js"));
copyFileSync(join(src, "app.css"), join(out, "app.css"));
writeFileSync(join(out, "client-metadata.json"), JSON.stringify(metadata, null, 2) + "\n");
console.log(`built web app for ${site} -> API ${api}`);
