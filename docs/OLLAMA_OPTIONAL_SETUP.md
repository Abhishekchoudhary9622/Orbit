# Optional Local AI Setup Guide (Ollama)

**ORBIT does not require Ollama.** All everyday Windows operations — launching/closing/minimizing/maximizing/restoring apps, dynamic app discovery, searching local files, browser launching, volume control, and local Faster-Whisper voice recognition — work **100% locally without Ollama or cloud AI**.

Install Ollama only if you want **offline natural-language planning** for complex multi-step tasks without sending data to a cloud API.

## Steps

1. Install Ollama for Windows from https://ollama.com/download
2. Open PowerShell and pull a lightweight local model (choose based on RAM):
   - **8 GB RAM**: `ollama pull llama3.2:3b`
   - **16 GB+ RAM**: `ollama pull qwen2.5:7b` or `ollama pull llama3.1:8b`
3. Verify Ollama is running on `http://127.0.0.1:11434`:
   ```powershell
   ollama list
   ```
4. In ORBIT, open **AI diagnostics** → click **Test** on **Ollama (Local AI)** → click **Use**.

If Ollama is later stopped or uninstalled, ORBIT continues starting and running all local Windows operations without interruption.
