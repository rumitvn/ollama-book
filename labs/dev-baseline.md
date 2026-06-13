# Dev Baseline — Ollama `v0.30.8` (commit `12e0437`)

Captured during Chapter 0 setup. Reference line for every later lab.

## Machine
- Device/CPU: **<fill in: e.g. Apple M-series / x86_64 + NVIDIA RTX / Jetson Orin>**, OS **<fill in>**, arch **<fill in>**
- Accelerator: **<fill in: CUDA / ROCm / Metal / Vulkan / CPU-only>**
- Toolchain: **Go** (for the source build), **installed Ollama** (for running labs)

## Versions & build
| measure | command | result |
|---------|---------|--------|
| pinned commit | `cd ../ollama && git log -1 --format='%h %d'` | **<fill: 12e0437 (tag: v0.30.8)>** |
| Go version | `go version` | **<fill: need >= 1.26.0 per go.mod>** |
| green build | `cd ../ollama && go build .` | **<fill: pass / fail + first failure>** |
| source `--version` | `cd ../ollama && ./ollama --version` | **<fill>** |
| installed daemon | `curl -s localhost:11434/api/version` | **<fill: the running daemon's version>** |
| llama.cpp pin | `cat ../ollama/LLAMA_CPP_VERSION` | **<fill: b9509>** |

## First trace (the client/server split — §0.7, §1.5)
```bash
ollama run llama3.2 "say hi in 3 words"   # then, while loaded:
ollama ps
ps aux | grep -E "ollama|llama-server" | grep -v grep
```
| probe | what to look at | result |
|-------|-----------------|--------|
| tokens streamed | `ollama run` output appears incrementally | **<fill: streamed / all-at-once>** |
| two processes | `ps` shows the daemon AND a runner child | **<fill: PIDs of ollama + llama-server>** |
| keep-alive | `ollama ps` "until" column | **<fill: e.g. 4 minutes from now>** |
| processor | `ollama ps` "PROCESSOR" column | **<fill: 100% GPU / GPU+CPU split / 100% CPU>** |

## Quick interpretation
- The pinned commit matching `12e0437` = your `file:line` citations will resolve (§0.2).
- `ollama run` streaming via an HTTP POST = the CLI is a client of the daemon (§1.2, §1.4).
- **Two** processes = the daemon↔runner boundary; the `llama-server` child runs the math (§4.1).
- An `until` a few minutes out = the keep-alive timer that will evict the idle runner (§3.6).
- The PROCESSOR split = the offload decision from §7.5, made for your hardware.

## Reproduce the pin check
```bash
cd ~/Documents/learning/ollama
git log -1 --format='%h %d'
go version
cat LLAMA_CPP_VERSION
go build . && ./ollama --version
```

## TODO (fill in later chapters)
- [ ] Ch2: record the manifest layer mediaTypes + GGUF `block_count`/`head_count_kv` in `lab2-model.md`.
- [ ] Ch3: record keep-alive eviction timing + the 2nd-model fit/evict decision in `lab3-scheduler.md`.
- [ ] Ch4: record the chosen `llama-server-*` binary + the per-token NDJSON stream in `lab4-runner.md`.
- [ ] Ch5: record that `RegisterBackend` is never *called* (Go engine dormant) in `lab5-backends.md`.
- [ ] Ch6: record `ollama ps` SIZE at num_ctx 512 vs 8192 + the KV formula in `lab6-kvcache.md`.
- [ ] Ch7: record your discovered device/library/VRAM + the offload split in `lab7-hardware.md`.
- [ ] Ch8: record the newest stable tag + whether `NewBackend` is wired yet in `lab8-pr.md`.
