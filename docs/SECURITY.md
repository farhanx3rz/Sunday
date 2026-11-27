# Sunday Security Model

## 1. Network Exposure & Transport Security

- **Localhost-Only Default:** Sunday Core binds to `127.0.0.1:8000` by default (`--host 127.0.0.1`). It is **not** exposed on LAN (`0.0.0.0`) out of the box.
- **Mobile / Remote Access via TLS or Encrypted Tunnel:** Never expose plain `http://` over untrusted LAN/Wi-Fi networks because bearer tokens and passwords would travel in cleartext. Instead:
  1. Terminate HTTPS with [deploy/cloud/Caddyfile](../deploy/cloud/Caddyfile) in front of `127.0.0.1:8000`, **or**
  2. Connect over a WireGuard / Tailscale mesh VPN or SSH port-forward tunnel.
- **Offline Lock:** Engaging `OfflineLock` blocks cloud LLM routing and outbound browser/network egress at policy level (`CentralizedNetworkPolicy`) and Windows Firewall level (`Sunday_Offline_Lock_Block_Egress`).

## 2. Autonomy Modes & Prompt-Injection Defense

Sunday defaults to **Restricted** autonomy (`autonomy_mode="restricted"`), where sensitive file writes, command execution, and destructive actions pause for **SHA-256 hash-bound human approval** (`/tasks/{id}/approvals/{aid}/approve`).

Because **Full Autonomy** executes multi-step actions directly from chat, untrusted external text (web pages, downloaded archives, documents) is treated strictly as inert data (`is_authority=False`):

- **Web & Browser Sanitization (`backend/sunday/browser/verification.py`, `backend/sunday/research/extraction.py`):**
  - Hidden CSS/DOM/comment prompt injections (`display:none`, `visibility:hidden`, `opacity:0`, HTML comments) and imperative override strings are stripped and flagged in `untrusted_warnings` (`injection_detected=True`).
  - `sanitize_browser_evidence()` redacts leaked `document.cookie`, `Set-Cookie`, and API key/token patterns before evidence returns to Core.
  - `BrowserNetworkGuard` blocks SSRF (`169.254.169.254`, private CIDRs), DNS rebinding, and cross-origin secret-bearing redirects.
- **Document & Archive Guards (`backend/sunday/files/untrusted.py`):**
  - Enforces size bounds (`20 MiB`), ZIP bomb / compression ratio limits (`100:1`, `1024` entries), XML `DOCTYPE`/`ENTITY` rejection (XXE), `PathSafetyGuard` protected OS/SSH/credential path blocks, and `scan_untrusted_document_text()`.
