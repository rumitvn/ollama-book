# Chapter 1 — Mental Model & Repo Map

> **Goal:** Dựng cho được cái mental model mà cả cuốn sách này treo lên — **Ollama là một binary duy nhất
> đội hai mũ (client và daemon), và cái daemon là một scheduler đứng trước một model runtime** — rồi trace
> một lệnh `ollama run llama3 "hi"` thật, đi hết một vòng end-to-end, gọi tên từng chặng bằng `file:line`,
> từ lúc bạn gõ phím đến khi token hiện trên màn hình. Grounded trong `ollama/ollama` tại **`v0.30.8`** (`12e0437`).

---

## 1.1 Vì sao quan trọng

Phần lớn sự bối rối với Ollama đến từ việc không biết *process nào* đang làm chuyện gì. "Sao model của tôi
lại reload?" "Sao nó xài system RAM mà không phải GPU?" "Sao lần `ollama run` thứ hai lại chạy tức thì?" Mỗi
câu hỏi đó đều trả lời được ngay khi bạn cầm đúng tấm bản đồ: chỗ CLI kết thúc và daemon bắt đầu, chỗ daemon
kết thúc và runner bắt đầu, và layer nào sở hữu quyết định nào. Chương này vẽ ra tấm bản đồ đó rồi lái một
request băng qua nó, để các ranh giới trở nên cụ thể chứ không còn trừu tượng.

---

## 1.2 The layer model

Nhìn từ trên xuống, Ollama là sáu layer. Một request rơi xuống qua chúng và một stream leo ngược lên:

```text
┌─────────────────────────────────────────────────────────────────────┐
│ 1. CLI            cmd/    `ollama run` — a cobra command              │
│                   (also an API client; auto-starts the daemon)       │
├─────────────────────────────────────────────────────────────────────┤
│ 2. API client     api/    HTTP + NDJSON streaming over :11434        │
│  · · · · · · · · · · · · · · · · process boundary · · · · · · · · · · │
├─────────────────────────────────────────────────────────────────────┤
│ 3. HTTP daemon    server/routes.go   gin handlers (Generate/Chat/…)  │
├─────────────────────────────────────────────────────────────────────┤
│ 4. Scheduler      server/sched.go    ★ fit · place · evict · keepalive│
│  · · · · · · · · · · · · · · · · process boundary · · · · · · · · · · │
├─────────────────────────────────────────────────────────────────────┤
│ 5. Runner         llm/llama_server.go  spawns + drives llama-server  │
├─────────────────────────────────────────────────────────────────────┤
│ 6. Model runtime  llama-server (C/C++)  GGML tensors on CPU/GPU      │
└─────────────────────────────────────────────────────────────────────┘
```

Hai trong số các dòng đó là **process boundary**, và chúng chính là mấu chốt của cả hệ thống:

- Giữa **layer 2 và 3**: CLI và daemon thường là *hai process khác nhau* — thường là cùng một binary,
  chạy hai lần. `ollama run` là một HTTP client nói chuyện với `ollama serve` qua `localhost:11434`.
- Giữa **layer 5 và 6**: daemon và model runtime *luôn luôn* là hai process khác nhau. Cái Go daemon
  **spawn** ra `llama-server` và nói chuyện với nó qua HTTP/SSE trên một port riêng.

> 🧠 **Mental model:** **client → daemon → scheduler → runner → runtime.** Layer 1–2 cùng binary với
> 3–5 nhưng khác process; layer 6 vừa khác binary *vừa* khác process. Khi có gì đó làm bạn bất ngờ, câu
> hỏi đầu tiên là "chuyện này đang xảy ra ở process nào trong ba cái này?" — và câu trả lời thường *chính là*
> lời giải thích.

---

## 1.3 The repo map

Những directory bạn sẽ thực sự mở ra, nhóm theo layer:

| Layer | Directory | What lives here |
|---|---|---|
| CLI | `cmd/` | `cmd.go` (mọi subcommand), `interactive.go` (cái REPL) |
| API | `api/` | `client.go` (HTTP client + `stream`), `types.go` (mọi request/response) |
| Daemon | `server/` | `routes.go` (handlers + route table), `create.go`, `download.go`, `images.go`, `prompt.go` |
| Scheduler | `server/sched.go` | ★ the flagship — fit/place/evict/keepalive |
| Runner | `llm/` | `server.go` (interface `LlamaServer`), `llama_server.go` (spawn + lái cái subprocess) |
| Model artifact | `parser/`, `manifest/`, `fs/ggml/`, `fs/gguf/` | parse Modelfile, manifests, đọc GGUF |
| Native engine | `ml/`, `model/`, `kvcache/` | cái Go inference engine đang *nằm im* (Ch 5–6) |
| Hardware | `discover/` | discover thiết bị CUDA/ROCm/Metal/Vulkan (Ch 7) |

