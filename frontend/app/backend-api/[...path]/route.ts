import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const API_ORIGIN = (process.env.MEMORYMESH_API_BASE_URL ?? "http://localhost:8001").replace(/\/$/, "");
const REQUEST_HEADERS = ["accept", "authorization", "content-type", "idempotency-key"];
const RESPONSE_HEADERS_TO_SKIP = new Set([
  "connection", "content-encoding", "content-length", "keep-alive", "transfer-encoding",
]);

async function forward(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  const apiPath = path.map((segment) => encodeURIComponent(segment)).join("/");
  const incoming = new URL(request.url);
  const target = `${API_ORIGIN}/${apiPath}${incoming.search}`;
  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer(),
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json({ detail: "The MemoryMesh API could not be reached." }, { status: 502 });
  }

  const responseHeaders = new Headers();
  upstream.headers.forEach((value, name) => {
    if (!RESPONSE_HEADERS_TO_SKIP.has(name.toLowerCase())) responseHeaders.set(name, value);
  });
  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

export const GET = forward;
export const POST = forward;
export const PATCH = forward;
export const PUT = forward;
export const DELETE = forward;
