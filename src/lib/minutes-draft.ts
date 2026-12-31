/**
 * Rule-based draft minutes from a transcript. No external calls: sentences
 * containing directive/decision/task keywords are extracted verbatim with
 * their timestamps so the secretary can verify every line against the
 * recording. The Groq LLM path in /api/minutes/draft is optional sugar on
 * top of this; this template is the always-available fallback.
 */

export type TranscriptSegment = {
  text: string;
  startMs: number;
  endMs: number;
  speakerId?: string | null;
};

export type SpeakerMapping = Record<string, { name?: string; role?: string }>;

export function speakerDisplayName(
  speakerId: string | null | undefined,
  speakers?: SpeakerMapping,
): string {
  if (!speakerId) return "";
  const info = speakers?.[speakerId];
  if (info?.name) return info.role ? `${info.name} (${info.role})` : info.name;
  return `Người nói ${speakerId.replace("spk_", "")}`;
}

const KEYWORD_GROUPS: { heading: string; keywords: string[] }[] = [
  {
    heading: "Chỉ đạo / yêu cầu",
    keywords: [
      "chỉ đạo",
      "yêu cầu",
      "đề nghị",
      "giao cho",
      "giao việc",
      "giao nhiệm vụ",
      "phân công",
      "phụ trách",
      "bổ sung",
      "ưu tiên",
      "kiểm tra",
      "báo cáo lại",
    ],
  },
  {
    heading: "Quyết định / kết luận",
    keywords: ["quyết định", "kết luận", "thống nhất", "đồng ý", "phê duyệt", "chốt"],
  },
  {
    heading: "Việc cần làm / thời hạn",
    keywords: [
      "cần",
      "phải",
      "trước",
      "hạn",
      "hoàn thành",
      "cập nhật",
      "chuẩn bị",
      "theo dõi",
    ],
  },
];

export function formatMs(ms: number): string {
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function splitSentences(segment: TranscriptSegment): string[] {
  return segment.text
    .split(/(?<=[.!?…])\s+/)
    .map((sentence) => sentence.trim())
    .filter(Boolean);
}

export function buildRuleBasedDraft(
  segments: TranscriptSegment[],
  speakers?: SpeakerMapping,
): string {
  const lines: string[] = ["BIÊN BẢN NHÁP (tự động trích xuất, thư ký kiểm tra lại)", ""];

  const fullText = segments.map((segment) => segment.text.trim()).filter(Boolean);
  lines.push("Tóm tắt nội dung:");
  lines.push(fullText.length ? fullText.join(" ") : "(chưa có nội dung)");
  lines.push("");

  const used = new Set<string>();
  for (const group of KEYWORD_GROUPS) {
    const hits: string[] = [];
    for (const segment of segments) {
      for (const sentence of splitSentences(segment)) {
        const lower = sentence.toLowerCase();
        if (used.has(lower)) continue;
        if (group.keywords.some((keyword) => lower.includes(keyword))) {
          used.add(lower);
          const who = speakerDisplayName(segment.speakerId, speakers);
          hits.push(
            `- [${formatMs(segment.startMs)}]${who ? ` ${who}:` : ""} "${sentence}"`,
          );
        }
      }
    }
    lines.push(`${group.heading}:`);
    lines.push(...(hits.length ? hits : ["- (không trích được câu nào)"]));
    lines.push("");
  }

  lines.push("Toàn văn gỡ băng (kèm mốc thời gian):");
  for (const segment of segments) {
    if (segment.text.trim()) {
      const who = speakerDisplayName(segment.speakerId, speakers);
      lines.push(
        `[${formatMs(segment.startMs)}–${formatMs(segment.endMs)}]${who ? ` ${who}:` : ""} ${segment.text.trim()}`,
      );
    }
  }
  return lines.join("\n");
}
