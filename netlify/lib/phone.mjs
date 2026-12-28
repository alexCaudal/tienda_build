// Scope the pilot to the dedicated Netlify project. Never trust the request Host.
export const staging = (env = process.env) =>
  env.SITE_ID === "d0792aa5-e7d7-41e4-b3ff-c9c304809985" ||
  (!env.SITE_ID && env.URL === "https://tienda-build-valeria-staging.netlify.app");

export function international(value) {
  const number = String(value ?? "").trim().replace(/[\s().-]/g, "");
  return /^\+[1-9][0-9]{7,14}$/.test(number) ? number : "";
}
