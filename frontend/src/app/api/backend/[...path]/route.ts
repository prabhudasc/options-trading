import { NextRequest, NextResponse } from "next/server";

const UPSTREAM_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.BACKEND_API_URL ||
  "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const API_AUTH_KEY = (process.env.API_AUTH_KEY || "").trim();

function isSameOriginMutation(req: NextRequest): boolean {
  const method = req.method.toUpperCase();
  if (method === "GET" || method === "HEAD" || method === "OPTIONS") {
    return true;
  }
  const origin = req.headers.get("origin");
  if (!origin) {
    // Reject Origin-less mutations (blocks unauthenticated curl / non-browser bypasses of API_AUTH_KEY)
    return false;
  }
  const host = req.headers.get("x-forwarded-host") || req.headers.get("host");
  if (!host) return false;
  try {
    const parsedOrigin = new URL(origin);
    return parsedOrigin.host.toLowerCase() === host.toLowerCase();
  } catch {
    return false;
  }
}

async function handleProxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  if (!isSameOriginMutation(req)) {
    return NextResponse.json(
      { detail: "Cross-origin mutating request blocked by same-origin proxy policy." },
      { status: 403 }
    );
  }

  const { path } = await context.params;
  const joinedPath = (path || []).map((seg) => encodeURIComponent(seg)).join("/");
  const search = req.nextUrl.search || "";
  const upstreamUrl = `${UPSTREAM_BASE}/${joinedPath}${search}`;

  const headers = new Headers();
  const accept = req.headers.get("accept");
  if (accept) headers.set("accept", accept);
  const contentType = req.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  if (API_AUTH_KEY) {
    headers.set("authorization", `Bearer ${API_AUTH_KEY}`);
  }

  const method = req.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";
  const body = hasBody ? await req.arrayBuffer() : undefined;

  try {
    const upstreamRes = await fetch(upstreamUrl, {
      method,
      headers,
      body: hasBody && body && body.byteLength > 0 ? body : undefined,
      cache: "no-store",
    });

    const outHeaders = new Headers();
    const outCt = upstreamRes.headers.get("content-type");
    if (outCt) outHeaders.set("content-type", outCt);
    const outCc = upstreamRes.headers.get("cache-control");
    if (outCc) outHeaders.set("cache-control", outCc);

    return new Response(upstreamRes.body, {
      status: upstreamRes.status,
      statusText: upstreamRes.statusText,
      headers: outHeaders,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Backend upstream unreachable";
    return NextResponse.json({ detail: `Backend proxy error: ${msg}` }, { status: 502 });
  }
}

export const dynamic = "force-dynamic";

export const GET = handleProxy;
export const POST = handleProxy;
export const PUT = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
