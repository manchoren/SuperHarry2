# Local Qwen 4 trial

## Problem Statement

The owner wants to try Qwen 4 locally from the SuperHarry2 chat while keeping the existing Qwen 3.5 model available on a Windows host with 16 GB of RAM and a 6 GB GPU.

## Solution

Keep `qwen3.5:4b` available in Ollama and as the existing local fallback for `Auto`. Add Qwen 4 as an explicitly selectable local model for the owner to try.

## User Stories

1. As the owner, I want Qwen 4 to run through local Ollama so that I can try it without cloud inference charges.
2. As a chat user, I want both models visible in the existing selector so that I can choose a model per conversation.
3. As a chat user, I want existing Qwen 3.5 selections and the local fallback for `Auto` to keep working so that the trial does not disrupt my chats.
4. As the owner, I want to try Qwen 4 myself so that I can judge latency and response quality in my own workflow.

## Implementation Decisions

- Check the installed Ollama version, memory and disk space. Evaluate Unsloth's `UD-IQ2_XXS` first, including its separate n-gram table. Treat it as a candidate until Ollama loads it successfully on this host.
- Install the compatible quantization under a separate model name and start with a short context. If the model cannot load on this host, record the exact error and keep the existing Qwen 3.5 route available.
- Register Qwen 4 as a separate Model route in OmniRoute and make it selectable through the existing model catalog. Keep the current default and `Auto` route configuration. Selection of Qwen 4 is explicit.

## Testing Decisions

- Use the existing Ollama and Django chat smoke checks as references. Verify that Ollama lists both models and that Qwen 4 can complete a brief text reply while Docker Desktop is running.
- In the SuperHarry2 chat, confirm both Model routes are selectable and each can complete a streamed text reply. Confirm that the existing local fallback in `Auto` still points to Qwen 3.5.
- Record observed response time as context for the owner's trial. The owner evaluates latency and response quality.

## Out of Scope

- Cloud inference, changes to `Auto`, production rollout, and validation of tools or attachments.

## Further Notes

Sources: [Ollama Qwen 4 tags](https://ollama.com/library/qwen4/tags), [Unsloth quantizations](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF), and [SuperHarry2 architecture](architecture.md).

## Runtime validation

- Host: Windows 11, Ollama 0.40.21, 16 GB RAM, NVIDIA GeForce RTX 2060 with 6 GB VRAM, 114 GB free disk.
- Existing Qwen 3.5 route: `qwen3.5:4b` is installed and remains the local fallback for `Auto`.
- Ollama registry attempt: `ollama pull hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-IQ2_XXS` returned HTTP 400 because the repository contains sharded GGUF files and this Ollama version does not support pulling that layout directly.
- The 23 GB UD-IQ2_XXS shards were downloaded, but Ollama 0.40.21 could not create the alias from the split GGUF layout and the local GGUF merge utility ran out of memory.
- The official registry build `qwen4:35b-a3b-q4_k_m` was pulled successfully (36 GB), but a short Ollama load reply failed: `llama-server startup failed after projector CPU offload retry` / `unable to allocate CUDA_Host buffer`.
- Result: Qwen 4 is installed but unavailable for inference on this host; Qwen 3.5 provisioning and the existing Auto route remain intact.
- `qwen4:35b-a3b-q4_k_m` is uninstallled
- tying with UD-IQ1_S version 
## Standalone runtime

The failed official Ollama build was removed. The Windows host runs the
Unsloth `UD-IQ1_S` build in `llama.cpp` with CPU inference and an 8,192-token
context. The launcher is `%LOCALAPPDATA%\SuperHarry2\qwen4\Start-Qwen4.ps1`.

Set `LLAMA_CPP_MODEL=qwen4:35b-a3b-ud-iq1_s` in the local `.env` to enable
the standalone route. Provisioning and redeployment verify the model through
Docker and publish its actual context window when registering `superharry-llama/qwen4:35b-a3b-ud-iq1_s`.
On Windows they install the `SuperHarry2-Qwen4` scheduled task. It starts the
installed launcher at sign-in or during deployment if the server is offline,
and retries failed runs.
The model is an explicit selection and Auto continues to use its Ollama
fallback.

Interactive Qwen 4 chat requests start with a compact tool discovery definition.
The model can request additional tool definitions in later rounds, and an
explicit skill selection exposes skill invocation on the first request. Tool
execution keeps the existing authorization and argument checks. Provisioning
sets a minimum 240-second timeout on the Qwen 4 OmniRoute connection to allow
for CPU prompt processing.
