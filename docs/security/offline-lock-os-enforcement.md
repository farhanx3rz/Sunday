# OFFLINE LOCK: Windows OS-Level Network Enforcement Architecture & Threat Model

## 1. Executive Summary

Sunday's **OFFLINE LOCK** guarantees network isolation when engaged. When active, Sunday Core and all processes managed by Sunday are prohibited from communicating outside the local machine. Only loopback traffic (`127.0.0.1`, `localhost`, `::1`) remains permissible for local IPC, local database connections (PostgreSQL/SQLite), and local AI model runners (Ollama / llama.cpp).

This document details the threat model, four-tier defense-in-depth architecture, empirical process-tree bypass audit findings, elevation requirements, failure modes, tamper detection, and verification evidence.

---

## 2. Threat Model & Process-Tree Egress Vectors

Sunday faces hostile execution contexts including:
- **Indirect Prompt Injections**: Malicious webpage content or documents attempting to force external HTTP callbacks (SSRF/canary tokens/data exfiltration).
- **Compromised Tools or Skills**: Rogue Python scripts or packages attempting raw socket exfiltration (TCP, UDP, ICMP).
- **DNS Exfiltration**: Subdomain tunneling (e.g. `exfil.<base64-data>.attacker.com`) via system DNS resolvers.
- **Child Processes / Subprocesses**: Unsanctioned network requests from spawned external binaries, Node runtimes, PowerShell scripts, or Chromium/browser instances.
- **WebSocket & Alternative Protocols**: Non-HTTP streaming protocols bypassing HTTP proxy controls.

### Empirical Egress Audit Matrix (Non-Elevated Session)

The following empirical results were recorded on the live system testing process-tree bypasses under non-elevated OFFLINE LOCK:

| Vector | Process / Runtime | Protocol | Result | Mechanism / Root Cause |
|---|---|---|---|---|
| In-Process HTTP | Python (Sunday Core) | TCP 80/443 | **BLOCKED** | `CentralizedNetworkPolicy` + `SocketInterceptor` |
| In-Process Raw Socket | Python (Sunday Core) | TCP any | **BLOCKED** | `SocketInterceptor.connect` raises `PermissionError` |
| In-Process UDP | Python (Sunday Core) | UDP any | **BLOCKED** | `SocketInterceptor.sendto` raises `PermissionError` |
| In-Process DNS | Python (Sunday Core) | UDP 53 | **BLOCKED** | `SocketInterceptor.getaddrinfo` raises `socket.gaierror` |
| In-Process WebSocket | Python (Sunday Core) | TCP | **BLOCKED** | Blocked at initial TCP handshake by `SocketInterceptor` |
| Subprocess HTTP | Python Child Subprocess | HTTP/HTTPS | **BLOCKED** | `HTTP_PROXY=http://127.0.0.1:9` causes proxy drop |
| Subprocess Raw Socket | Python Child Subprocess | TCP 80 | **BYPASS** | Child process does not inherit Python in-process monkey patches |
| Subprocess UDP | Python Child Subprocess | UDP 53 | **BYPASS** | Raw UDP datagrams ignore proxy environment variables |
| Subprocess DNS | Python Child Subprocess | UDP/TCP 53 | **BYPASS** | Windows DNS client resolver resolves hostnames directly |
| Subprocess HTTP | Node.js (`http.get`) | HTTP | **BYPASS** | Node.js core `http` module ignores `HTTP_PROXY` by default |
| Subprocess HTTP | PowerShell (`Invoke-WebRequest`) | HTTP | **BYPASS** | PowerShell/.NET ignores `HTTP_PROXY` without explicit `-Proxy` parameter |
| Subprocess Raw Socket | PowerShell (`TcpClient`) | TCP 80 | **BYPASS** | Direct .NET socket connection to external IP succeeds |
| Browser Subprocess | Brave/Chromium (`--proxy-server`) | HTTP/HTTPS | **BLOCKED** | Chromium CLI flag `--proxy-server=http://127.0.0.1:9` traps all browser traffic |

---

## 3. Defense-in-Depth Architecture (4 Tiers)

Sunday enforces network policy across four complementary layers:

```
┌─────────────────────────────────────────────────────────────────┐
│                     Application / Agent Loop                   │
│  CentralizedNetworkPolicy: validate_outbound_call()             │
│  ModelGateway: direct provider gating & privacy checks          │
├─────────────────────────────────────────────────────────────────┤
│                     Python Runtime Layer                        │
│  SocketInterceptor: hooks connect(), sendto(), getaddrinfo()    │
│  Blocks non-loopback egress inside the Python process           │
├─────────────────────────────────────────────────────────────────┤
│                     Child Process Layer                         │
│  get_isolated_subprocess_env(): HTTP_PROXY=http://127.0.0.1:9   │
│  Forces discard/blackhole port on spawned subprocesses          │
├─────────────────────────────────────────────────────────────────┤
│                     Windows OS Kernel / WFP                     │
│  Windows Defender Firewall (New-NetFirewallRule / netsh)        │
│  Outbound block scoped to Python & Sunday desktop binaries      │
└─────────────────────────────────────────────────────────────────┘
```

### Tier 1: Application-Level Policy (`CentralizedNetworkPolicy`)
- Centralized choke point in `backend/sunday/core/network_policy.py`.
- Evaluates destination URLs/hosts before any HTTP client or model adapter initiates an outbound request.
- Integrates with `SecurityStateStore` with fail-closed atomic persistence (`sunday_security_state.json`).
- If state is missing, unparseable, or corrupted, defaults to `LOCKED`.

### Tier 2: Low-Level Runtime Socket Interceptor (`SocketInterceptor`)
- Installed in `backend/sunday/core/windows_firewall.py`.
- Directly hooks low-level Python C socket calls:
  - `socket.socket.connect`: Blocks non-loopback TCP connection attempts, raising `PermissionError`.
  - `socket.socket.sendto`: Blocks non-loopback UDP datagrams, raising `PermissionError`.
  - `socket.getaddrinfo`: Rejects DNS name resolution for external domains with `socket.gaierror(-2)`.
- Validates all loopback targets (`127.0.0.0/8`, `localhost`, `::1`, `[::1]`) using `ipaddress.ip_address().is_loopback`.
- Works without Administrator elevation within the Sunday runtime.

### Tier 3: Child Process Environment Isolation (`get_isolated_subprocess_env`)
- Injects blackhole environment variables into any subprocess launched under OFFLINE LOCK:
  - `HTTP_PROXY=http://127.0.0.1:9` (RFC 863 Discard protocol port)
  - `HTTPS_PROXY=http://127.0.0.1:9`
  - `ALL_PROXY=http://127.0.0.1:9`
  - `NODE_TLS_REJECT_UNAUTHORIZED=1`
  - `SUNDAY_OFFLINE_LOCK=1`
- *Known Limitation*: Only effective for tools and runtimes that voluntarily inspect standard proxy environment variables. Does not block raw sockets, UDP, or runtimes like Node.js and PowerShell without explicit configuration.

### Tier 4: Windows Defender Firewall OS Enforcement (`WindowsFirewallManager`)
- Scoped to Sunday's specific executable paths (`python.exe`, desktop Tauri binary) to avoid disrupting unrelated host networking.
- Creates outbound block rules using PowerShell `New-NetFirewallRule` / `netsh advfirewall`.
- Primary rule name: `Sunday_Offline_Lock_Block_Egress`.
- Requires Administrator elevation.

---

## 4. Transparent Enforcement States

Sunday strictly distinguishes between desired mode and verified OS reality. It **never claims `ENFORCED`** unless the firewall rule is actively confirmed in the OS filtering engine.

```
                  ┌──────────────────────────────┐
                  │    OFFLINE LOCK Requested    │
                  └──────────────┬───────────────┘
                                 │
                 Is OS Windows & User Admin?
                                 │
                   ┌─────────────┴─────────────┐
                   ▼                           ▼
                  YES                          NO
                   │                           │
          Apply Firewall Rule                  ▼
                   │                  ┌─────────────────┐
       Verify Rule Active via netsh   │    DEGRADED     │
                   │                  │ (App + Sockets) │
         ┌─────────┴─────────┐        └─────────────────┘
         ▼                   ▼
      ACTIVE             INACTIVE
         │                   │
         ▼                   ▼
┌─────────────────┐ ┌─────────────────┐
│    ENFORCED     │ │     FAILED      │
│ (OS + Sockets)  │ │(Tamper/Disabled)│
└─────────────────┘ └─────────────────┘
```

### State Definitions

1. **`ENFORCED`**:
   - Outbound Windows Firewall rule verified present, enabled, direction=Outbound, action=Block.
   - Low-level socket interceptor active.
   - Application network policy active.

2. **`DEGRADED`**:
   - OFFLINE LOCK requested in non-elevated user session.
   - Application policy and `SocketInterceptor` actively block egress within Sunday's process.
   - System-level firewall rule is absent because process lacks elevation.
   - Explicitly surfaced in API: `enforcement_state: "DEGRADED"`, `enforcement_level: "DEGRADED_APP_LEVEL"`.

