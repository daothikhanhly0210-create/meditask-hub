"use client";

import { useCallback, useEffect, useRef, useState } from "react";

type Segment = {
  seq: number;
  startMs: number;
  endMs: number;
  text: string;
  speakerId?: string | null;
};
type SpeakerInfo = { name: string; role: string };
type ServerMessage = {
  type: string;
  seq?: number;
  startMs?: number;
  endMs?: number;
  text?: string;
  code?: string;
  message?: string;
  engine?: string;
  speakerId?: string | null;
};

function formatMs(ms: number): string {
  const totalSeconds = Math.floor(ms / 1000);
  return `${String(Math.floor(totalSeconds / 60)).padStart(2, "0")}:${String(
    totalSeconds % 60,
  ).padStart(2, "0")}`;
}

/** Linear-interpolation resample to 16 kHz mono Float32. */
function resampleTo16k(input: Float32Array, inputRate: number): Float32Array {
  if (inputRate === 16000) return input;
  const ratio = inputRate / 16000;
  const output = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < output.length; i++) {
    const pos = i * ratio;
    const base = Math.floor(pos);
    const frac = pos - base;
    const a = input[base] ?? 0;
    const b = input[base + 1] ?? a;
    output[i] = a + (b - a) * frac;
  }
  return output;
}

function floatToPcm16(input: Float32Array): ArrayBuffer {
  const buffer = new ArrayBuffer(input.length * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < input.length; i++) {
    const clamped = Math.max(-1, Math.min(1, input[i]));
    view.setInt16(i * 2, clamped * 32767, true);
  }
  return buffer;
}

