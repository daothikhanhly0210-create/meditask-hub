import { createHmac } from "node:crypto";
import { NextResponse } from "next/server";
import { getCurrentUser } from "@/lib/session";
import { can } from "@/lib/rbac";

/**
 * Mint a short-lived HMAC token for the STT WebSocket (protocol v2).
 * The shared secret stays server-side; the browser only receives the token
 * and the WebSocket URL. Token format matches stt-service/app/auth.py:
 * base64url(JSON claims) "." base64url(HMAC-SHA256(secret, claims_b64)).
 */
export async function POST(request: Request) {
  const user = await getCurrentUser();
  if (!user) {
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  }
  if (!can(user.role, "meeting:record")) {
    return NextResponse.json({ error: "forbidden" }, { status: 403 });
  }

  const secret = process.env.STT_SHARED_SECRET;
  if (!secret) {
    return NextResponse.json(
      { error: "STT_SHARED_SECRET is not configured on the server" },
      { status: 503 },
    );
  }

  let meetingId = "demo";
  try {
    const body = (await request.json()) as { meetingId?: unknown };
    if (typeof body.meetingId === "string" && body.meetingId.trim()) {
      meetingId = body.meetingId.trim().slice(0, 128);
    }
  } catch {
    // Empty body is fine: demo meeting id.
  }

  const now = Math.floor(Date.now() / 1000);
  const claims = { sub: user.id, meetingId, iat: now, exp: now + 300 };
  const payload = Buffer.from(JSON.stringify(claims), "utf8").toString("base64url");
  const signature = createHmac("sha256", secret)
    .update(payload, "ascii")
    .digest("base64url");

  return NextResponse.json({
    token: `${payload}.${signature}`,
    wsUrl: process.env.STT_WS_URL ?? "ws://127.0.0.1:8001/ws/transcribe",
    meetingId,
    expiresInSeconds: 300,
  });
}