3. **`FAILED`**:
   - Elevated session where firewall rule was requested but cannot be applied or was tampered with (rule deleted or disabled).
   - Fails closed: runtime remains in locked state at application and socket layers.

4. **`UNLOCKED`**:
   - Normal operation mode with network permissions active.

---

## 5. Firewall Scoping & Preservation of Host Networking

### Preserving Unrelated Host Applications
Windows Firewall outbound rules generated by Sunday are strictly scoped by program path:
```powershell
New-NetFirewallRule -DisplayName "Sunday_Offline_Lock_Block_Egress" `
  -Direction Outbound `
  -Program "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" `
  -Action Block `
  -Profile Any
```
- Because `-Program` targets Sunday's specific executable, all other workstation processes (browsers, Discord, Steam, Spotify, developer tools) retain normal, uninhibited internet access.
- Global firewall blocking (`BlockAllInbound` / `BlockAllOutbound` on the profile) is explicitly rejected to avoid disrupting the operator's PC.

### The Executable-Scoping Limitation & Hybrid AppContainer Solution
Windows Defender Firewall matches rules against the executable launching the socket connection:
- If Sunday Core (running under `python.exe`) spawns a child process using a different binary (e.g. `node.exe`, `powershell.exe`, or `curl.exe`), the `python.exe` rule **does not cover the child binary**.
- To resolve this without requiring continuous administrator elevation or compromising operator workflow, Sunday implements a **Hybrid Security Architecture**:
  1. **Tier 1 (Trusted Core)**: Sunday Core is protected by executable-scoped Windows Firewall rules (elevated) and in-process `SocketInterceptor` (non-elevated).
  2. **Tier 2 (Untrusted Execution)**: Untrusted tools, external scripts, and child processes are launched inside Windows **AppContainer** sandboxes with **zero network capabilities**. Outbound TCP, UDP, and DNS connections from the sandbox fail at the OS kernel level (`WinError 10013 / WSAEACCES`).
  3. **Fail-Closed Security Guarantee**: If AppContainer containment cannot be established for an untrusted tool, execution is **REFUSED** (`UntrustedExecutionRefusedError`). Sunday never falls back to unsandboxed subprocess execution.
  4. **Dual-State Reporting**: The system reports separate status for trusted core (`trusted_enforcement_state`) and untrusted tools (`untrusted_enforcement_state`).

---

## 7. Dual-Tier Enforcement Reporting

Sunday distinguishes between Trusted (Core) and Untrusted (External Tools) execution layers:

| Tier | Component | Enforcement Mechanism | States | Behavior on Missing Isolation |
|---|---|---|---|---|
| **Tier 1: Trusted** | Sunday Core (`python.exe`, desktop binary) | Windows Defender Firewall + `SocketInterceptor` | `ENFORCED`, `DEGRADED`, `FAILED` | Degrades to in-process socket interception; logged |
| **Tier 2: Untrusted** | External scripts, tools, child processes | Windows AppContainer (zero network SID) | `ENFORCED`, `REFUSED`, `NOT_ACTIVE` | **Fail-Closed**: Raises `UntrustedExecutionRefusedError` |

### Known Environmental Bounds & Architectural Boundaries
1. **Node.js**: Node installed in `C:\Program Files\nodejs\` lacks the `ALL APPLICATION PACKAGES` (`S-1-15-2-1`) DACL grant by default, causing exit code `0xC0000142` under AppContainer. Documented as an **Installer Dependency** (Phase 1 MSI installer provisioning).
2. **Chromium**: Chromium/Chrome requires explicit sandbox package ACLs. Documented as an **Installer Dependency**.
3. **Loopback Isolation**: Windows AppContainers block loopback (`127.0.0.1`) by design. Sunday tool containment communicates via `stdin`/`stdout` IPC, not loopback HTTP, avoiding the need for elevated `CheckNetIsolation.exe` exemptions.


### Current Status
- Current session: Non-elevated (Standard Windows User).
- Status reported: **`DEGRADED`**.
- Sunday truthfully reports `DEGRADED` and does **not** falsely claim `ENFORCED`.

### Elevated Setup Commands
To enable full `ENFORCED` status with Windows Defender Firewall:

```powershell
# In an Administrator PowerShell terminal:
New-NetFirewallRule -DisplayName "Sunday_Offline_Lock_Block_Egress" `
  -Direction Outbound `
  -Program "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" `
  -Action Block `
  -Profile Any `
  -Description "Enforces Sunday OFFLINE LOCK OS-level network egress block"
```

To remove the rule:
```powershell
Remove-NetFirewallRule -DisplayName "Sunday_Offline_Lock_Block_Egress" -ErrorAction SilentlyContinue
```
