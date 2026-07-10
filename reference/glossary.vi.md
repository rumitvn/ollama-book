# Glossary & Source Index

> Các thuật ngữ gom theo nhóm, rồi tới một chỉ mục **Key files** map những symbol quan trọng nhất về
> `file:line` trong bản clone đã pin. Neo trong `ollama/ollama` ở **`v0.30.8`** (`12e0437`). Kiểm chứng bất
> kỳ citation nào bằng `sed -n "<n>p" <file>` từ bên trong `../ollama`.

---

## Kiến trúc & mô hình process

| Term | Ý nghĩa |
|---|---|
| **Daemon** | Process `ollama serve` chạy dài hạn: gin HTTP server + scheduler. Là layer 3–5 của mô hình §1.2. |
| **CLI / client** | `ollama run`, `ollama pull`,… — một HTTP client của daemon (thường cùng binary, khác process). |
| **Runner** | Subprocess C/C++ `llama-server` — cái thực sự chạy inference. Do daemon spawn ra, điều khiển qua HTTP/SSE. Layer 6. |
| **Scheduler** | `server/sched.go` — quyết định model nào load lên device nào, evict để lấy chỗ, và unload runner đang idle. Chính là flagship. |
| **Process boundary** | Ranh giới nơi một process kết thúc và process khác bắt đầu. Ollama có hai: CLI↔daemon (HTTP :11434) và daemon↔runner (HTTP, port riêng). |
| **`llama-server`** | Bản llama.cpp được vendor vào, build thành binary C/C++ độc lập (`ollama-llama-server`), pin qua `LLAMA_CPP_VERSION` (`b9509`). |

## Model artifact

| Term | Ý nghĩa |
|---|---|
| **Modelfile** | Công thức (`FROM`, `PARAMETER`, `TEMPLATE`, `SYSTEM`,…) được parse thành `[]Command`. |
| **Manifest** | Một document JSON kiểu OCI/Docker v2 liệt kê một config blob + các layer blob theo digest. Mỗi model:tag một cái. |
| **Blob** | Một file content-addressed nằm dưới `blobs/sha256-…`, đặt tên theo hash của chính nội dung nó (nên nội dung giống nhau chỉ lưu một lần). |
| **Layer** | Một tham chiếu có kiểu trỏ tới đúng một blob (`…image.model`, `…image.template`, `…image.system`,…). |
| **GGUF** | Container chứa weights: magic + KV metadata + bảng tensor + dữ liệu tensor. Được đọc bởi package Go thuần `fs/ggml`. |
| **KV (metadata)** | GGUF key/value metadata (`block_count`, `embedding_length`, `attention.head_count_kv`,…) — đọc để biết kích thước model mà không cần load nó. |

## Scheduling & memory

| Term | Ý nghĩa |
|---|---|
| **`runnerRef`** | Một runner đang resident + phần bookkeeping của nó (refcount, GPU, timer keep-alive, footprint). |
| **refCount** | Số request đang in-flight tới một runner; còn > 0 thì không unload được. Parallelism trong một model chính là một refcount. |
| **The 80% rule** | Một model chỉ được đặt lên GPU nếu `predictedVRAM ≤ available × 80/100` — chừa 20% headroom cho buffer/fragmentation. |
| **`keep_alive`** | Runner idle nằm lại bao lâu trước khi một timer evict nó. Đặt theo từng request hoặc `OLLAMA_KEEP_ALIVE`. |
| **Eviction** | Unload một runner đang resident để giải phóng VRAM cho cái khác. Chọn nạn nhân, unload, rồi *đợi VRAM hồi lại*. |
| **VRAM recovery wait** | Poll device cho tới khi bộ nhớ vừa giải phóng thực sự được thu hồi rồi mới tái dùng (`waitForVRAMRecovery`). |
| **OOM reduction** | Khi load bị out-of-memory, tự thu nhỏ `num_ctx`/`num_batch` rồi thử lại (`reduceAutoNumCtxForLoadOOM`). |
| **`requireFull`** | Model có bắt buộc phải nằm trọn trong VRAM hay không. Model đầu tiên được phép spill (false); các model thêm vào phải fit (true) hoặc phải evict. |

## Inference & runtime

