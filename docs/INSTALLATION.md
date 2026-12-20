# ORBIT — Installation & Client Guide

**ORBIT** (*Operation Theater AI v1.0.0*) is a local-first Windows desktop intelligence assistant.

## Quick Setup (One Time)

1. Build the production frontend, icon, and verify unit tests:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build-release.ps1
   ```
2. Install Desktop & Start Menu shortcuts (add `-RunOnStartup` to auto-start on Windows login):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install-orbit.ps1
   ```
3. Double-click **ORBIT** on your Desktop or Start Menu — **no terminals or manual servers required**.
   - ORBIT launches a local service bound to `127.0.0.1:8765`, auto-recovers on crash (up to 3 restarts), and opens in a standalone desktop window.
   - Logs are written to `backend\data\orbit.log`.

## Using ORBIT

- **One-click voice**: Click **Speak to ORBIT** once, speak naturally, and pause. ORBIT automatically detects speech end, transcribes locally via Faster-Whisper, and executes your request immediately.
- **Examples**:
  - *"Open Chrome"* / *"Open Arduino IDE"* / *"Open Notepad"* (resolved dynamically against your real installed Windows apps)
  - *"Open YouTube"* / *"Open GitHub"* / *"Search the web for internships"*
  - *"Find my latest resume"* → follow up with *"Open that"*
  - *"Open my downloads folder"*
  - *"Close it"* / *"Switch back"* / *"Stop"*
  - *"What is on my screen?"* (Gemini vision — read-only, zero clicks)
- **Applications Explorer**: Search, filter (`All`, `Windowed`, `Running`, `Launchable`, `Installed`), launch, switch, close, and inspect real Windows UI Automation elements.
- **Safety**: Destructive, financial, communication, and submission actions are classified **HIGH** risk and always require explicit approval. Use **Stop** (Emergency Stop) in the header at any time.
- **Privacy**: API keys live in Windows Credential Manager or `backend/.env` (never exposed to frontend). Screenshots are never persisted to disk. Clear saved preferences and workflow memory anytime under **Voice & privacy**.

## Uninstall

Run from Windows **Settings → Apps → Installed apps → ORBIT**, or execute:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall-orbit.ps1
```