> 📌 File được trích dẫn nhiều nhất trong cuốn sách này là `server/sched.go` (1739 dòng). File thứ hai là
> `llm/llama_server.go`. Nếu bạn chỉ đọc kỹ được hai file, hãy đọc hai file đó.

---

## 1.4 The end-to-end trace: `ollama run llama3 "hi"`

Đây là một request, đi hết đường xuống rồi ngược trở lên. Mở `../ollama` ra và dò theo — mọi bước đều resolve được.

**Down (bạn gõ phím → the runtime):**

1. **Process start.** `main()` dựng cây cobra và execute nó (`main.go:11`); cobra dispatch sang subcommand
   `run`.
2. **Heartbeat / auto-start.** `PreRunE` của lệnh `run` là `checkServerHeartbeat` (`cmd/cmd.go:2060`):
   nó ping daemon và, nếu không có ai trả lời, khởi động daemon lên. Nên `ollama run` *đảm bảo* có một daemon
   tồn tại trước khi làm bất cứ việc gì khác.
3. **Build run options.** `RunHandler` (`cmd/cmd.go:712`) parse các flag, đọc stdin nếu có, và set
   `opts.Prompt`. Khi đã có prompt sẵn thì nó bỏ qua cái interactive REPL.
4. **One-shot generate.** `RunHandler` gọi `generate(cmd, opts)` (`cmd/cmd.go:1865`), hàm này lắp ráp một
   `api.GenerateRequest` và gọi `client.Generate(ctx, &request, fn)` — trong đó `fn` in ra từng chunk.
5. **POST + stream.** `Client.Generate` (`api/client.go:277`) uỷ thác cho `Client.stream`
   (`api/client.go:170`), hàm này bắn `POST /api/generate` và đọc response **từng dòng một** bằng một
   `bufio.Scanner`, gọi callback cho mỗi dòng NDJSON.
6. **The daemon receives it.** Route `POST /api/generate` được bind vào `GenerateHandler`
   (`server/routes.go:256`), nó bind cái JSON vào một `api.GenerateRequest`.
7. **Schedule a runner.** Handler gọi `scheduleRunner` (`server/routes.go:205`), hàm này load model
   definition và hỏi scheduler: `s.sched.getRunner(...)`. Rồi nó **block trên một `select`** chờ hoặc là
   một runner đã sẵn sàng, hoặc là một error.
8. **The scheduler hands one back.** `getRunner` (`server/sched.go:165`) dựng một `LlmRequest` với hai
   channel `successCh`/`errCh`; nếu đã có sẵn một runner phù hợp được load thì nó được tái sử dụng ngay,
   ngược lại request được đẩy vào `pendingReqCh` và cái background loop của scheduler sẽ load nó (Chương 3
   chính là bước này, kể trọn vẹn). Khi sẵn sàng, runner đến qua `successCh`.
9. **Generate tokens.** Quay lại trong `GenerateHandler`, một goroutine gọi `r.Completion(ctx, …, func(cr){…})`
   (khoảng `server/routes.go:619`–`:624`). `Completion` là một method trên interface `LlamaServer`
   (`llm/server.go:59`); implementation cụ thể POST sang cái `llama-server` subprocess và đọc cái SSE token
   stream của nó (Chương 4).

**Up (the runtime → màn hình của bạn):**

10. **Map and enqueue.** Mỗi `CompletionResponse` trở thành một `api.GenerateResponse` và được đẩy vào
    channel `ch` của handler.
11. **Stream NDJSON back.** `streamResponse` (`server/routes.go` ~`:2070`) set
    `Content-Type: application/x-ndjson` và dùng `c.Stream` của gin để flush từng JSON object ra HTTP
    response ngay khi nó đến.
12. **Print.** Cái `bufio.Scanner` của client (bước 5) chuyển từng dòng cho `fn`, hàm này in token ra.
    Token hiện lên trong terminal của bạn, live.

```text
   you ──"hi"──► run cmd ──► checkServerHeartbeat ──(daemon up?)──► generate ──► client.Generate
                                                                                      │ POST /api/generate
   ════════════════════════════ HTTP :11434 ═══════════════════════════════════════ │ ═══════════
                                                                                      ▼
                       GenerateHandler ──► scheduleRunner ──► sched.getRunner ◄──pendingReqCh── [Ch 3]
                                                                  │ successCh
                                                                  ▼
                                       go r.Completion ──► LlamaServer ══HTTP/SSE══► llama-server (C/C++)
                                                                  │ tokens                      │ decode
                                       CompletionResponse ──► ch ──► streamResponse ◄───────────┘
   ◄══════════════════════════ NDJSON, one line per token ═══════════════════════════
   bufio.Scanner ──► fn ──► token printed
```

