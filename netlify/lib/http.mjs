// Small helpers shared by the functions.
export const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });

// Same-origin guard: browsers send Origin on POST; reject posts from other sites.
export function originAllowed(req) {
  const origin = req.headers.get("origin");
  if (!origin) return true; // server-to-server / tests
  try { if (origin === new URL(req.url).origin) return true; } catch { /* fall through */ } // page and function share the host
  const allowed = [process.env.URL, process.env.DEPLOY_PRIME_URL, process.env.DEPLOY_URL, ...(process.env.ALLOWED_ORIGINS || "").split(",")]
    .filter(Boolean).map((u) => { try { return new URL(u.trim()).origin; } catch { return null; } }).filter(Boolean);
  return allowed.length === 0 || allowed.includes(origin);
}

export async function readJson(req) {
  try { return await req.json(); } catch { return null; }
}

// Run after the response when the platform supports it (Netlify context.waitUntil), otherwise await.
export async function background(context, promise) {
  if (context && typeof context.waitUntil === "function") context.waitUntil(promise);
  else await promise;
}
