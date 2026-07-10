# Chapter 8 — Capstone: The API Surface & Staying Current

> **Goal:** Ráp cả hệ thống lại với nhau ở phần rìa của nó và học cách giữ cho tấm bản đồ của bạn luôn mới. Ta đi một vòng qua catalog API công khai, route table, lớp **OpenAI-compatibility** (làm sao `/v1/chat/completions` trở thành một chat Ollama native), và prompt **templating** — rồi bạn tự đọc một PR Ollama đã merge thật mà không cần trợ giúp, và re-sync lại các citation của sách sau khi re-pin sang một tag mới hơn. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 8.1 Vì sao quan trọng

Giờ bạn đã hiểu Ollama từ cú gõ phím xuống tới GPU. Chương này khép vòng tròn lại ở phía trên cùng — cái HTTP surface mà mọi client đều chạm vào — rồi trao cho bạn kỹ năng duy nhất mà một cuốn sách from-the-source tồn tại để trao: khả năng tiếp tục đọc source *sau khi* sách đã hết. Ollama ra bản mới liên tục; một cuốn sách đã pin chỉ là một snapshot. Capstone là học cách re-pin, re-verify, và đọc một PR đang sống — để tấm bản đồ vẫn là của bạn.

---

## 8.2 Catalog API

Mỗi request và response đều là một struct trong `api/types.go`. Những shape ở tầng trên cùng:

| Type | Line | Endpoint |
|---|---|---|
| `GenerateRequest` | `api/types.go:62` | `POST /api/generate` |
| `ChatRequest` | `api/types.go:147` | `POST /api/chat` (carries `Messages` + `Tools`) |
| `EmbedRequest` | `api/types.go:613` | `POST /api/embed` |
| `CreateRequest` | `api/types.go:666` | `POST /api/create` |

Struct quan trọng nhất là `Options` (`api/types.go:582`) — đám núm chỉnh sampling — nó **embed** luôn
`Runner` (`api/types.go:602`). Cái embedding đó mã hoá một luật kiến trúc thật mà bạn đã gặp xuyên suốt cuốn
sách:

- **`Options`** (predict-time): `Temperature`, `TopP`, `TopK`, `Seed`, `NumPredict`, `Stop` — áp cho mỗi
  request, forward xuống runner (Chapter 4).
- **`Runner`** (load-time): `NumCtx`, `NumBatch`, `NumGPU`, `MainGPU`, `UseMMap` — nướng sẵn vào lúc model được
  *load*.

> 🧠 **Mental model:** cái split `Options`/`Runner` *chính là* luật reload. Đổi một field của `Runner` (`num_ctx`,
> `num_gpu`) thì scheduler buộc phải reload runner với một memory footprint mới (Chapters 3, 6). Đổi một field
> của `Options` (`temperature`) thì nó chỉ là một giá trị khác được forward theo lần `Completion` kế tiếp. Khi
> ai đó hỏi "sao đổi num_ctx thì reload model mà đổi temperature thì không?" — chỉ vào đây.

---

## 8.3 Route table

Tất cả các route đều đăng ký trong `GenerateRoutes` (`server/routes.go:1794`). Phần inference + management cốt lõi:

| Method | Path | Handler |
|---|---|---|
| POST | `/api/generate` | `GenerateHandler` (`server/routes.go:256`) |
| POST | `/api/chat` | `ChatHandler` (`server/routes.go:2422`) |
| POST | `/api/embed` | `EmbedHandler` (`server/routes.go:754`) |
| POST | `/api/create` | `CreateHandler` (`server/create.go:50`) |
| POST | `/api/pull` · `/api/push` | `PullHandler` · `PushHandler` |
| GET | `/api/tags` · `/api/ps` | `ListHandler` · `PsHandler` |
| POST | `/api/show` | `ShowHandler` |

Và phần OpenAI-compatible — mỗi cái đều là **một native handler có sẵn với một translation middleware đặt ở
phía trước**:

| Method | Path | Middleware → Handler |
|---|---|---|
| POST | `/v1/chat/completions` | `ChatMiddleware()` → `ChatHandler` (`server/routes.go:1869`) |
| POST | `/v1/completions` | `CompletionsMiddleware()` → `GenerateHandler` |
| POST | `/v1/embeddings` | `EmbeddingsMiddleware()` → `EmbedHandler` |
| GET | `/v1/models` | `ListMiddleware()` → `ListHandler` |

> 💡 **Tip:** không có "OpenAI server" riêng nào cả. `/v1/*` vẫn là cùng một daemon, cùng những handler, chỉ
> gắn thêm một request/response adapter lên trên. Đó là lý do mọi model Ollama dùng được ngay từ bất kỳ OpenAI
> SDK nào — trỏ base URL vào `localhost:11434/v1` là middleware lo phần còn lại.

