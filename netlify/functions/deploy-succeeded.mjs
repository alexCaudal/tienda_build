// IndexNow after each published production deploy: the build lists the pages that are new or changed against the
// sitemap that was live before (seo/build_site.py → indexnow → /indexnow.json); this sends that list to IndexNow, so
// Bing (and Yandex, Seznam, Naver) recrawl them now instead of on their next sitemap visit. ChatGPT search relies on
// Bing's index. Google doesn't use IndexNow.
// Netlify runs a function named after the event (deploy-succeeded) on every successful deploy and signs the events it
// triggers, so nobody can call it from outside. Nothing here can break the site: any error ends up in the log only.
const SITE = String(process.env.SITE_URL || "https://fintienda.mx").replace(/\/+$/, "");
// Public by design: IndexNow checks that https://fintienda.mx/<KEY>.txt contains it. Same as INDEXNOW_KEY in seo/build_site.py.
export const KEY = "c61d9f3dc02b4a25874f4652d1bd75ff";
const MAX = 10000; // IndexNow takes up to 10,000 URLs per request

/** The URLs of /indexnow.json that belong to the site (anything else IndexNow would reject for the whole batch). */
export function pick(list, site = SITE) {
  const seen = new Set();
  for (const u of Array.isArray(list) ? list : []) {
    if (typeof u === "string" && u.startsWith(site + "/") && !seen.has(u)) seen.add(u);
  }
  return [...seen].slice(0, MAX);
}

export default async (req) => {
  let p = {};
  try { const body = await req.json(); p = body?.payload || body || {}; } catch { /* no body */ }
  // deploy previews and branch deploys don't change what's on fintienda.mx
  if (p.context && p.context !== "production") return new Response("skip\n");
  try {
    const list = await fetch(`${SITE}/indexnow.json`, { headers: { "cache-control": "no-cache" } });
    const urls = list.ok ? pick((await list.json())?.urls) : [];
    if (!urls.length) {
      console.log("indexnow: sin páginas nuevas o cambiadas");
      return new Response("ok\n");
    }
    const r = await fetch("https://api.indexnow.org/indexnow", {
      method: "POST",
      headers: { "content-type": "application/json; charset=utf-8" },
      body: JSON.stringify({ host: new URL(SITE).host, key: KEY, keyLocation: `${SITE}/${KEY}.txt`, urlList: urls }),
    });
    // 200 or 202: accepted. 403: the key file is missing or different. 422: a URL is not on this host.
    console.log(`indexnow: ${urls.length} URL → HTTP ${r.status}`);
  } catch (e) {
    console.log(`indexnow: ${String(e?.message || e).slice(0, 200)}`);
  }
  return new Response("ok\n");
};