| Term | Ý nghĩa |
|---|---|
| **`LlamaServer`** | Interface (`llm/server.go:59`) giữa daemon và một runner. `Completion` là ranh giới sinh token. |
| **SSE** | Server-sent events — luồng `data: {…}` từng dòng mà runner phát ra và daemon tiêu thụ theo từng token. |
| **KV cache** | Kho lưu key/value của các token quá khứ theo từng layer, khiến việc generate thành tuyến tính thay vì bậc hai. Size = `2 × layers × kv_heads × head_dim × ctx × 2`. |
| **Causal cache** | KV cache mặc định (`kvcache/causal.go`); giữ toàn bộ token, mask các vị trí tương lai. |
| **Sliding-window (SWA)** | Một KV cache chỉ giữ *window* token gần nhất — bộ nhớ phẳng dù context có dài ra. |
| **Recurrent cache** | State conv + recurrent kích thước cố định cho model Mamba/RWKV — bộ nhớ hằng số bất kể context. |
| **Native Go engine** | `ml/` + `model/` — một engine inference chạy in-process, đã build đầy đủ nhưng **ngủ đông** ở tag này (`NewBackend` trả về "unsupported backend"). |
| **`Backend` / `Tensor`** | Các interface của native engine (`ml/backend.go`): bản in-process tương ứng với ranh giới `LlamaServer`. |

## Phần cứng

| Term | Ý nghĩa |
|---|---|
| **Library** | Backend GPU mà một device dùng: CUDA, ROCm, Metal, hay Vulkan. |
| **Integrated GPU (iGPU)** | Một GPU dùng chung system RAM. Được tính budget theo `min(systemFree, sharedGPUFree)`; mặc định bị lọc bỏ trừ khi có trong allow-list. |
| **Jetson / Tegra (L4T)** | Board nhúng của NVIDIA; Ollama phát hiện chúng (`JETSON_JETPACK`, `/etc/nv_tegra_release`) rồi chọn runner `cuda_jetpack*`. |
| **`MinimumMemory`** | Mức sàn dành riêng cho mỗi device (512 MiB với Metal, 457 MiB với phần còn lại) không bao giờ được tính là available. |
| **Offload** | Đặt các layer của model lên GPU. Ở tag này: Go chọn device + độ fit; `llama-server` tự dò số layer. |

## API surface

| Term | Ý nghĩa |
|---|---|
| **`Options` vs `Runner`** | `Options` = các knob lúc predict (temperature, top_p) forward theo từng request; `Runner` = các knob lúc load (num_ctx, num_gpu) nướng sẵn lúc load (đổi chúng là buộc reload). |
| **OpenAI compat** | Các route `/v1/*` — handler native với một **middleware** dịch đứng phía trước. Không có server riêng. |
| **Template** | Một Go `text/template` (lấy từ chat template trong GGUF) render messages + tools + system thành prompt string của model. |

---

## Key files — chỉ mục source

Những symbol đáng biết, theo file và line. Tất cả đã verify ở `v0.30.8`.