---

## 8.4 Bản dịch OpenAI, qua một trace duy nhất

`/v1/chat/completions` là ví dụ chuẩn mực. Middleware viết lại request tại chỗ, tráo response writer, rồi gọi
native handler — cái handler không hề biết mình đang phục vụ OpenAI.

1. Route đặt `middleware.ChatMiddleware()` (`middleware/openai.go:408`) trước `s.ChatHandler`.
2. Middleware bind cái JSON OpenAI, rồi gọi `openai.FromChatRequest` (`openai/openai.go:482`): nó duyệt qua
   `messages` của OpenAI (string, multimodal, tool) thành `[]api.Message`, và map các sampling param
   (`max_tokens` → `num_predict`, `temperature`, `top_p`, `seed`, `stop`) vào một options map của Ollama.
3. Nó re-encode cái `api.ChatRequest` đã dịch làm request body và bọc `c.Writer` trong một `ChatWriter`,
   rồi gọi `c.Next()` — và `ChatHandler` (`server/routes.go:2422`) chạy như bình thường.
4. Trên đường ra, `ChatWriter` chuyển từng `api.ChatResponse` native ngược lại: streaming frame qua
   `ToChunks`, hoặc một object `chat.completion` duy nhất qua `ToChatCompletion` (`openai/openai.go:262`, đủ cả
   `system_fingerprint: "fp_ollama"`).

```text
OpenAI JSON ─► /v1/chat/completions ─► ChatMiddleware (openai.go:408)
                  ├─ FromChatRequest  → api.ChatRequest        (openai.go:482)
                  ├─ rewrite body, wrap writer
                  └─ c.Next() ─► ChatHandler (native)          (routes.go:2422)
                                     │ streams api.ChatResponse
                  ChatWriter ◄───────┘
                  └─ ToChunks / ToChatCompletion → OpenAI JSON  (openai.go:262)
```

---

## 8.5 Prompt templating

Trước khi runner nhìn thấy text, các message được gộp thành một prompt string duy nhất. `chatPrompt`
(`server/prompt.go:23`) làm hai việc: **nhét history vừa với context window** (bỏ dần các message cũ nhất,
luôn giữ system + message cuối, tính ~768 token mỗi ảnh, cho tới khi vừa `num_ctx`) và **render**.
Việc render gọi `Template.Execute` (`template/template.go:257`) của model, nơi prompt template — một Go
`text/template` được `Parse` (`template/template.go:145`) — biến `{Messages, Tools, System, Think}` thành đúng
cái string format mà model đã được train. Tools, system prompt, và cái slot assistant còn mở để generate đều
được render ở đây.

> 📌 Bản thân cái template thường đến từ metadata `tokenizer.chat_template` của GGUF (Chapter 2),
> được fuzzy-match với các template bundle sẵn lúc create. Nên chat format là *một phần của model artifact* —
> đó là lý do hai model trả lời cùng một call `/api/chat` bằng những prompt string hoàn toàn khác nhau ở phía
> dưới.

---

## 8.6 Capstone exercise — read a real PR unaided

Đây là lễ tốt nghiệp. Chọn một PR vừa merge gần đây có động tới một subsystem mà bạn giờ đã biết, và đọc nó
mà không cần trợ giúp.

```bash
cd ../ollama
gh pr list --state merged --limit 30          # or browse github.com/ollama/ollama/pulls
# choose one touching server/sched.go, llm/llama_server.go, kvcache/, or discover/
gh pr view <NUMBER> --json title,files,body
gh pr diff <NUMBER>
```

> 🧪 **Record in `labs/lab8-pr.md`:** số PR và tiêu đề; nó động tới **layer** nào trong mô hình ở §1.2;
> một tóm tắt 3–5 câu về *cái gì đã đổi và vì sao*, bằng lời của bạn, có cite các `file:line` mà nó sửa;
> và một câu về việc nó sẽ thay đổi một khẳng định nào trong cuốn sách này ra sao. **Expected:** bạn đặt được
> PR vào đúng vị trí trong kiến trúc, đọc được diff của nó đối chiếu với các chương đã học, và giải thích được
> ý đồ của nó mà không cần trợ giúp bên ngoài. Đó mới là điểm mấu chốt của cuốn sách — không phải bạn thuộc lòng
> `v0.30.8`, mà là bạn đọc được bất kỳ phiên bản Ollama nào tiếp theo.

---