> 🧠 **Mental model:** request băng qua hai process boundary (CLI↔daemon, daemon↔runtime) và response
> stream ngược lại qua cả hai. Mỗi câu trả lời có cảm giác "tức thì" đều là cái round trip này — và lý do
> duy nhất khiến lần `ollama run` *thứ hai* có cảm giác tức thì là vì bước 8 tìm thấy runner đã load sẵn.
> Cái ngã rẽ reuse-hay-load đó chính là toàn bộ chủ đề của Chương 3.

---

## 1.5 Lab 1 — see all three processes at once

Biến cái layer model thành thứ sờ được: nhìn tận mắt daemon, runner subprocess, và client cùng tồn tại một
lúc.

```bash
# terminal A: the daemon (or use the installed `ollama serve`)
ollama serve

# terminal B: start a model, then in terminal C inspect the processes
ollama run llama3.2 "write a haiku about edge devices"

# terminal C: while it's loaded
ollama ps                       # the daemon's view of loaded runners
ps aux | grep -E "ollama|llama-server" | grep -v grep
```

> 🧪 **Record in `labs/lab1-trace.md`:** cái bảng `ollama ps` (model, size, processor, until), và mấy dòng
> `ps` cho thấy **hai** process — cái `ollama` daemon và một `llama-server` (hoặc `…runner`) con.
> **Expected:** `ollama ps` hiện đúng một model đã load với hạn `keep_alive` còn vài phút nữa, và `ps`
> cho thấy daemon *cộng thêm* một runner process riêng — cái ranh giới layer-5/6 ở §1.2, làm bằng PID thật.
> Chờ nhàn rỗi ~5 phút rồi chạy lại `ps`: runner biến mất. Bạn vừa tận mắt thấy keep-alive eviction (Chương 3)
> mà chưa đọc một dòng nào của `sched.go`.

---

## 1.6 Checkpoint

1. Kể tên sáu layer từ trên xuống dưới, và hai layer nào là process boundary.
2. `GenerateHandler` chạy trong process nào? Cái GGML matrix multiply chạy trong process nào?
3. Cái gì đảm bảo có một daemon tồn tại vào lúc `ollama run` gửi request đầu tiên?
4. Tại bước 8, hai kết cục của `getRunner` là gì, và cái nào khiến lần `run` thứ hai có cảm giác tức thì?
5. Daemon stream ngược lại content type gì, và cái gì phía client biến cái stream đó thành token được in ra?
6. Bạn thấy một model đang xài system RAM thay vì GPU. Layer nào sở hữu quyết định đó, và bạn sẽ mở file nào
   trước tiên?

> Nếu #1 hoặc #2 còn mờ, đọc lại §1.2 — mọi chương sau đều giả định bạn đặt được một hành vi vào đúng
> process. Nếu #4 còn mờ, đọc lại §1.4 bước 8; cái ngã rẽ đó là flagship.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Cái layer model này chính là cái block diagram bạn từng vẽ cho một edge-inference stack, chỉ là gắn lại nhãn.
Host app của bạn phát ra một request; một runtime layer quyết định model đã resident sẵn trên DSP hay còn
phải load; DSP làm phần compute; kết quả stream ngược lại. Layer 3–6 của Ollama chính là cái runtime đó, và
cái ngã rẽ "đã load chưa?" ở bước 8 chính là cùng một quyết định residency mà bạn từng tối ưu quanh nó — bởi
vì trên QCS605, một lần cold model load (DMA đống weight, dựng graph) chiếm phần lớn latency, y hệt như một
lần cold runner load chiếm phần lớn latency ở đây. Khác biệt nằm ở chỗ đặt cái ranh giới: bạn băng qua một
ranh giới ARM↔DSP on-chip với shared memory và mailbox; Ollama băng qua một OS process boundary bằng HTTP.
Cái *hình dạng* — control plane đứng trước một accelerator runtime, với một residency cache ở giữa — thì
giống hệt nhau, và nhận ra điều đó nghĩa là bạn đã hiểu vì sao Ollama được xây theo cách nó đang là. Chương
tiếp theo phóng to vào chuyện cái gì, chính xác thì, được "load": cái model artifact.

**Next:** [Chapter 2 — Models: Modelfiles, Manifests, Blobs & GGUF →](02-models-modelfiles-and-gguf.md)
