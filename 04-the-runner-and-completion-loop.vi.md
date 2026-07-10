# Chapter 4 — The Runner & the Streaming Completion Loop

> **Goal:** Băng qua đúng cái boundary mà scheduler vẫn launch xuyên qua từ đầu tới giờ. Hiểu một "runner" thực chất *là gì* ở
> `v0.30.8` — một **subprocess C/C++ `llama-server`** dựng sẵn mà Go daemon đi tìm, spawn, health-check
> và điều khiển qua HTTP/SSE — rồi trace trọn một completion, từ lời gọi `Completion` của daemon cho tới token stream
> mà nó tiêu thụ. Bám vào `ollama/ollama` tại **`v0.30.8`** (`12e0437`).

---

## 4.1 Vì sao quan trọng

Ở Chương 1 ta đã kẻ một process boundary giữa daemon (layer 5) và model runtime (layer 6) và
hứa sẽ giải thích. Đây chính là chương đó. Nó quan trọng vì cái boundary này *không* giống điều đa số mọi người
mặc định. Người ta tưởng Ollama link llama.cpp trực tiếp — gọi vào nó qua cgo, in-process. **Không phải vậy.**
Ở version này, Go daemon build ra một *executable riêng*, `llama-server`, ship kèm nó, tìm nó trên disk lúc
runtime, launch nó như một child process, đợi nó khởi động xong, rồi nói chuyện với nó qua một HTTP
port riêng bằng server-sent events. Phía Go không bao giờ nhìn thấy một tensor nào. Nó chỉ là một client.

Biết điều này gỡ được cả một mớ bối rối — vì sao lại có một process thứ hai trong `ps` (Lab 1), vì sao crash
lại hiện ra dưới dạng "the runner exited", vì sao các tham số sampling lại được *forward* đi chứ không áp dụng trong Go. Một khi bạn
thấy daemon là một HTTP client của một subprocess, thiết kế trở nên hiển nhiên.

> 🧠 **Mental model:** runner là một **sidecar**, không phải một library. `ollama serve` với `llama-server` cũng giống
> như host app QCS605 của bạn với cái DSP firmware image: một binary riêng, có lifecycle riêng, mà bạn
> load nó, giao việc cho nó, rồi stream kết quả về qua một boundary.

---

## 4.2 Interface và dispatch

Cái contract là interface `LlamaServer` (`llm/server.go:59`) từ Chương 0 — `Load`,
`WaitUntilRunning`, `Completion`, `Pid`, `Ping`, và bạn bè của chúng. Scheduler giữ một cái cho mỗi resident
model và không bao giờ biết đằng sau nó là gì.

Có một cái bẫy đặt tên cần làm rõ. *Có* một file `runner/runner.go` với một dispatcher `Execute`
(`runner/runner.go:10`), nhưng ở tag này nó chỉ route engine **image-generation** và **MLX** — không phải
đường llama. Cái thực sự phục vụ các GGUF text model của bạn là bản `LlamaServer` cụ thể
trong `llm/llama_server.go`: `llamaServerRunner` (`llm/llama_server.go:110`), mà comment
mô tả thẳng thừng:

```go
// llamaServerRunner wraps an upstream llama-server process and implements the LlamaServer interface.
```

Scheduler wire `llm.NewLlamaServer` (`llm/server.go:108`) làm `newServerFn` của nó — nên **mọi GGML model
đều được phục vụ bởi một subprocess `llama-server`.** Không hề có đường inference in-process nào cho chúng.

---

## 4.3 Spawn subprocess

`NewLlamaServer` (`llm/server.go:108`) clamp context về đúng max mà model được train, rồi build một
`llamaServerRunner` qua `NewLlamaServerRunner` (`llm/llama_server.go:709`). Bước dựng kết thúc bằng cách gọi
`startProcess()` (`llm/llama_server.go:805`), hàm này lại delegate sang `startLlamaServer`
(`llm/llama_server.go:315`). Hàm đó chính là trái tim của cái boundary:

1. **Tìm binary.** `FindLlamaServer()` (`llm/llama_server.go:306`) định vị đúng executable `llama-server-*`.
   Các ứng viên được glob từ `build/llama-server-*/bin` và match theo tên accelerator —
   `llama-server-cuda`, `llama-server-rocm`, `llama-server-darwin` (`llm/llama_binary.go:140`, `:167`). Nên
   daemon chọn đúng runner đã build cho *phần cứng của bạn*.
2. **Cấp một port riêng.** Nó hỏi OS xin một TCP port rảnh trên `localhost` (`llm/llama_server.go:323`)
   — subprocess sẽ listen ở đó, chỉ với tới được từ local.
