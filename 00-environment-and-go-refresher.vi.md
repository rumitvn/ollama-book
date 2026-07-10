# Chapter 0 — Environment & a Go Refresher

> **Goal:** Có được một green build của Ollama từ source bằng Go toolchain, hiểu đúng cái chỗ *duy nhất* nó
> thò tay sang C/C++ (cái `llama-server` được vendor kèm, build bằng CMake), và ôn lại bốn Go idiom mà
> codebase dựa vào nhiều nhất — **goroutines, channels, interfaces, và `context.Context`** — vì cái scheduler
> ở Chapter 3 chẳng qua chỉ là bốn idiom đó áp vào đúng bài toán mà bạn từng phải giải bằng tay trên con
> Hexagon. Grounded in `ollama/ollama` at **`v0.30.8`** (`12e0437`).

---

## 0.1 Vì sao quan trọng

Bạn có thể đọc Ollama mà không cần build nó — nhưng đừng làm vậy. Cái hay của một cuốn sách from-the-source là
bản clone nằm cạnh bạn là *thật*: bạn `grep` được nó, `git log` được nó, build được nó và ngồi xem nó chạy.
Riêng Ollama còn có một câu chuyện build đáng để nắm ngay từ đầu, vì nó giải thích cái sự thật kiến trúc quan
trọng nhất trong cả cuốn sách: **cái chương trình Go mà bạn build ra không phải là thứ chạy model của bạn.**
Phần Go là một daemon, một scheduler, và một registry client. Mấy phép nhân ma trận thật sự thì chạy trong một
binary C/C++ tách rời — `llama-server` — mà phía Go compile ra, ship kèm, định vị, rồi khởi chạy như một
subprocess. Biết điều đó từ phút đầu tiên sẽ giúp bạn đỡ bối rối rất nhiều ở Chapter 4 và 5.

Chương này giúp bạn có được một bản clone chạy được và ôn vừa đủ Go để các chương sau đọc như văn xuôi chứ
không phải như syntax. Nếu bạn đến từ C và DSP firmware, Go sẽ cho cảm giác như "C với một runtime cho bạn
green threads và một garbage collector miễn phí" — mà đó chính xác là trực giác đúng.

---

## 0.2 Module và toolchain

Ollama là một Go module duy nhất. File `go.mod` ở gốc nói cho bạn mọi thứ về toolchain (`go.mod:1`, `go.mod:3`):

```go
module github.com/ollama/ollama

go 1.26.0
```

Entry point thì bé tí — `main.go:11`:

```go
func main() {
	cobra.CheckErr(cmd.NewCLI().ExecuteContext(context.Background()))
}
```