export default function DemoRecorderPage() {
  const [status, setStatus] = useState("Chưa ghi");
  const [recording, setRecording] = useState(false);
  const [segments, setSegments] = useState<Segment[]>([]);
  const [partial, setPartial] = useState("");
  const [draft, setDraft] = useState("");
  const [draftSource, setDraftSource] = useState("");
  const [error, setError] = useState("");
  const [speakers, setSpeakers] = useState<Record<string, SpeakerInfo>>({});

  useEffect(() => {
    try {
      const saved = localStorage.getItem("demo-speakers");
      if (saved) setSpeakers(JSON.parse(saved) as Record<string, SpeakerInfo>);
    } catch {
      // Ignore malformed local storage.
    }
  }, []);

  const speakerLabel = useCallback(
    (speakerId: string) => {
      const info = speakers[speakerId];
      if (info?.name) return info.role ? `${info.name} (${info.role})` : info.name;
      return `Người nói ${speakerId.replace("spk_", "")}`;
    },
    [speakers],
  );

  const updateSpeaker = useCallback((speakerId: string, patch: Partial<SpeakerInfo>) => {
    setSpeakers((prev) => {
      const next = {
        ...prev,
        [speakerId]: {
          ...(prev[speakerId] ?? { name: "", role: "" }),
          ...patch,
        },
      };
      try {
        localStorage.setItem("demo-speakers", JSON.stringify(next));
      } catch {
        // Storage may be unavailable; state still works for the session.
      }
      return next;
    });
  }, []);

  const wsRef = useRef<WebSocket | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const pendingRef = useRef<Float32Array[]>([]);
  const pendingSamplesRef = useRef(0);

  const cleanupAudio = useCallback(() => {
    processorRef.current?.disconnect();
    processorRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    void audioCtxRef.current?.close();
    audioCtxRef.current = null;
    pendingRef.current = [];
    pendingSamplesRef.current = 0;
  }, []);

  const start = useCallback(async () => {
    setError("");
    setSegments([]);
    setPartial("");
    setDraft("");
    setDraftSource("");
    try {
      const tokenResponse = await fetch("/api/stt/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ meetingId: "demo-recorder" }),
      });
      if (!tokenResponse.ok) {
        throw new Error(`Không lấy được token STT (HTTP ${tokenResponse.status})`);
      }
      const { token, wsUrl } = (await tokenResponse.json()) as {
        token: string;
        wsUrl: string;
      };

      const mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      });
      streamRef.current = mediaStream;

      const ws = new WebSocket(wsUrl);
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;

      ws.onmessage = (event) => {
        const message = JSON.parse(event.data as string) as ServerMessage;
        if (message.type === "ready") {
          setStatus(`Đang ghi (engine: ${message.engine ?? "phowhisper"})`);
        } else if (message.type === "partial") {
          setPartial(message.text ?? "");
        } else if (message.type === "segment") {
          setPartial("");
          if (message.text?.trim()) {
            setSegments((prev) => [
              ...prev,
              {
                seq: message.seq ?? prev.length + 1,
                startMs: message.startMs ?? 0,
                endMs: message.endMs ?? 0,
                text: message.text ?? "",
                speakerId: message.speakerId ?? null,
              },
            ]);
          }
        } else if (message.type === "done") {
          setStatus("Đã dừng");
          setRecording(false);
          cleanupAudio();
          ws.close();
        } else if (message.type === "error") {
          setError(message.message ?? message.code ?? "Lỗi STT");
        } else if (message.type === "warning") {
          setStatus("Đang ghi (máy chủ gỡ băng đang chậm hơn thời gian thực)");
        }
      };
      ws.onerror = () => setError("Không kết nối được tới dịch vụ STT local");
      ws.onclose = () => {
        setRecording(false);
        cleanupAudio();
      };

      await new Promise<void>((resolve, reject) => {
        ws.onopen = () => resolve();
        ws.addEventListener("error", () => reject(new Error("WebSocket lỗi")), {
          once: true,
        });
      });
      ws.send(JSON.stringify({ type: "auth", token }));

      const audioCtx = new AudioContext();
      audioCtxRef.current = audioCtx;
      const source = audioCtx.createMediaStreamSource(mediaStream);
      // ScriptProcessor is deprecated but universally available; fine for a
      // local demo. A production recorder should use an AudioWorklet.
      const processor = audioCtx.createScriptProcessor(4096, 1, 1);
      processorRef.current = processor;
      processor.onaudioprocess = (event) => {
        if (ws.readyState !== WebSocket.OPEN) return;
        const input = event.inputBuffer.getChannelData(0);
        const resampled = resampleTo16k(input, audioCtx.sampleRate);
        pendingRef.current.push(resampled);
        pendingSamplesRef.current += resampled.length;
        // Send ~100 ms frames (1600 samples at 16 kHz).
        while (pendingSamplesRef.current >= 1600) {
          const frame = new Float32Array(1600);
          let filled = 0;
          while (filled < 1600) {
            const head = pendingRef.current[0];
            const take = Math.min(head.length, 1600 - filled);
            frame.set(head.subarray(0, take), filled);
            filled += take;
            if (take === head.length) {
              pendingRef.current.shift();
            } else {
              pendingRef.current[0] = head.subarray(take);
            }
          }
          pendingSamplesRef.current -= 1600;
          ws.send(floatToPcm16(frame));
        }
      };
      source.connect(processor);
      processor.connect(audioCtx.destination);
      setRecording(true);
      setStatus("Đang kết nối…");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không bắt đầu được ghi âm");
      cleanupAudio();
      wsRef.current?.close();
    }
  }, [cleanupAudio]);

  const stop = useCallback(() => {
    setStatus("Đang chốt đoạn cuối…");
    cleanupAudio();
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "stop" }));
    } else {
      setRecording(false);
      setStatus("Đã dừng");
    }
  }, [cleanupAudio]);

  const createDraft = useCallback(async () => {
    setError("");
    try {
      const response = await fetch("/api/minutes/draft", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ segments, speakers }),
      });
      if (!response.ok) {
        throw new Error(`Không tạo được biên bản nháp (HTTP ${response.status})`);
      }
      const data = (await response.json()) as { draft: string; source: string };
      setDraft(data.draft);
      setDraftSource(data.source);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi tạo biên bản nháp");
    }
  }, [segments, speakers]);

  const speakerIds = Array.from(
    new Set(segments.map((segment) => segment.speakerId).filter(Boolean)),
  ) as string[];

  return (
    <main className="mx-auto max-w-3xl p-6">
      <h1 className="text-2xl font-semibold">Demo ghi âm giao ban (local)</h1>
      <p className="mt-1 text-sm text-gray-500">
        Audio chỉ gửi tới dịch vụ STT chạy local. Model VietNote dùng cho đánh
        giá nội bộ (giấy phép CC BY-NC-SA 4.0).
      </p>

      <div className="mt-4 flex items-center gap-3">
        {!recording ? (
          <button
            onClick={start}
            className="rounded bg-emerald-600 px-4 py-2 text-white"
          >
            Bắt đầu
          </button>
        ) : (
          <button onClick={stop} className="rounded bg-red-600 px-4 py-2 text-white">
            Dừng
          </button>
        )}
        <span className="text-sm text-gray-600">{status}</span>
      </div>
      {error && <p className="mt-2 text-sm text-red-600">{error}</p>}

      <section className="mt-6 rounded border p-4">
        <h2 className="font-medium">Bản gỡ băng trực tiếp</h2>
        <div className="mt-2 space-y-1 leading-relaxed">
          {segments.map((segment) => (
            <p key={segment.seq}>
              <span className="mr-2 text-xs text-gray-400">
                [{formatMs(segment.startMs)}]
              </span>
              {segment.speakerId && (
                <span className="mr-2 rounded-full bg-indigo-100 px-2 py-0.5 text-xs font-medium text-indigo-800">
                  {speakerLabel(segment.speakerId)}
                </span>
              )}
              {segment.text}
            </p>
          ))}
          {partial && <p className="text-gray-400">{partial}</p>}
          {segments.length === 0 && !partial && (
            <p className="text-gray-400">Chưa có nội dung. Bấm Bắt đầu và nói thử.</p>
          )}
        </div>
      </section>

      {speakerIds.length > 0 && (
        <section className="mt-6 rounded border p-4">
          <h2 className="font-medium">Người nói</h2>
          <p className="mt-1 text-sm text-gray-500">
            Đặt tên thật và vai trò/khoa; mọi đoạn của người đó sẽ cập nhật theo.
          </p>
          <div className="mt-3 space-y-2">
            {speakerIds.map((speakerId) => (
              <div key={speakerId} className="flex items-center gap-2">
                <span className="w-28 shrink-0 rounded-full bg-indigo-100 px-2 py-0.5 text-center text-xs font-medium text-indigo-800">
                  {speakerLabel(speakerId)}
                </span>
                <input
                  value={speakers[speakerId]?.name ?? ""}
                  onChange={(event) =>
                    updateSpeaker(speakerId, { name: event.target.value })
                  }
                  placeholder="Tên thật"
                  className="w-44 rounded border px-2 py-1 text-sm"
                />
                <input
                  value={speakers[speakerId]?.role ?? ""}
                  onChange={(event) =>
                    updateSpeaker(speakerId, { role: event.target.value })
                  }
                  placeholder="Vai trò / khoa"
                  className="w-52 rounded border px-2 py-1 text-sm"
                />
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="mt-6">
        <button
          onClick={createDraft}
          disabled={segments.length === 0}
          className="rounded bg-blue-600 px-4 py-2 text-white disabled:opacity-40"
        >
          Tạo biên bản nháp
        </button>
        {draftSource && (
          <span className="ml-3 text-sm text-gray-500">Nguồn: {draftSource}</span>
        )}
      </div>
      {draft && (
        <textarea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          rows={24}
          className="mt-3 w-full rounded border p-3 font-mono text-sm"
        />
      )}
    </main>
  );
}
