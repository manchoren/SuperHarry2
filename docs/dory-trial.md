# Dory 2.0 local trial

The Windows trial uses the [NVIDIA reference fork](https://huggingface.co/nvidia/NVIDIA-Nemotron-Labs-Dory2.0-4B-GGUF) at commit `c7a2009584dce855eb7dece379010e89f1ceb521` and the [maternion Q5_K_M quantization](https://huggingface.co/maternion/Nemotron-Labs-Dory2.0-4B-GGUF). The installed Qwen server b13146 lacks the dory2 architecture.

From a Visual Studio x64 developer shell with CMake and Ninja, build in `%LOCALAPPDATA%\SuperHarry2\qwen4` using the pinned source as `dory-src`.

```powershell
cmake -S dory-src -B dory-build -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_OPENSSL=OFF
cmake --build dory-build --target llama-server -j 5
```

For the RTX 2060, keep a separate CUDA build. The local CUDA 13.5 toolkit includes nvcc, CRT, cudart, CCCL, NVVM, cuBLAS and the NVML development headers. In the same developer shell, set `CUDA_PATH` to the toolkit root and add its `bin` directory to PATH.

```powershell
cmake -S dory-src -B dory-cuda -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_ARCHITECTURES=75-real -DGGML_CUDA=ON -DGGML_CUDA_GRAPHS=ON -DGGML_NATIVE=ON -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_OPENSSL=OFF
cmake --build dory-cuda --target llama-server -j 5
Copy-Item "$env:CUDA_PATH\bin\x64\cublas*64_13.dll","$env:CUDA_PATH\bin\x64\cudart64_13.dll" dory-cuda\bin
& .\dory-cuda\bin\llama-server.exe --list-devices
```

Place `NVIDIA-Nemotron-Labs-Dory2.0-4B-Q5_K_M.gguf` beside the build directory. Its SHA-256 is `ddfb10832bf785a4ea1abb06078384f5e4f6e3e458f13d0c14a388f819b26f05`.

Run `scripts\start_dory_trial.ps1` from the repository to start the server. Use `scripts\start_dory_trial.ps1 -Register` once with OmniRoute running to publish the route to the local catalog. Refresh the chat and search for Dory. English is the supported language. Other languages remain selectable as input.

The launcher prefers the CUDA build when present. Use `-Cpu` for the original build. Stop the current trial before switching builds or upgrading from the single-model launcher. Run with `-Register` again when upgrading to the loop router.

Select Dory, reopen the model menu and adjust **Loops** from 1 to 4. The default is 2. The chat saves the selection per conversation using the existing effort field. Thinking stays off. One loop minimizes work per token. More loops repeat the recurrent layers and may improve accuracy. Changing the count loads a different preset on the next request, which can add several seconds.

The router loads at most one Dory preset. Each uses the same GGUF, one slot, a 16,384-token context and a five-minute idle sleep. Dory and Qwen use independent processes and can compete for VRAM. Allow the other model to sleep before loading a GPU model. The catalog entry persists across restarts. After reboot, run the launcher again before selecting Dory. To retire the trial, disable the route in model availability and stop the trial process listening on port 18087.