3. **Dựng argv.** Một tập flag tối thiểu — `--model`, `--port`, `-c` (context), `-np` (parallel),
   `--no-webui` — và điểm mấu chốt là nó để `llama-server` tự **auto-detect** phần lớn phần còn lại (kể cả số GPU layer)
   thay vì áp đặt.
4. **Exec nó.** `cmd = exec.Command(exe, params...)` (`llm/llama_server.go:393`), rồi `cmd.Start()`
   (`llm/llama_server.go:406`). Một reaper goroutine chạy `cmd.Wait()` để daemon biết ngay nếu runner
   chết.

```text
 ollama serve (Go)                              llama-server (C/C++ child)
 ┌───────────────────────────┐                  ┌────────────────────────────┐
 │ NewLlamaServer  server.go  │  FindLlamaServer │  upstream llama.cpp + ggml │
 │   → NewLlamaServerRunner   │  (pick per-HW)   │  (CUDA / Metal / CPU)      │
 │   → startProcess :805      │  exec.Command    │                            │
 │   → startLlamaServer :315  ├─────────────────►│  loads GGUF, builds graph  │
 │                            │  :393 / :406     │  listens 127.0.0.1:<port>  │
 │ llamaServerRunner          │   HTTP / TCP     │                            │
 │   .Load → WaitUntilRunning ├──GET /health────►│  /health  → ok / loading   │
 │   .Completion → POST ──────├──POST /completion►│  decode loop, sample       │
 │   reaper: cmd.Wait()       │◄──SSE: data:{…}──┤  one token per event       │
 └───────────────────────────┘                  └────────────────────────────┘
```

---

## 4.4 Sắp tới: `Load` và health poll

`Load` (`llm/llama_server.go:885`) không tự load weights — subprocess mới làm việc đó. Phía Go đợi
sẵn sàng qua `WaitUntilRunning` (`llm/llama_server.go:1117`), hàm này poll endpoint `/health` của subprocess
trong một vòng lặp cho tới khi nó báo ready, rồi parse cái phân chia VRAM/layer thực tế ra từ log
của runner và trả về danh sách device ID. Đây chính là cái "wait until running" bất đồng bộ mà load goroutine
của scheduler block lên (Chương 3, §3.4 bước 5). Nếu runner không offload được toàn bộ, nó trả về
`ErrLoadRequiredFull` (`llm/server.go:20`) — cái sentinel mà scheduler biến thành một eviction hoặc một
lỗi "too large for system memory".

> 💡 **Tip:** vì runner là một process riêng có endpoint `/health`, câu "model ready chưa?" là một
> HTTP poll, không phải một function return. Đây đúng y cái readiness handshake bạn sẽ dựng cho bất kỳ accelerator
> nào load bất đồng bộ — bạn không block host thread, bạn poll một status register.

---

## 4.5 Completion loop — daemon trong vai SSE consumer

Đây là phần khiến người ta bất ngờ: **decode loop chạy hoàn toàn bên trong subprocess C++.** Việc dựng batch,
forward pass, sampling (temperature, top-k, top-p), KV cache — tất cả là việc của llama.cpp.
Method `Completion` phía Go là một streaming HTTP client. Đi theo nó (`llm/llama_server.go:1364`):

1. **Xin một parallel slot.** Một weighted semaphore chặn xem một runner phục vụ được đồng thời bao nhiêu completion
   (số slot `-np` của nó).
2. **Dựng request.** Một `llamaServerCompletionRequest` với `Stream: true`, `CachePrompt: true`, và các
   núm sampling — `Temperature`, `TopK`, `TopP`, `MinP`, `Seed`. **Chúng được forward tới `llama-server`,
   không áp dụng trong Go.** Sampling xảy ra trong C++.
3. **POST.** Tới `http://127.0.0.1:<port>/completion` (`llm/llama_server.go:1460`).
4. **Stream.** Đọc SSE body theo từng dòng bằng một `bufio.Scanner` (`llm/llama_server.go:1501`): cắt bỏ
   prefix `data: `, unmarshal từng frame, và **phát mỗi token ra qua callback `fn`** — chính là
   closure từ `GenerateHandler` đẩy lên channel `ch` của handler (Chương 1, bước 9–10). Ở frame
   `Stop` cuối cùng, dựng một response đóng mang theo các timing và `DoneReason`.

```text
Completion()  llama_server.go:1364
  ├─ sem.Acquire (one of -np slots)
  ├─ build llamaServerCompletionRequest{Stream, Temperature, TopK, TopP, Seed}   → forwarded to C++
  ├─ POST /completion                                       :1460
  └─ for scanner.Scan() over the SSE body:                  :1501
        strip "data: "  →  unmarshal  →  fn(CompletionResponse{token})   ──► handler's ch  ──► NDJSON
        on Stop: fn(final{timings, DoneReason})
   (batch / forward / sample / KV-cache all happen INSIDE llama-server)
```

