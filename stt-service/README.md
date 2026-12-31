# STT Service

Dịch vụ chuyển giọng nói tiếng Việt thành văn bản cho MediTask Hub, chạy
PhoWhisper-small bằng faster-whisper trên CPU. Audio không rời khỏi máy chủ
của bệnh viện.

## Chạy local

```bash
cd stt-service
python -m venv .venv && .venv/Scripts/activate   # Windows; Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_model.py
cp .env.example .env   # điền STT_SHARED_SECRET
uvicorn app.main:app --host 0.0.0.0 --port 8001
```

Model được ghim cứng trong `scripts/download_model.py` (repo, revision và
SHA-256 của `model.bin`); script không tự thay model khác khi tải lỗi mà
báo lỗi và dừng. `python scripts/download_model.py --check` kiểm tra model
đã cài có đúng bản đã ghim (kèm `tokenizer.json` trong thư mục model, để
lúc khởi động không cần gọi Hugging Face) hay không.

Kiểm tra nhanh: `GET http://localhost:8001/health` trả về trạng thái model
và số phiên đang gỡ băng.

Test đầu-cuối bằng giọng tổng hợp (cần `pip install -r requirements-dev.txt`):

```bash
python scripts/mint_token.py --meeting-id BB-2026-001   # in ra token
python scripts/test_ws.py --token <token>
python scripts/test_ws.py --token <token> --silence-seconds 8
```

Chỉ để dev local, có thể đặt `STT_ALLOW_ANONYMOUS=1` và bỏ qua token.
**Không bao giờ bật chế độ này trên máy chủ người khác truy cập được.**

## Xác thực

WebSocket không nhận audio từ client lạ. Luồng đúng:

1. Thư ký bấm ghi âm trong MediTask Hub → Next.js kiểm tra quyền
   `meeting:record` → cấp token sống 5 phút, ký bằng `STT_SHARED_SECRET`
   (cùng giá trị cấu hình ở cả hai phía).
2. Trình duyệt kết nối `wss://<máy chủ STT>/ws/transcribe` và gửi ngay
   `{"type":"auth","token":"..."}`.
3. Dịch vụ xác minh chữ ký + hạn dùng, trả `{"type":"ready",...}`.

Định dạng token: `base64url(JSON{sub, meetingId, iat, exp}) + "." +
base64url(HMAC-SHA256(secret, phần đầu))`. Token sống quá 1 giờ bị từ chối
dù chữ ký đúng. Xem `app/auth.py` và `scripts/mint_token.py` để đối chiếu
khi viết phía cấp token trong Next.js.

## Giao thức WebSocket (v2)

| Hướng | Nội dung |
|---|---|
| Client → Server | `{"type":"auth","token":"..."}` (tin nhắn đầu tiên) |
| Server → Client | `{"type":"ready","protocol":2,"sampleRate":16000,"chunkMs":4000,"meetingId":"..."}` |
| Client → Server | Frame nhị phân PCM16/mono/16kHz, mỗi frame tối đa 256 KB |
| Server → Client | `{"type":"segment","seq":1,"startMs":0,"endMs":4000,"text":"...","confidence":0.93,"isFinal":true}` |
| Client → Server | `{"type":"stop"}` khi dừng ghi âm |
| Server → Client | Segment cuối (nếu còn audio lẻ), rồi `{"type":"done","segments":N,"durationMs":...}` và đóng kết nối |
| Server → Client | `{"type":"warning","code":"lagging","lagMs":...}` khi gỡ băng chậm hơn thời gian thực |
| Server → Client | `{"type":"error","code":"unauthorized|busy|frame_too_large|session_too_long|idle_timeout|internal","message":"..."}` |

`seq` tăng dần trong một phiên để frontend chống trùng khi nối lại;
`startMs`/`endMs` là mốc trong bản ghi; `confidence` là `null` khi đoạn đó
im lặng. Client cũng có thể gửi `{"type":"ping"}` và nhận `{"type":"pong"}`
để giữ kết nối khi tạm dừng.

Giới hạn mặc định (đổi bằng biến môi trường, xem `.env.example`): 1 phiên
gỡ băng cùng lúc (phiên thứ hai nhận lỗi `busy` thay vì xếp hàng âm thầm),
tối đa 4 giờ audio/phiên, đóng kết nối sau 180 giây không có audio.

## Triển khai

- Đặt dịch vụ sau reverse proxy có TLS để trình duyệt kết nối `wss://`
  (trang web HTTPS không mở được `ws://`).
- Chỉ mở cổng 8001 cho reverse proxy/mạng nội bộ, không phơi trực tiếp ra
  Internet; xác thực token là lớp bảo vệ thứ hai, không phải duy nhất.