| Symbol | file:line | Vai trò |
|---|---|---|
| `main` | `main.go:11` | Entry point của process; dựng + chạy cây command cobra |
| `RunHandler` | `cmd/cmd.go:712` | `ollama run` — dựng options, rẽ nhánh sang generate |
| `Client.stream` | `api/client.go:170` | POST + quét response NDJSON từng dòng |
| `GenerateRequest` / `ChatRequest` | `api/types.go:62` / `:147` | Hình dạng request ở tầng trên cùng |
| `Options` / `Runner` | `api/types.go:582` / `:602` | Knob lúc predict vs lúc load |
| `GenerateRoutes` | `server/routes.go:1794` | Bảng route đầy đủ (`/api/*` + `/v1/*`) |
| `GenerateHandler` | `server/routes.go:256` | Handler `/api/generate` |
| `ChatHandler` | `server/routes.go:2422` | `/api/chat` (đồng thời phục vụ `/v1/chat/completions`) |
| `scheduleRunner` | `server/routes.go:205` | Load model + xin scheduler một runner |
| **`Scheduler`** | **`server/sched.go:61`** | Lõi scheduler (channel + map loaded) |
| **`Scheduler.load`** | **`server/sched.go:492`** | Ước lượng VRAM, đặt chỗ, evict — quyết định offload |
| `getRunner` | `server/sched.go:165` | Dựng request, fast-path tái dùng hoặc enqueue |
| `processPending` / `processCompleted` | `server/sched.go:221` / `:363` | Hai goroutine chính điều khiển mọi thứ |
| `useLoadedRunner` | `server/sched.go:471` | RefCount++ và tái dùng một runner sẵn có |
| `bestSingleGPUFit` | `server/sched.go:1061` | Fit trên một GPU (the 80% rule, `:1065`) |
| `explicitPartialGPUOffload` | `server/sched.go:786` | Phát hiện partial offload do user ép |
| `reduceAutoNumCtxForLoadOOM` | `server/sched.go:758` | Thu nhỏ context khi load bị OOM |
| `waitForVRAMRecovery` | `server/sched.go:1449` | Poll tới khi VRAM giải phóng thực sự available |
| `runnerRef` | `server/sched.go:1339` | Một runner đang resident + phần bookkeeping |
| `LlamaServer` | `llm/server.go:59` | Interface daemon↔runner |
| `NewLlamaServer` | `llm/server.go:108` | Factory cho runner kiểu subprocess-client |
| `startLlamaServer` | `llm/llama_server.go:315` | Tìm binary, chọn port, `exec.Command` |
| `FindLlamaServer` | `llm/llama_server.go:306` | Định vị binary `llama-server-*` theo từng accelerator |
| `llamaServerRunner.Completion` | `llm/llama_server.go:1364` | POST `/completion`, stream SSE → callback |
| `PredictServerVRAM` | `llm/llama_server.go:2474` | Ước lượng VRAM trước khi spawn (weights + KV) |
| `offloadedLayersRegex` | `llm/llama_server.go:2535` | Parse dòng thực tế `offloaded N/M layers to GPU` |
| `Backend` / `Context` / `Tensor` | `ml/backend.go:16` / `:94` / `:130` | Các interface của native Go engine |
| `NewBackend` | `ml/backend.go:86` | Trả về "unsupported backend" — engine ngủ đông |
| `model.New` / `populateFields` | `model/model.go:118` / `:180` | Bind tensor bằng reflection |
| `laguna.Model.Forward` | `model/models/laguna/model.go:412` | Một forward pass cụ thể viết bằng Go |
| `Cache` (interface) | `kvcache/cache.go:15` | Hợp đồng của KV-cache |
| `Causal` / `Causal.Init` | `kvcache/causal.go:20` / `:130` | KV cache mặc định + sizing |
| `Causal.buildMask` | `kvcache/causal.go:362` | Luật mask Causal / SWA / chunk |
| `GPUDevices` | `discover/runner.go:36` | Liệt kê accelerator (qua runner probe) |
| `DeviceInfo` | `ml/device.go:277` | VRAM + cờ integrated + gfx theo từng device |
| `MinimumMemory` | `ml/device.go:359` | Mức sàn dành riêng (512/457 MiB) |
| `cudaJetpack` | `discover/gpu.go:40` | Jetson/L4T → biến thể runner jetpack |
| `filterIntegratedGPUs` | `discover/runner.go:373` | Bỏ iGPU trừ khi có trong allow-list |
| `GGML.Decode` | `fs/ggml/ggml.go:573` | Decode GGUF kiểu eager |
| `KV.BlockCount` / `HeadCountKV` | `fs/ggml/ggml.go:56` / `:93` | Accessor cho GGUF metadata |
| `Manifest` / `NewLayer` | `manifest/manifest.go:16` / `manifest/layer.go:26` | Envelope của manifest + writer blob content-addressed |
| `GetModel` | `server/images.go:622` | Dựng một `Model` từ manifest + blobs |
| `createModel` | `server/create.go:691` | Ráp các layer + ghi một manifest |
| `chatPrompt` | `server/prompt.go:23` | Messages → prompt (truncate + render) |
| `Template.Execute` | `template/template.go:257` | Render messages/tools/system thành prompt |
| `ChatMiddleware` | `middleware/openai.go:408` | Adapter OpenAI `/v1/chat/completions` |
| `FromChatRequest` / `ToChatCompletion` | `openai/openai.go:482` / `:262` | Bộ chuyển đổi OpenAI ⇄ Ollama |

---

*A RumitX publication · [rumitx.com](https://rumitx.com) · grounded in `ollama/ollama` @ `v0.30.8`*