Vậy nên cái token bạn thấy trong terminal đã được sample trong C++, serialize thành một SSE frame, scan trong Go,
bọc thành một `api.GenerateResponse`, stream thành một dòng NDJSON, rồi được client in ra. Toàn bộ vai trò
của Go daemon trong việc generate là **nối ống cho cái stream**.

---

## 4.6 Lab 4 — nói chuyện trực tiếp với boundary của runner

Bạn không với tới được cái runner port riêng (nó được chọn ngẫu nhiên và bind vào localhost cho daemon dùng), nhưng
bạn quan sát được cái boundary từ cả hai phía.

```bash
# 1. watch the runner spawn: start with debug logging, then load a model
OLLAMA_DEBUG=1 ollama serve     # watch terminal A
ollama run llama3.2 "count to five" >/dev/null   # terminal B

# 2. in terminal A's logs, find: the llama-server binary path, the chosen port,
#    the /health polling, and "llama runner started"
# 3. confirm the streaming boundary by asking the daemon to stream:
curl -N http://localhost:11434/api/generate \
  -d '{"model":"llama3.2","prompt":"name three edge devices","stream":true}'
```

> 🧪 **Record in `labs/lab4-runner.md`:** từ debug log, binary `llama-server-*` được chọn (accelerator nào?)
> và cái port riêng; từ `curl -N`, chuyện là bạn nhận **một NDJSON object cho mỗi
> token** (không phải một response bự). **Kỳ vọng:** log cho thấy daemon chọn một
> binary `llama-server` đặc thù cho phần cứng, bind nó vào một localhost port, poll `/health` cho tới khi ready, rồi stream;
> `curl -N` in ra một chuỗi các dòng `{"response":"…","done":false}` kết thúc bằng một object `"done":true`
> kèm timing. Giờ bạn đã thấy cái subprocess boundary từ phía daemon và cái SSE stream từ
> phía client.

---

## 4.7 Checkpoint

1. Ở `v0.30.8`, Go daemon chạy một GGUF model bằng cách nào — in-process qua cgo, hay như một subprocess? Kể tên
   type cụ thể implement `LlamaServer`.
2. Đi qua `startLlamaServer`: binary được chọn thế nào, port được chọn thế nào, và `exec.Command`
   launch cái gì?
3. Forward pass và sampling thực sự xảy ra ở đâu? Việc của method `Completion` phía Go là gì?
4. Daemon biết runner đã ready để phục vụ bằng cách nào? Vì sao nó là một poll chứ không phải một return value?
5. Trace một token từ subprocess ra tới terminal của bạn, gọi tên các chặng SSE→callback→channel→NDJSON.
6. `ErrLoadRequiredFull` báo hiệu điều gì, và nó kích hoạt hành vi nào của chương 3?

> Nếu #1 hoặc #3 còn lung lay, đọc lại §4.2 và §4.5 — cái sự thật "daemon là một HTTP client của một C++ subprocess" là
> cả chương này, và Chương 5 dựa vào việc bạn nắm chắc nó.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Đây là cây cầu sát nghĩa nhất trong cả cuốn sách. Trên QCS605, cái inference engine của bạn là một firmware image
chạy trên DSP — một execution unit riêng mà bạn không gọi được như một function. Bạn load nó, bạn poll một
status register cho tới khi nó báo ready, bạn giao cho nó các work descriptor, và bạn hút kết quả ra từ một
queue. `llama-server` chính là cái DSP firmware image đó, và `llamaServerRunner` là host-side driver của bạn: nó tìm
đúng image cho phần cứng (`FindLlamaServer` chọn `llama-server-cuda` so với `-rocm` chính là việc bạn chọn
firmware theo target), launch nó, poll `/health` giống như bạn từng poll cái status register đó, và
stream token ra từ một SSE queue đúng cái cách bạn DMA output inference về. Ngay cả chi tiết các tham số
sampling được *forward* đi thay vì tính ở host cũng sẽ thấy quen — bạn đẩy config vào DSP
rồi để nó tự làm chủ cái inner loop, vì round-trip mỗi quyết định per-token qua boundary sẽ là chuyện
điên rồ. Bài học Ollama nói thẳng ra: giữ hot loop ở phía accelerator của boundary, và để
control plane chỉ là một stream consumer mỏng, cancel được. Kế đến ta nhìn sang engine *kia* — cái native Go
được kỳ vọng cuối cùng sẽ thay cái subprocess này — và vì sao nó chưa chạy.

**Next:** [Chapter 5 — Two Backends: llama.cpp cgo & the Native Go Engine →](05-two-backends-llamacpp-and-the-go-engine.md)