## 8.7 Staying current — re-pin lại cuốn sách

Ollama đi rất nhanh; các citation của bạn sẽ trôi lệch. Nghi thức re-sync:

```bash
# 1. find the newest stable tag
gh api repos/ollama/ollama/tags --jq '.[0:5][].name'

# 2. re-clone at the new tag beside the book
cd ..
git clone --depth 1 --branch <NEW_TAG> https://github.com/ollama/ollama ollama-<NEW_TAG>

# 3. re-verify a sample of this book's anchor citations
cd ollama-<NEW_TAG>
grep -n 'func (s \*Scheduler) load'        server/sched.go     # Ch 3
grep -n 'func .*llamaServerRunner.*Completion' llm/llama_server.go  # Ch 4
grep -n 'func NewBackend'                  ml/backend.go       # Ch 5 — is the Go engine wired yet?
grep -n 'func (c \*Causal) Init'           kvcache/causal.go   # Ch 6
grep -n 'func cudaJetpack'                 discover/gpu.go     # Ch 7
```

> ⚠️ Ba thứ trôi lệch nhanh nhất và đáng cố ý kiểm lại: (1) **line number** ở mọi nơi —
> verify bằng `grep`/`sed`, đừng bao giờ tin một con số cũ; (2) **runner** — `llm/llama_server.go` bị viết lại
> thường xuyên; (3) **cú đánh lửa của Go engine** — chạy lại phần check ở §5.7 để tìm một *call* `RegisterBackend("ggml", …)`,
> vì cái ngày nó xuất hiện, khẳng định "dormant" ở Chapter 5 lật ngược lại và các text model của bạn có thể bắt
> đầu chạy in-process. Khi re-pin, cập nhật `PINNED`/`UPSTREAM_PINNED` trong `site_src/build_site.py` rồi rebuild.

---

## 8.8 Checkpoint

1. Vì sao đổi `num_ctx` thì reload model mà đổi `temperature` thì không? Buộc nó vào một struct trong
   `api/types.go`.
2. Cái OpenAI surface `/v1/*` được cài đặt thế nào so với các native handler `/api/*`?
3. Trace `/v1/chat/completions`: nêu tên middleware, converter chiều vào, và converter chiều ra.
4. `chatPrompt` làm hai việc gì, và chat template của một model gốc gác đến từ đâu?
5. Re-pin: ba thứ nào trôi lệch nhanh nhất, và bạn re-verify từng cái ra sao?
6. Chọn function flagship của bất kỳ chương nào — `grep` nào xác nhận nó vẫn còn tồn tại trên một tag mới?

> Nếu #2 hay #3 còn lung lay, đọc lại §8.3–§8.4 — "OpenAI là một middleware trên các native handler" là insight
> capstone gọn gàng nhất. Nếu #5 còn lung lay, đọc lại §8.7; staying current chính là kỹ năng mà cả cuốn sách
> này hướng tới.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Bạn kết thúc ngay tại nơi bản năng của mình bắt đầu. Cái API surface ở đây cũng chính là thứ bạn từng expose
lên trên DSP inference stack — một hợp đồng ổn định che giấu một runtime đặc thù phần cứng đang sôi sục bên
dưới. Cái split `Options`/`Runner` chính là sự phân biệt tham số load-time-vs-runtime mà bạn đã ép buộc để một
caller không thể vô tình kích hoạt reload model chỉ bằng cách vặn một núm sampling. OpenAI middleware là cái
pattern protocol-shim bạn viết mỗi khi một client mới cần nói chuyện với cùng một engine qua một wire format
khác — dịch ở phần rìa, giữ phần lõi nguyên vẹn. Và cái nghi thức staying-current là kỷ luật bạn sống cùng qua
mỗi lần respin silicon: đừng bao giờ tin đám offset của quý trước, re-verify với chính cái build thực tế, và
canh chừng những component chịu lực cho tới đúng khoảnh khắc chúng bị thay thế. Cái bản năng cuối cùng đó là
thứ quý giá nhất mà cuốn sách này có thể để lại cho bạn. Ollama đang giữa chừng một cuộc migration — hôm nay là
một C++ subprocess, ngày mai là một native Go engine — và vì bạn đã đọc nó từ source, bạn sẽ thấy cái công tắc
bật đúng cái ngày nó xảy ra, trong một call `RegisterBackend`, và bạn sẽ biết chính xác nó nghĩa là gì. Bạn
không học `v0.30.8`. Bạn học được cách đọc Ollama.

**Next:** [Glossary & Source Index →](reference/glossary.md) · or revisit the
[flagship](03-the-scheduler-and-runner-lifecycle.md).