- `STT_SHARED_SECRET` chỉ nằm trong biến môi trường hai phía, không commit.

## Demo local: streaming sherpa (VietNote) + trang /demo-recorder

Engine mặc định vẫn là PhoWhisper (`STT_ENGINE=phowhisper`). Để thử
streaming thật với VietNote Zipformer-78M int8 qua sherpa-onnx:

```bash
cd stt-service
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_vietnote.py     # tải model ~83MB, một lần
# trong stt-service/.env: STT_ENGINE=sherpa và STT_SHARED_SECRET=<secret>
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Phía Next.js (`.env` ở thư mục gốc): đặt cùng `STT_SHARED_SECRET` và
`STT_WS_URL=ws://127.0.0.1:8001/ws/transcribe`, chạy `npm run dev`, đăng
nhập bằng tài khoản có quyền `meeting:record`, mở `/demo-recorder`.
Trang ghi mic trực tiếp, hiển thị partial (xám) và final (đen), nút
"Tạo biên bản nháp" gọi `/api/minutes/draft` (mặc định trích xuất
rule-based kèm trích dẫn + timestamp; có `GROQ_API_KEY` thì dùng LLM,
lỗi thì tự quay về rule-based).

Khác biệt protocol khi `STT_ENGINE=sherpa`: server gửi thêm
`{"type":"partial","seq","startMs","endMs","text","confidence":null,"isFinal":false}`
trong lúc đang nói; `segment` final gửi khi có khoảng lặng ~0,8 giây
hoặc khi client gửi `stop` (server tự đệm 0,8 giây im lặng để xả nốt
chữ cuối). Auth HMAC và các message khác giữ nguyên protocol v2.

**Giấy phép:** trọng số VietNote là CC BY-NC-SA 4.0 (phi thương mại) —
chỉ dùng đánh giá nội bộ, chưa dùng chính thức cho bệnh viện cho đến
khi được tác giả cho phép. Audio demo chỉ đi tới dịch vụ local, không
upload ra ngoài, không mở port public.

Final segment của engine sherpa được hậu xử lý: ITN đổi số đọc thành chữ
số ("bốn mươi bảy" → "47", tắt bằng `STT_SHERPA_ITN=0`) và viết hoa đầu
câu + dấu chấm cuối. Bật thêm model dấu câu/viết hoa của VietNote:

```bash
pip install -r requirements-punct.txt
python scripts/download_vietnote.py --punct   # thêm ~612MB vào models/vietnote-punct
# stt-service/.env: STT_SHERPA_PUNCT_DIR=./models/vietnote-punct
```

Khi đó final có dấu phẩy/chấm và viết hoa theo model. Partial giữ nguyên
văn bản thô để chữ trực tiếp không nhảy. Lưu ý: model dấu câu cũng thuộc
bộ trọng số VietNote (CC BY-NC-SA 4.0, chỉ đánh giá nội bộ); không bật
thì vẫn có ITN + viết hoa cơ bản, chỉ thiếu dấu phẩy giữa câu.

## Speaker labeling (Phase 2, engine sherpa)

Mỗi final segment được gắn `speakerId` (`spk_1`, `spk_2`, ...) và
`speakerSimilarity` bằng embedding giọng nói + clustering centroid trực
tuyến trong phiên; partial không gắn speaker, các message khác giữ
nguyên. Segment dưới 0,6 giây hoặc gần như im lặng có `speakerId: null`.
Segment dài được chia cửa sổ 2,5 giây, lấy nhãn theo đa số cửa sổ để
giảm trộn giọng; tuy vậy **một segment vẫn có thể gồm nhiều người nói**
nếu họ nói chồng/không có khoảng lặng tách đoạn. Embedding chạy sau
khi có final, trong thread riêng, không chặn nhận audio/ASR. Audio được
giữ trong rolling buffer 120 giây theo mốc thời gian tuyệt đối của
phiên (đệm im lặng 0,8 giây khi stop không làm lệch lát cắt).

Model: 3D-Speaker CAM++ speaker verification (zh-en, 16 kHz), bản ONNX
trong sherpa-onnx model zoo, khoảng 28 MB, giấy phép Apache-2.0 của dự
án 3D-Speaker. Tải thủ công một lần (service không tự tải lúc chạy;
thiếu model thì tắt labeling, `speakerId` luôn null):

```bash
python scripts/download_speaker.py
# tùy chọn trong .env: SPEAKER_SIM_THRESHOLD=0.70, SPEAKER_MAX=12
```

Hạn chế: mic xa, phòng vang, nói chồng tiếng, giọng quá ngắn hoặc một
người đổi tông giọng đều dễ nhầm nhãn; nhãn chỉ là gợi ý để thư ký đặt
tên thật trên trang demo, không phải định danh pháp lý.