Đó là toàn bộ chương trình dưới góc nhìn của Go: dựng một cây command [cobra](https://github.com/spf13/cobra)
(`cmd.NewCLI()`) rồi chạy nó với một background `context.Context`. Mọi subcommand — `serve`, `run`,
`pull`, `create`, `ps` — đều mọc ra từ cái cây đó. HTTP daemon, scheduler, model engine: tất cả đều được với
tới bằng cách dispatch một cobra subcommand.

Các external dependency chính, mỗi cái một dòng nhiệm vụ (đều lấy từ `go.mod`):

| Dependency | Role |
|---|---|
| `github.com/spf13/cobra` | the CLI command framework (`ollama run`, `serve`, …) |
| `github.com/gin-gonic/gin` | the HTTP router for the REST API (`server/routes.go`) |
| `golang.org/x/sync` | concurrency primitives — the scheduler uses `semaphore.Weighted` |
| `github.com/charmbracelet/bubbletea` + `lipgloss` | the terminal UI (spinners, progress bars) |

> 📁 Hai nửa của repo: cây **Go** (`server/`, `llm/`, `ml/`, `cmd/`, `api/`, `discover/`,
> `kvcache/`, …) là phần mà cuốn sách này đọc. Cây **C/C++** (`llama/`, `ml/backend/ggml/…`) là llama.cpp +
> ggml được vendor kèm, chính là thứ trở thành cái runner binary. File `LLAMA_CPP_VERSION` pin nó lại: ở tag
> này nó ghi `b9509`.

---

## 0.3 Build nó — Go binary trước, native runner để sau

Để đọc-và-trích-dẫn thì một bản Go build thuần là đủ:

```bash
cd ../ollama
go build .          # produces ./ollama (the Go daemon + CLI)
./ollama --version
```

Cái đó cho bạn daemon. Muốn *chạy inference* thật từ một source build thì bạn còn cần native runner nữa, mà nó
là một CMake project — file `CMakeLists.txt` ở gốc lái nó, còn cái của chính runner ở
`llama/server/CMakeLists.txt:2` đặt tên cho nó:

```cmake
project(ollama-llama-server C CXX)
```

Vậy là có hai artifact: cái Go `ollama` binary, và một-hoặc-nhiều `llama-server-*` binary (mỗi accelerator một
cái: `llama-server-cuda`, `llama-server-rocm`, `llama-server-darwin`, …). Phía Go tìm đúng cái cần dùng lúc
runtime — ta sẽ thấy chính xác chỗ nào ở Chapter 4.

> 💡 **Tip:** bạn **không** cần compile toàn bộ cây native chỉ để theo cuốn sách này. Với mọi lab, cứ cài bản
> Ollama prebuilt bình thường (`ollama serve` từ package chính thức) rồi chạy lab dựa trên *cái đó*. Bản clone
> từ source là để đọc và `grep`; cái daemon đã cài là để chạy lab. Đừng trộn lẫn hai thứ.

> ⚠️ Đừng `make`/`cmake` toàn bộ cây upstream "cho chắc." Nó kéo về nguyên một CUDA/ROCm toolchain và tốn rất
> nhiều thời gian. Cứ build Go binary (nhanh), đọc phần C, và chạy lab dựa trên bản Ollama đã cài.

---

## 0.4 Go refresher #1 — goroutines và channels (toàn bộ từ vựng của scheduler)

Một **goroutine** là một lời gọi hàm có tiền tố `go`, chạy concurrently trên scheduler của Go runtime
(green threads, được multiplex trên các OS thread). Một **channel** là một pipe có kiểu, có thể buffered tuỳ ý,
mà các goroutine dùng để chuyền giá trị cho nhau một cách an toàn. Ghép lại, chúng là câu trả lời của Go cho
"làm sao các đơn vị công việc độc lập nói chuyện với nhau mà không phải khoá lock quanh mọi thứ." Nếu năm 2021
bạn từng ngồi hand-schedule vector work trên Hexagon rồi đồng bộ nó về ARM core, thì đây đúng là ý tưởng đó,
chỉ có phần sổ sách được làm hộ bạn.

Bạn sẽ thấy đúng cái hình producer/consumer định nghĩa đường đi của request. Trong `GenerateHandler`, server
tạo một channel, đổ đầy nó từ một goroutine, rồi rút cạn ở chỗ khác
(`server/routes.go:619`–`:624`):

```go
ch := make(chan any)
go func() {
	defer close(ch)
	// ... r.Completion(ctx, ..., func(cr llm.CompletionResponse) { ch <- /* a token */ })
}()
```

Một goroutine sản xuất token vào `ch`; một cái khác (thằng HTTP streamer) tiêu thụ chúng. `defer close(ch)`
báo hiệu "hết giá trị rồi." Đó là streaming idiom kinh điển của Go, và Ollama dùng nó ở khắp nơi mỗi khi một
model phát ra một stream.

Nửa còn lại là **`select`**, thứ chờ trên nhiều channel cùng lúc. Vòng lặp lõi của scheduler là một cái
`select` to đùng (`server/sched.go:221` là `processPending`, mà vòng lặp của nó đọc `ctx.Done()`,
`pendingReqCh`, và `unloadedCh`). Còn cái bounded-queue idiom — "enqueue nếu còn chỗ, không thì reject" — là
một `select` có `default` (`server/sched.go:200`–`:204`):

```go
select {
case s.pendingReqCh <- req:
default:
	req.errCh <- ErrMaxQueue
}
```

> 🧠 **Mental model:** goroutine là *worker*, channel là *băng chuyền*, `select` là *một worker đứng chờ ở nhiều
> băng chuyền cùng lúc và hành động theo cái nào chạy trước*. Giữ lấy bức tranh đó: Chapter 3 là một worker
> (`processPending`) canh ba băng chuyền (request mới, request đã xong, tín hiệu VRAM vừa được giải phóng).

---

## 0.5 Go refresher #2 — interfaces (cái seam bạn sẽ băng qua liên tục)

Một **interface** trong Go là một tập method signature. Bất kỳ type nào có mấy method đó thì thoả nó — một cách
implicit, không cần từ khoá `implements`. Interface là cách Ollama giấu đi câu hỏi "model runtime này thực ra
là loại gì" sau một contract duy nhất. Cái quan trọng nhất trong cả cuốn sách là `LlamaServer` (`llm/server.go:59`):

```go
type LlamaServer interface {
	// ... Load, WaitUntilRunning, Completion, Ping, Pid, ...
}
```

Các handler và scheduler phụ thuộc vào cái *interface* này, chứ không phải vào cái type subprocess-client cụ
thể nằm sau nó. Đó là idiom Go kinh điển **"accept an interface, return a struct"**: `scheduleRunner` trả về
runner của nó với kiểu là `llm.LlamaServer` (`server/routes.go:205`), nên caller chỉ nhìn thấy behavior, không
bao giờ thấy mấy chi tiết subprocess lằng nhằng. Native Go engine cũng có cái seam tương tự của riêng nó,
`Backend` (`ml/backend.go:16`) — ta sẽ gặp nó ở Chapter 5.

> 💡 **Tip:** khi bạn muốn biết "ở đây thực ra có thể xảy ra chuyện gì," hãy tìm interface và đọc cái method
> set của nó. Interface *chính là* bề mặt API giữa hai subsystem. `LlamaServer` là contract giữa daemon và
> model runtime; mọi thứ còn lại chỉ là implementation.

---

## 0.6 Go refresher #3 — `context.Context` (cancellation, luồn khắp nơi)

Một `context.Context` mang cancellation và deadline đi xuống dọc theo cây gọi hàm. Khi caller cancel, mọi hàm
đang giữ context đó đều quan sát được (qua `<-ctx.Done()`) và thoát ra. CLI nối SIGINT vào một context cancel
(`cmd/cmd.go` quanh đường generate) để Ctrl-C dừng một lần generation cho sạch sẽ; server thì luồn
`c.Request.Context()` chạy suốt xuống tới scheduler và lời gọi `Completion` của runner. Mỗi khi bạn thấy một
hàm có tham số đầu tiên là `ctx context.Context`, hãy đọc nó là "công việc này có thể bị cancel."

Scheduler thậm chí còn dùng cái context-done của một request như một *event*: khi một request kết thúc (context
của nó done), một watcher goroutine đẩy request đó lên `finishedReqCh` để scheduler giảm refcount của runner.
Ở đây cancellation không chỉ là dọn dẹp — nó là một tín hiệu scheduling.

---

## 0.7 Lab 0 — green build và một lần trace đầu tiên

Build Go binary từ bản clone và xác nhận version, rồi tự chứng minh cho mình rằng `ollama run` *chỉ là một HTTP
client* bằng cách xem nó nói chuyện với daemon.

```bash
# 1. build the Go daemon from source
cd ../ollama
go build .
./ollama --version

# 2. in a second terminal, run the installed daemon (or ./ollama serve)
ollama serve

# 3. watch the API while you "run" a model
#    (this is the whole point: `ollama run` POSTs to the daemon)
curl -s http://localhost:11434/api/version
ollama run llama3.2 "say hi in 3 words"
```

> 🧪 **Record in `labs/lab0-build.md`:** kết quả `go build` và output của `./ollama --version`; cái
> `/api/version` JSON; và một câu về điều bạn quan sát được. **Expected:** bản source build cho ra một
> `ollama` binary chạy được mà `--version` khớp với tag bạn đã pin, và `ollama run` sinh ra token bằng cách
> POST tới `localhost:11434` — tức là CLI là một client của daemon, chứ không phải thứ chạy model. Bạn vừa
> xác nhận được cái client/server split trước khi đọc một dòng nào của scheduler.

---

## 0.8 Checkpoint

1. `main.go` thực ra làm gì, gói trong một câu? Library nào biến argv thành các subcommand?
2. Kể tên hai build artifact mà một full source build sinh ra. Cái nào chạy phần toán của model?
3. Viết ra streaming idiom kinh điển của Go (channel + goroutine + `defer close`). Ollama dùng nó ở chỗ nào
   trong `routes.go`?
4. Idiom `select { case …: default: … }` dùng để làm gì, và scheduler dùng nó để ép buộc điều gì?
5. Trong Go, một type "satisfy" interface `LlamaServer` nghĩa là sao — và vì sao daemon phụ thuộc vào
   interface thay vì cái type cụ thể?
6. Việc luồn một `context.Context` mua cho bạn cái gì, và scheduler tái sử dụng cancellation làm tín hiệu
   scheduling như thế nào?

> Nếu câu #2 còn mờ, đọc lại §0.2–§0.3 — cái split Go-binary-vs-native-runner là xương sống của Chapter 4–5.
> Nếu câu #3 hoặc #4 còn mờ, đọc lại §0.4; scheduler ở Chapter 3 là đúng hai idiom đó, không gì hơn.

---

## 🔌 Connect to your past (QCS605 / Hexagon DSP)

Trên con QCS605 bạn đã sống với đúng cái split mà chương này dựng lên. ARM core chạy control logic của bạn;
Hexagon DSP chạy mấy tensor kernel thật sự; và hai bên nói chuyện qua một ranh giới được quản lý cẩn thận, với
lifecycle riêng và mấy cú handshake "đã sẵn sàng chưa" của riêng nó. Kiến trúc của Ollama chính là cái pattern
đó được dựng lại trong Go: cái `ollama` daemon là ARM control plane của bạn, còn `llama-server` là DSP của bạn
— một execution unit tách rời, với process boundary riêng, mà control plane spin up, chờ, đút việc vào, rồi
tear down. Các Go idiom ở §0.4–§0.6 là bộ đồ nghề để quản lý đúng loại ranh giới đó: goroutines và channels là
cách bạn giữ cho control plane còn responsive trong khi accelerator đang cày; `context` là đường cancellation
của bạn khi host đổi ý; interfaces là cách bạn không để "accelerator nào" rò rỉ vào control logic. Bạn từng
viết tất cả những cái đó bằng tay trong C, với mailbox và DMA và polling. Phần còn lại của cuốn sách là xem một
người làm đúng công việc đó với một runtime đưa cho bạn mấy cái mailbox miễn phí.

**Next:** [Chapter 1 — Mental Model & Repo Map →](01-mental-model-and-repo-map.md)
