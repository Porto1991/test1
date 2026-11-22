// Cloudflare Pages: the home page "/" goes to /en/ for visitors outside Italy (IP country),
// unless they chose a language (cookie dv_it / dv_en). Only "/" runs this (see _routes.json).
export async function onRequest({ request, next }) {
  const url = new URL(request.url);
  if (url.pathname !== "/") return next();
  const cookie = request.headers.get("Cookie") || "";
  if (/(?:^|;\s*)dv_en=/.test(cookie)) return Response.redirect(new URL("/en/", url), 302);
  if (/(?:^|;\s*)dv_it=/.test(cookie)) return next();
  const country = (request.cf && request.cf.country) || "IT";
  if (["IT", "SM", "VA"].includes(country)) return next();
  return Response.redirect(new URL("/en/", url), 302);
}
