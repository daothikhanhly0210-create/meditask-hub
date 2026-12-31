import { NextResponse } from "next/server";
import { getCurrentUser } from "@/lib/session";
import { can } from "@/lib/rbac";
import {
  buildRuleBasedDraft,
  formatMs,
  speakerDisplayName,
  type SpeakerMapping,
  type TranscriptSegment,
} from "@/lib/minutes-draft";

/**
 * Draft minutes from transcript segments.
 * Default: rule-based extraction with verbatim quotes + timestamps (local,
 * no external calls). If GROQ_API_KEY is configured, an LLM writes a
 * structured draft instead — still required to cite timestamps — and any
 * LLM failure falls back to the rule-based template.
 */
export async function POST(request: Request) {
  const user = await getCurrentUser();
  if (!user) {
    return NextResponse.json({ error: "unauthorized" }, { status: 401 });
  }
  if (!can(user.role, "meeting:record")) {
    return NextResponse.json({ error: "forbidden" }, { status: 403 });
  }

  let segments: TranscriptSegment[] = [];
  let speakers: SpeakerMapping = {};
  try {
    const body = (await request.json()) as {
      segments?: unknown;
      speakers?: unknown;
    };
    if (body.speakers && typeof body.speakers === "object") {
      speakers = body.speakers as SpeakerMapping;
    }
    if (Array.isArray(body.segments)) {
      segments = body.segments
        .filter(
          (item): item is TranscriptSegment =>
            typeof item === "object" &&
            item !== null &&
            typeof (item as TranscriptSegment).text === "string" &&
            typeof (item as TranscriptSegment).startMs === "number" &&
            typeof (item as TranscriptSegment).endMs === "number",
        )
        .slice(0, 2000);
    }
  } catch {
    return NextResponse.json({ error: "invalid_json" }, { status: 400 });
  }
  if (segments.length === 0) {
    return NextResponse.json({ error: "no_segments" }, { status: 400 });
  }

  const ruleBased = buildRuleBasedDraft(segments, speakers);
  const groqKey = process.env.GROQ_API_KEY;
  if (!groqKey) {
    return NextResponse.json({ draft: ruleBased, source: "rule-based" });
  }

  try {
    const transcript = segments
      .map((segment) => {
        const who = speakerDisplayName(segment.speakerId, speakers);
        return `[${formatMs(segment.startMs)}]${who ? ` ${who}:` : ""} ${segment.text.trim()}`;
      })
      .join("\n");
    const response = await fetch("https://api.groq.com/openai/v1/chat/completions", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${groqKey}`,
      },
      body: JSON.stringify({
        model: process.env.MINUTES_MODEL ?? "openai/gpt-oss-120b",
        temperature: 0.2,
        messages: [
          {
            role: "system",
            content:
              "Bạn soạn biên bản nháp cuộc họp giao ban bệnh viện từ bản gỡ băng. " +
              "Cấu trúc: Tóm tắt; Chỉ đạo/yêu cầu; Quyết định/kết luận; Việc cần làm (kèm người phụ trách và thời hạn nếu có nhắc). " +
              "Mỗi ý phải kèm trích dẫn câu gốc và mốc thời gian dạng [mm:ss]. Không bịa thông tin ngoài bản gỡ băng.",
          },
          { role: "user", content: transcript },
        ],
      }),
      signal: AbortSignal.timeout(60_000),
    });
    if (!response.ok) {
      throw new Error(`Groq HTTP ${response.status}`);
    }
    const data = (await response.json()) as {
      choices?: { message?: { content?: string } }[];
    };
    const draft = data.choices?.[0]?.message?.content?.trim();
    if (!draft) {
      throw new Error("Groq returned empty draft");
    }
    return NextResponse.json({ draft, source: "groq" });
  } catch {
    return NextResponse.json({ draft: ruleBased, source: "rule-based-fallback" });
  }
}
