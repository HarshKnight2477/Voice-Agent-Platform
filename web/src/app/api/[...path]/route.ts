import { forward } from "@/lib/forward";

// Used when the website is on Vercel and the API runs on another computer. Everywhere else
// /api never gets here: next.config.ts or the reverse proxy sends it to the API first.
export const dynamic = "force-dynamic";
export const maxDuration = 60;

const handler = (request: Request) =>
  forward(request, { origin: process.env.API_ORIGIN, secret: process.env.WEB_PROXY_SECRET });

export { handler as DELETE, handler as GET, handler as PATCH, handler as POST, handler as PUT };
