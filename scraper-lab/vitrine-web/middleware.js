import { next } from "@vercel/functions";
import { validar, libera, lerCookie, COOKIE } from "./api/_sessao.js";

// /painel e a escolha de vertical; /v/<id>/ e o painel de cada vertical (pagina e data.js).
// Cada usuario so abre as verticais que estao na sessao dele.
// "/", "/pt" e "/es": pedido com Accept: text/markdown recebe o index.md do idioma (30/11/2026).
export const config = { matcher: ["/", "/pt", "/pt/", "/es", "/es/", "/painel", "/painel/:path*", "/v/:path*"] };
const PUBLICAS = new Set(["/", "/pt", "/pt/", "/es", "/es/"]);

export default async function middleware(req) {
  const url = new URL(req.url);
  if (PUBLICAS.has(url.pathname)) {
    if (!(req.headers.get("accept") || "").includes("text/markdown")) return next();
    url.pathname = `${url.pathname.replace(/\/?$/, "/")}index.md`;
    return new Response(null, { headers: { "x-middleware-rewrite": url.toString() } });
  }
  const sessao = await validar(lerCookie(req, COOKIE), process.env.RIVAL_SEGREDO);
  if (!sessao) return Response.redirect(new URL("/?entrar=1#entrar", req.url), 307);
  const m = new URL(req.url).pathname.match(/^\/v\/([a-z0-9-]+)/);
  if (m && !libera(sessao, m[1])) return Response.redirect(new URL("/painel?sem=1", req.url), 307);
  return next();
}
