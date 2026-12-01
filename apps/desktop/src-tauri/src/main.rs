#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

// Sunday Tauri backend with secure credential storage and native process supervisor

use keyring::Entry;
use serde::{Deserialize, Serialize};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex as StdMutex};
use std::time::Duration;
use tauri::{command, Emitter, Manager, State};
use tokio::sync::Mutex;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const CREATE_NO_WINDOW: u32 = 0x08000000;
const SERVICE_NAME: &str = "sunday";
const TOKEN_KEY: &str = "api_token";
const TOKEN_NAME_KEY: &str = "token_name";
const BACKEND_URL_KEY: &str = "backend_url";

#[derive(Debug, Serialize, Deserialize, Clone)]
struct AuthConfig {
    token: String,
    token_name: String,
    backend_url: String,
}

#[derive(Debug, Serialize, Deserialize, Clone)]
struct BackendStatus {
    connected: bool,
    mode: Option<String>,
    offline_lock: Option<String>,
    tasks_total: Option<u32>,
    tasks_running: Option<u32>,
}

#[derive(Debug, Deserialize)]
struct DevicePairingResult {
    device_id: Option<String>,
    credential_epoch: Option<serde_json::Value>,
}

struct AppState {
    auth_config: Mutex<Option<AuthConfig>>,
    http_client: reqwest::Client,
    #[allow(dead_code)]
    child_pids: Arc<StdMutex<Vec<u32>>>,
    orb_close_rect: Arc<StdMutex<Option<(f64, f64, f64, f64)>>>,
    always_on: Arc<AtomicBool>,
    hold_to_talk: Arc<AtomicBool>,
    point_ring_gen: Arc<AtomicU64>,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            auth_config: Mutex::new(None),
            http_client: reqwest::Client::new(),
            child_pids: Arc::new(StdMutex::new(Vec::new())),
            orb_close_rect: Arc::new(StdMutex::new(None)),
            always_on: Arc::new(AtomicBool::new(true)),
            hold_to_talk: Arc::new(AtomicBool::new(false)),
            point_ring_gen: Arc::new(AtomicU64::new(0)),
        }
    }
}

fn get_credential_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, TOKEN_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

fn get_token_name_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, TOKEN_NAME_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

fn get_backend_url_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, BACKEND_URL_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

fn find_repo_root() -> PathBuf {
    if let Ok(mut dir) = std::env::current_exe() {
        dir.pop();
        for _ in 0..6 {
            if dir.join("backend").join("sunday").exists() {
                return dir;
            }
            if !dir.pop() {
                break;
            }
        }
    }
    if let Ok(mut cwd) = std::env::current_dir() {
        for _ in 0..6 {
            if cwd.join("backend").join("sunday").exists() {
                return cwd;
            }
            if !cwd.pop() {
                break;
            }
        }
    }
    PathBuf::from(r"C:\Users\Farhan\Desktop\Sunday")
}

fn is_port_open(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(350)).is_ok()
}

fn find_python_executable(repo_root: &Path) -> PathBuf {
    let appdata_py = PathBuf::from(r"C:\Users\Farhan\AppData\Local\Programs\Python\Python312\python.exe");
    if appdata_py.exists() {
        return appdata_py;
    }
    let local_venv = repo_root.join(".venv").join("Scripts").join("python.exe");
    if local_venv.exists() {
        return local_venv;
    }
    let backend_venv = repo_root.join("backend").join(".venv").join("Scripts").join("python.exe");
    if backend_venv.exists() {
        return backend_venv;
    }
    PathBuf::from("python")
}

fn log_supervisor(repo_root: &Path, msg: &str) {
    use std::io::Write;
    let log_path = repo_root.join("sunday_supervisor.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(log_path) {
        let _ = writeln!(f, "[Sunday] {}", msg);
    }
}

fn kill_child_pids(pids: &[u32]) {
    for &pid in pids {
        if pid > 0 {
            #[cfg(windows)]
            {
                let mut cmd = std::process::Command::new("taskkill");
                cmd.args(["/F", "/T", "/PID", &pid.to_string()]);
                cmd.creation_flags(CREATE_NO_WINDOW);
                let _ = cmd.output();
            }
            #[cfg(not(windows))]
            {
                let _ = std::process::Command::new("kill").args(["-9", &pid.to_string()]).output();
            }
        }
    }
}

fn find_ollama_executable() -> Option<PathBuf> {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        let p = PathBuf::from(local_app).join("Programs").join("Ollama").join("ollama.exe");
        if p.exists() {
            return Some(p);
        }
    }
    let fallback = PathBuf::from(r"C:\Users\Farhan\AppData\Local\Programs\Ollama\ollama.exe");
    if fallback.exists() {
        return Some(fallback);
    }
    #[cfg(windows)]
    {
        let mut where_cmd = std::process::Command::new("where");
        where_cmd.arg("ollama");
        where_cmd.creation_flags(CREATE_NO_WINDOW);
        if let Ok(out) = where_cmd.output() {
            if out.status.success() {
                if let Some(first) = String::from_utf8_lossy(&out.stdout).lines().next() {
                    let candidate = PathBuf::from(first.trim());
                    if candidate.exists() {
                        return Some(candidate);
                    }
                }
            }
        }
    }
    #[cfg(not(windows))]
    {
        let mut which_cmd = std::process::Command::new("which");
        which_cmd.arg("ollama");
        if let Ok(out) = which_cmd.output() {
            if out.status.success() {
                if let Some(first) = String::from_utf8_lossy(&out.stdout).lines().next() {
                    let candidate = PathBuf::from(first.trim());
                    if candidate.exists() {
                        return Some(candidate);
                    }
                }
            }
        }
    }
    None
}

fn ensure_ollama_running(repo_root: &Path) {
    if is_port_open(11434) {
        log_supervisor(repo_root, "Ollama is already running on port 11434.");
        return;
    }
    let Some(ollama_exe) = find_ollama_executable() else {
        log_supervisor(repo_root, "Ollama executable not found; skipping local runtime auto-start.");
        return;
    };
    log_supervisor(repo_root, &format!("Starting Ollama daemon: {}", ollama_exe.display()));
    let mut cmd = std::process::Command::new(&ollama_exe);
    cmd.arg("serve");
    cmd.env("OLLAMA_HOST", "127.0.0.1:11434");
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    match cmd.spawn() {
        Ok(mut child) => {
            for _ in 0..16 {
                if is_port_open(11434) {
                    log_supervisor(repo_root, "Ollama daemon is listening on port 11434.");
                    return;
                }
                if let Ok(Some(status)) = child.try_wait() {
                    log_supervisor(repo_root, &format!("Ollama daemon exited early with status: {}", status));
                    return;
                }
                std::thread::sleep(Duration::from_millis(250));
            }
            log_supervisor(repo_root, "Timed out waiting 4s for Ollama daemon on port 11434.");
        }
        Err(e) => {
            log_supervisor(repo_root, &format!("Failed to spawn Ollama daemon: {}", e));
        }
    }
}

fn ensure_prism_llama_running(repo_root: &Path) {
    if is_port_open(11435) {
        log_supervisor(repo_root, "PrismML llama-server is already running on port 11435.");
        return;
    }
    let Ok(user_profile) = std::env::var("USERPROFILE") else {
        return;
    };
    let prism_exe = PathBuf::from(&user_profile)
        .join(".sunday")
        .join("runtimes")
        .join("prism-llamacpp")
        .join("llama-server.exe");
    let bonsai_blob = PathBuf::from(&user_profile)
        .join(".ollama")
        .join("models")
        .join("blobs")
        .join("sha256-103a11c94324029d8bae3f8152f30bba414730064cfb77438f8589db72e1aa85");
    if !prism_exe.exists() || !bonsai_blob.exists() {
        return;
    }
    log_supervisor(repo_root, &format!("Starting PrismML llama-server for Bonsai 2.5 (27B): {}", prism_exe.display()));
    let mut cmd = std::process::Command::new(&prism_exe);
    cmd.args([
        "-m",
        &bonsai_blob.to_string_lossy(),
        "--alias",
        "bonsai-2.5-27b",
        "--host",
        "127.0.0.1",
        "--port",
        "11435",
        "--jinja",
        "-ngl",
        "99",
        "-c",
        "4096",
    ]);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    match cmd.spawn() {
        Ok(_) => log_supervisor(repo_root, "Spawned PrismML llama-server on port 11435."),
        Err(e) => log_supervisor(repo_root, &format!("Failed to spawn PrismML llama-server: {}", e)),
    }
}

fn spawn_background_services(repo_root: &Path, pids_container: Arc<StdMutex<Vec<u32>>>) {
    ensure_ollama_running(repo_root);
    ensure_prism_llama_running(repo_root);
    let py = find_python_executable(repo_root);
    log_supervisor(repo_root, &format!("Detected Python: {}", py.display()));

    let postgres_available = is_port_open(15432);
    let db_url = if postgres_available {
        "postgresql+asyncpg://sunday:sunday@127.0.0.1:15432/sunday".to_string()
    } else {
        let db_path = repo_root.join("sunday.db").display().to_string().replace('\\', "/");
        format!("sqlite+aiosqlite:///{}", db_path)
    };

    if !is_port_open(8000) {
        log_supervisor(repo_root, &format!("Starting background backend with DB: {}", db_url));

        let mut backend_cmd = std::process::Command::new(&py);
        backend_cmd.args(["-m", "uvicorn", "sunday.api.app:app", "--host", "0.0.0.0", "--port", "8000"]);
        backend_cmd.current_dir(repo_root);
        backend_cmd.env(
            "PYTHONPATH",
            format!(
                "{};{}",
                repo_root.join("backend").display(),
                repo_root.join("apps").join("pc-worker").display()
            ),
        );
        backend_cmd.env("PYTHONUNBUFFERED", "1");
        backend_cmd.env("SUNDAY_DATABASE_URL", &db_url);
        backend_cmd.env("SUNDAY_TASK_STORE", "sql");
        backend_cmd.env("SUNDAY_SECURITY_STATE_FILE", repo_root.join("sunday_security_state.json"));
        backend_cmd.env("SUNDAY_ROUTING_STATE_FILE", repo_root.join("sunday_routing_state.json"));
        backend_cmd.env("SUNDAY_RESTRICTED_ROOTS", repo_root);

        let log_out = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(repo_root.join("sunday_backend.log"));
        let log_err = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(repo_root.join("sunday_backend.log"));
        if let (Ok(out), Ok(err)) = (log_out, log_err) {
            backend_cmd.stdout(out);
            backend_cmd.stderr(err);
        }

        #[cfg(windows)]
        backend_cmd.creation_flags(CREATE_NO_WINDOW);

        match backend_cmd.spawn() {
            Ok(mut child) => {
                let pid = child.id();
                log_supervisor(repo_root, &format!("Spawned background backend (PID: {})", pid));
                if let Ok(mut list) = pids_container.lock() {
                    list.push(pid);
                }
                // Wait up to 15s for port 8000 to open, stopping early if the child exits.
                let mut attempts = 0;
                while !is_port_open(8000) && attempts < 60 {
                    if let Ok(Some(status)) = child.try_wait() {
                        log_supervisor(repo_root, &format!("Backend exited prematurely with status: {}", status));
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(250));
                    attempts += 1;
                }
                if is_port_open(8000) {
                    log_supervisor(repo_root, &format!("Backend is listening on port 8000 (ready after {}ms).", attempts * 250));
                } else {
                    log_supervisor(repo_root, "Timed out waiting 15s for backend to listen on port 8000.");
                }
            }
            Err(e) => {
                log_supervisor(repo_root, &format!("Failed to spawn backend process: {}", e));
                return;
            }
        }
    } else {
        log_supervisor(repo_root, "Backend is already running on port 8000.");
    }

    // Prepare and launch PC Worker
    let mut pairing_cmd = std::process::Command::new(&py);
    pairing_cmd.args(["-m", "sunday.devices.pairing_helper", "--json"]);
    pairing_cmd.current_dir(repo_root);
    pairing_cmd.env(
        "PYTHONPATH",
        format!(
            "{};{}",
            repo_root.join("backend").display(),
            repo_root.join("apps").join("pc-worker").display()
        ),
    );
    pairing_cmd.env("SUNDAY_DATABASE_URL", &db_url);

    #[cfg(windows)]
    pairing_cmd.creation_flags(CREATE_NO_WINDOW);

    let mut device_id = String::new();
    let mut credential_epoch = "1".to_string();

    if let Ok(output) = pairing_cmd.output() {
        if let Ok(raw_json) = String::from_utf8(output.stdout) {
            if let Ok(parsed) = serde_json::from_str::<DevicePairingResult>(&raw_json) {
                if let Some(id) = parsed.device_id {
                    device_id = id;
                }
                if let Some(epoch_val) = parsed.credential_epoch {
                    credential_epoch = epoch_val.to_string().trim_matches('"').to_string();
                }
            }
        }
    }

    if device_id.is_empty() {
        log_supervisor(repo_root, "Device pairing helper did not return device_id; worker launch skipped.");
        return;
    }

    log_supervisor(repo_root, &format!("Pairing successful: device_id={}, epoch={}", device_id, credential_epoch));

    // Ensure the Cloud PC Worker scheduled task is running so phone/remote always sees this PC online.
    #[cfg(windows)]
    {
        let mut cloud_task = std::process::Command::new("schtasks");
        cloud_task.args(["/Run", "/TN", "SundayCloudPCWorker"]);
        cloud_task.creation_flags(CREATE_NO_WINDOW);
        if let Ok(out) = cloud_task.output() {
            if out.status.success() {
                log_supervisor(repo_root, "Triggered SundayCloudPCWorker scheduled task; skipping local worker spawn.");
                return;
            }
        }
    }

    #[cfg(windows)]
    {
        let mut check_cmd = std::process::Command::new("tasklist");
        check_cmd.args(["/FI", "IMAGENAME eq sunday-pc-worker.exe", "/NH"]);
        check_cmd.creation_flags(CREATE_NO_WINDOW);
        if let Ok(out) = check_cmd.output() {
            let txt = String::from_utf8_lossy(&out.stdout);
            if txt.to_lowercase().contains("sunday-pc-worker.exe") {
                log_supervisor(repo_root, "PC Worker already running; skipping duplicate spawn.");
                return;
            }
        }
    }

    let user_profile = std::env::var("USERPROFILE").unwrap_or_else(|_| r"C:\Users\Farhan".to_string());
    let approved_roots = format!("{};{}", repo_root.display(), user_profile);

    let worker_exe = repo_root.join("apps").join("pc-worker").join("dist").join("sunday-pc-worker.exe");
    let mut worker_cmd = if worker_exe.exists() {
        let mut c = std::process::Command::new(worker_exe);
        c.current_dir(repo_root.join("apps").join("pc-worker"));
        c
    } else {
        let mut c = std::process::Command::new(&py);
        c.args(["-m", "sunday_worker.main"]);
        c.current_dir(repo_root.join("apps").join("pc-worker"));
        c.env(
            "PYTHONPATH",
            format!(
                "{};{}",
                repo_root.join("backend").display(),
                repo_root.join("apps").join("pc-worker").display()
            ),
        );
        c
    };

    worker_cmd.env("SUNDAY_DATABASE_URL", &db_url);
    worker_cmd.env("SUNDAY_WORKER_CLOUD_URL", "ws://127.0.0.1:8000/devices/connect");
    worker_cmd.env("SUNDAY_WORKER_DEVICE_ID", &device_id);
    worker_cmd.env("SUNDAY_WORKER_CREDENTIAL_EPOCH", &credential_epoch);
    worker_cmd.env("SUNDAY_WORKER_APPROVED_ROOTS", &approved_roots);
    worker_cmd.env("SUNDAY_OFFLINE_LOCK", "unlocked");
    worker_cmd.env("SUNDAY_BROWSER_HEADLESS", "0");

    let w_out = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(repo_root.join("sunday_worker.log"));
    let w_err = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(repo_root.join("sunday_worker.log"));
    if let (Ok(out), Ok(err)) = (w_out, w_err) {
        worker_cmd.stdout(out);
        worker_cmd.stderr(err);
    }

    #[cfg(windows)]
    worker_cmd.creation_flags(CREATE_NO_WINDOW);

    match worker_cmd.spawn() {
        Ok(child) => {
            let pid = child.id();
            log_supervisor(repo_root, &format!("Spawned background PC worker (PID: {})", pid));
            if let Ok(mut list) = pids_container.lock() {
                list.push(pid);
            }
        }
        Err(e) => {
            log_supervisor(repo_root, &format!("Failed to spawn PC worker process: {}", e));
        }
    }
}

fn desktop_auth_file() -> Option<PathBuf> {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .ok()?;
    Some(PathBuf::from(home).join(".sunday").join("desktop_auth.json"))
}

fn wake_config_file() -> Option<PathBuf> {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .ok()?;
    Some(PathBuf::from(home).join(".sunday").join("wake_config.json"))
}

fn load_always_on_enabled() -> bool {
    let Some(path) = wake_config_file() else {
        return true;
    };
    let Ok(raw) = std::fs::read_to_string(path) else {
        return true;
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return true;
    };
    if let Some(b) = val.get("always_on").and_then(|v| v.as_bool()) {
        return b;
    }
    if let Some(b) = val.get("enabled").and_then(|v| v.as_bool()) {
        return b;
    }
    true
}

fn load_hold_to_talk_enabled() -> bool {
    let Some(path) = wake_config_file() else {
        return false;
    };
    let Ok(raw) = std::fs::read_to_string(path) else {
        return false;
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return false;
    };
    val.get("hold_to_talk").and_then(|v| v.as_bool()).unwrap_or(false)
}

fn clear_desktop_auth_fallback() {
    if let Some(path) = desktop_auth_file() {
        let _ = std::fs::remove_file(path);
    }
}

#[command]
async fn get_stored_token(state: State<'_, AppState>) -> Result<Option<String>, String> {
    let config = state.auth_config.lock().await;
    if let Some(ref c) = *config {
        if !c.token.trim().is_empty() {
            return Ok(Some(c.token.clone()));
        }
    }
    Ok(None)
}

#[command]
async fn store_token(state: State<'_, AppState>, token: String, token_name: String) -> Result<(), String> {
    // Keep the desktop token strictly in-memory for this process session so a restart always requires password unlock.
    clear_desktop_auth_fallback();
    if let Ok(entry) = get_credential_entry() {
        let _ = entry.delete_credential();
    }
    if let Ok(name_entry) = get_token_name_entry() {
        let _ = name_entry.delete_credential();
    }

    let mut config = state.auth_config.lock().await;
    if let Some(ref mut c) = *config {
        c.token = token;
        c.token_name = token_name;
    } else {
        *config = Some(AuthConfig {
            token,
            token_name,
            backend_url: "https://34.131.89.215.sslip.io".to_string(),
        });
    }
    Ok(())
}

#[command]
async fn clear_token(state: State<'_, AppState>) -> Result<(), String> {
    if let Ok(entry) = get_credential_entry() {
        let _ = entry.delete_credential();
    }
    if let Ok(name_entry) = get_token_name_entry() {
        let _ = name_entry.delete_credential();
    }
    clear_desktop_auth_fallback();

    let mut config = state.auth_config.lock().await;
    if let Some(ref mut c) = *config {
        c.token.clear();
        c.token_name.clear();
    } else {
        *config = None;
    }
    Ok(())
}

#[command]
async fn get_backend_url(state: State<'_, AppState>) -> Result<String, String> {
    let config = state.auth_config.lock().await;
    Ok(config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "https://34.131.89.215.sslip.io".to_string()))
}

#[command]
async fn set_backend_url(state: State<'_, AppState>, url: String) -> Result<(), String> {
    let entry = get_backend_url_entry()?;
    entry.set_password(&url).map_err(|e| format!("Failed to store backend URL: {}", e))?;

    let mut config = state.auth_config.lock().await;
    if let Some(ref mut c) = *config {
        c.backend_url = url;
    } else {
        *config = Some(AuthConfig {
            token: String::new(),
            token_name: String::new(),
            backend_url: url,
        });
    }
    Ok(())
}

#[command]
async fn check_backend_health(state: State<'_, AppState>) -> Result<BackendStatus, String> {
    let config = state.auth_config.lock().await;
    let backend_url = config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let token = config.as_ref().map(|c| c.token.clone());

    let client = &state.http_client;
    let url = format!("{}/health", backend_url);

    let mut request = client.get(&url);
    if let Some(t) = token {
        request = request.header("Authorization", format!("Bearer {}", t));
    }

    match request.send().await {
        Ok(response) => {
            if response.status().is_success() {
                Ok(BackendStatus {
                    connected: true,
                    mode: None,
                    offline_lock: None,
                    tasks_total: None,
                    tasks_running: None,
                })
            } else {
                Ok(BackendStatus {
                    connected: false,
                    mode: None,
                    offline_lock: None,
                    tasks_total: None,
                    tasks_running: None,
                })
            }
        }
        Err(_) => Ok(BackendStatus {
            connected: false,
            mode: None,
            offline_lock: None,
            tasks_total: None,
            tasks_running: None,
        }),
    }
}

#[command]
async fn get_system_status(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
    let config = state.auth_config.lock().await;
    let backend_url = config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let token = config.as_ref().map(|c| c.token.clone());

    let client = &state.http_client;
    let url = format!("{}/system/status", backend_url);

    let mut request = client.get(&url);
    if let Some(t) = token {
        request = request.header("Authorization", format!("Bearer {}", t));
    }

    match request.send().await {
        Ok(response) => {
            if response.status().is_success() {
                let data: serde_json::Value = response.json().await.map_err(|e| format!("Failed to parse response: {}", e))?;
                Ok(data)
            } else if response.status().as_u16() == 401 {
                Err("Unauthorized: Invalid or expired token".to_string())
            } else {
                Err(format!("Backend error: {}", response.status()))
            }
        }
        Err(e) => Err(format!("Failed to connect to backend: {}", e)),
    }
}

#[command]
async fn create_task(state: State<'_, AppState>, user_request: String, task_type: String) -> Result<serde_json::Value, String> {
    let config = state.auth_config.lock().await;
    let backend_url = config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let token = config.as_ref().map(|c| c.token.clone());

    let client = &state.http_client;
    let url = format!("{}/tasks", backend_url);

    let mut request = client.post(&url).json(&serde_json::json!({
        "user_request": user_request,
        "task_type": task_type,
        "auto_execute": true
    }));
    if let Some(t) = token {
        request = request.header("Authorization", format!("Bearer {}", t));
    }

    match request.send().await {
        Ok(response) => {
            if response.status().is_success() {
                let data: serde_json::Value = response.json().await.map_err(|e| format!("Failed to parse response: {}", e))?;
                Ok(data)
            } else if response.status().as_u16() == 401 {
                Err("Unauthorized: Invalid or expired token".to_string())
            } else {
                let err_text = response.text().await.unwrap_or_default();
                Err(format!("Failed to create task: {}", err_text))
            }
        }
        Err(e) => Err(format!("Failed to connect to backend: {}", e)),
    }
}

#[command]
async fn list_tasks(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
    let config = state.auth_config.lock().await;
    let backend_url = config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let token = config.as_ref().map(|c| c.token.clone());

    let client = &state.http_client;
    let url = format!("{}/tasks", backend_url);

    let mut request = client.get(&url);
    if let Some(t) = token {
        request = request.header("Authorization", format!("Bearer {}", t));
    }

    match request.send().await {
        Ok(response) => {
            if response.status().is_success() {
                let data: serde_json::Value = response.json().await.map_err(|e| format!("Failed to parse response: {}", e))?;
                Ok(data)
            } else if response.status().as_u16() == 401 {
                Err("Unauthorized: Invalid or expired token".to_string())
            } else {
                Err(format!("Backend error: {}", response.status()))
            }
        }
        Err(e) => Err(format!("Failed to connect to backend: {}", e)),
    }
}

#[command]
async fn cancel_task(state: State<'_, AppState>, task_id: String) -> Result<serde_json::Value, String> {
    let config = state.auth_config.lock().await;
    let backend_url = config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string());
    let token = config.as_ref().map(|c| c.token.clone());

    let client = &state.http_client;
    let url = format!("{}/tasks/{}/cancel", backend_url, task_id);

    let mut request = client.post(&url);
    if let Some(t) = token {
        request = request.header("Authorization", format!("Bearer {}", t));
    }

    match request.send().await {
        Ok(response) => {
            if response.status().is_success() {
                let data: serde_json::Value = response.json().await.map_err(|e| format!("Failed to parse response: {}", e))?;
                Ok(data)
            } else if response.status().as_u16() == 401 {
                Err("Unauthorized: Invalid or expired token".to_string())
            } else {
                Err(format!("Backend error: {}", response.status()))
            }
        }
        Err(e) => Err(format!("Failed to connect to backend: {}", e)),
    }
}

async fn reset_startup_auth_and_load_url(state: &AppState) -> Result<(), String> {
    clear_desktop_auth_fallback();
    if let Ok(entry) = get_credential_entry() {
        let _ = entry.delete_credential();
    }
    if let Ok(name_entry) = get_token_name_entry() {
        let _ = name_entry.delete_credential();
    }
    if let Some(backend_url) = get_backend_url_entry().ok().and_then(|e| e.get_password().ok()) {
        if !backend_url.trim().is_empty() {
            let mut config = state.auth_config.lock().await;
            *config = Some(AuthConfig {
                token: String::new(),
                token_name: String::new(),
                backend_url,
            });
        }
    }
    Ok(())
}

fn ensure_windows_autostart(enabled: bool) -> Result<bool, String> {
    #[cfg(windows)]
    {
        if enabled {
            let exe = std::env::current_exe().map_err(|e| format!("Failed to locate exe: {}", e))?;
            let value = format!("\"{}\" --background", exe.display());
            let mut cmd = std::process::Command::new("reg");
            cmd.args([
                "add",
                r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                "/v",
                "Sunday",
                "/t",
                "REG_SZ",
                "/d",
                &value,
                "/f",
            ]);
            cmd.creation_flags(CREATE_NO_WINDOW);
            let status = cmd.status().map_err(|e| format!("Failed to register Windows startup: {}", e))?;
            Ok(status.success())
        } else {
            let mut cmd = std::process::Command::new("reg");
            cmd.args([
                "delete",
                r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                "/v",
                "Sunday",
                "/f",
            ]);
            cmd.creation_flags(CREATE_NO_WINDOW);
            let _ = cmd.status();
            Ok(false)
        }
    }
    #[cfg(not(windows))]
    {
        let _ = enabled;
        Ok(false)
    }
}

#[command]
async fn set_windows_autostart(enabled: bool) -> Result<bool, String> {
    ensure_windows_autostart(enabled)
}

#[command]
async fn set_always_on_mode(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<bool, String> {
    state.always_on.store(enabled, Ordering::Relaxed);
    let _ = ensure_windows_autostart(enabled);
    if !enabled {
        hide_orb_window_inner(&app);
    }
    let _ = app.emit("sunday:always-on-changed", serde_json::json!({ "enabled": enabled }));
    Ok(enabled)
}

#[command]
async fn set_hold_to_talk(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<bool, String> {
    state.hold_to_talk.store(enabled, Ordering::Relaxed);
    let _ = app.emit("sunday:hold-to-talk-changed", serde_json::json!({ "enabled": enabled }));
    Ok(enabled)
}

#[command]
async fn show_point_ring(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    x: i32,
    y: i32,
    label: Option<String>,
) -> Result<(), String> {
    let gen = state.point_ring_gen.fetch_add(1, Ordering::SeqCst) + 1;
    if let Some(win) = app.get_webview_window("ring") {
        exclude_orb_from_capture(&win);
        let (rw, rh) = win
            .outer_size()
            .map(|s| (s.width as i32, s.height as i32))
            .unwrap_or((110, 110));
        let _ = win.set_position(tauri::Position::Physical(tauri::PhysicalPosition::new(
            x - rw / 2,
            y - rh / 2,
        )));
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.set_focusable(false);
        let _ = win.set_always_on_top(true);
        let _ = win.show();
        let _ = app.emit(
            "sunday:point-ring",
            serde_json::json!({ "x": x, "y": y, "label": label.unwrap_or_default() }),
        );
        let ring_app = app.clone();
        let ring_gen = state.point_ring_gen.clone();
        tauri::async_runtime::spawn(async move {
            tokio::time::sleep(Duration::from_millis(3200)).await;
            if ring_gen.load(Ordering::SeqCst) == gen {
                if let Some(w) = ring_app.get_webview_window("ring") {
                    let _ = w.hide();
                }
            }
        });
    }
    Ok(())
}

#[cfg(windows)]
mod win_hotkey {
    use std::ffi::c_void;

    #[repr(C)]
    pub struct Msg {
        pub hwnd: *mut c_void,
        pub message: u32,
        pub wparam: usize,
        pub lparam: isize,
        pub time: u32,
        pub pt_x: i32,
        pub pt_y: i32,
    }

    #[repr(C)]
    pub struct Point {
        pub x: i32,
        pub y: i32,
    }

    #[link(name = "user32")]
    extern "system" {
        pub fn RegisterHotKey(hwnd: *mut c_void, id: i32, fs_modifiers: u32, vk: u32) -> i32;
        pub fn GetMessageW(lp_msg: *mut Msg, hwnd: *mut c_void, w_msg_filter_min: u32, w_msg_filter_max: u32) -> i32;
        pub fn FindWindowW(lp_class_name: *const u16, lp_window_name: *const u16) -> *mut c_void;
        pub fn ShowWindow(hwnd: *mut c_void, n_cmd_show: i32) -> i32;
        pub fn SetForegroundWindow(hwnd: *mut c_void) -> i32;
        pub fn GetCursorPos(lp_point: *mut Point) -> i32;
        pub fn GetAsyncKeyState(v_key: i32) -> i16;
        pub fn SetWindowDisplayAffinity(hwnd: *mut c_void, dw_affinity: u32) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        pub fn CreateMutexW(lp_mutex_attributes: *mut c_void, b_initial_owner: i32, lp_name: *const u16) -> *mut c_void;
        pub fn GetLastError() -> u32;
    }

    pub const MOD_ALT: u32 = 0x0001;
    pub const MOD_NOREPEAT: u32 = 0x4000;
    pub const VK_MENU: i32 = 0x12;
    pub const VK_S: u32 = 0x53;
    pub const VK_LBUTTON: i32 = 0x01;
    pub const WM_HOTKEY: u32 = 0x0312;
    pub const WDA_EXCLUDEFROMCAPTURE: u32 = 0x11;
}

fn exclude_orb_from_capture(win: &tauri::WebviewWindow) {
    #[cfg(windows)]
    {
        if let Ok(hwnd) = win.hwnd() {
            unsafe {
                win_hotkey::SetWindowDisplayAffinity(hwnd.0, win_hotkey::WDA_EXCLUDEFROMCAPTURE);
            }
        }
    }
    #[cfg(not(windows))]
    {
        let _ = win;
    }
}

fn bring_main_window_to_front(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_always_on_top(true);
        let _ = win.set_focus();
        let _ = win.set_always_on_top(false);
    }
}

fn show_orb_window_inner(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("orb") {
        exclude_orb_from_capture(&win);
        if let Ok(Some(mon)) = win.primary_monitor() {
            let pos = mon.position();
            let size = mon.size();
            let scale = mon.scale_factor();
            let (ow, oh) = win
                .outer_size()
                .map(|s| (s.width as i32, s.height as i32))
                .unwrap_or(((400.0 * scale) as i32, (150.0 * scale) as i32));
            let margin_x = (20.0 * scale) as i32;
            let margin_y = (64.0 * scale) as i32;
            let x = pos.x + size.width as i32 - ow - margin_x;
            let y = pos.y + size.height as i32 - oh - margin_y;
            let _ = win.set_position(tauri::Position::Physical(tauri::PhysicalPosition::new(x, y)));
        }
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.set_focusable(false);
        let _ = win.set_always_on_top(true);
        let _ = win.show();
    }
}

fn hide_orb_window_inner(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("orb") {
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.hide();
    }
}

#[command]
async fn show_main_window(app: tauri::AppHandle) -> Result<(), String> {
    bring_main_window_to_front(&app);
    Ok(())
}

#[command]
async fn hide_main_window(app: tauri::AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.hide();
    }
    Ok(())
}

#[command]
async fn show_orb_window(app: tauri::AppHandle) -> Result<(), String> {
    show_orb_window_inner(&app);
    Ok(())
}

#[command]
async fn hide_orb_window(app: tauri::AppHandle) -> Result<(), String> {
    hide_orb_window_inner(&app);
    Ok(())
}

#[command]
async fn set_orb_close_rect(
    state: State<'_, AppState>,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    if let Ok(mut guard) = state.orb_close_rect.lock() {
        *guard = Some((x, y, width, height));
    }
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(windows)]
    {
        let mutex_name: Vec<u16> = "Local\\SundayDesktopSingleInstance\0".encode_utf16().collect();
        unsafe {
            let h_mutex = win_hotkey::CreateMutexW(std::ptr::null_mut(), 1, mutex_name.as_ptr());
            if !h_mutex.is_null() && win_hotkey::GetLastError() == 183 {
                if !std::env::args().any(|a| a == "--background" || a == "--minimized") {
                    let title: Vec<u16> = "Sunday\0".encode_utf16().collect();
                    let existing = win_hotkey::FindWindowW(std::ptr::null(), title.as_ptr());
                    if !existing.is_null() {
                        win_hotkey::ShowWindow(existing, 9);
                        win_hotkey::SetForegroundWindow(existing);
                    }
                }
                return;
            }
            let _ = h_mutex;
        }
    }

    let repo_root = find_repo_root();
    let child_pids: Arc<StdMutex<Vec<u32>>> = Arc::new(StdMutex::new(Vec::new()));
    let orb_close_rect: Arc<StdMutex<Option<(f64, f64, f64, f64)>>> = Arc::new(StdMutex::new(None));
    let always_on_initial = load_always_on_enabled();
    let always_on_flag = Arc::new(AtomicBool::new(always_on_initial));
    let hold_to_talk_initial = load_hold_to_talk_enabled();
    let hold_to_talk_flag = Arc::new(AtomicBool::new(hold_to_talk_initial));
    let supervisor_pids = child_pids.clone();

    let supervisor_root = repo_root.clone();
    // Start background services in supervisor thread
    std::thread::spawn(move || {
        spawn_background_services(&supervisor_root, supervisor_pids);
    });

    let close_pids = child_pids.clone();
    let hit_test_rect = orb_close_rect.clone();
    let always_on_hotkey = always_on_flag.clone();
    let always_on_poll = always_on_flag.clone();
    let hold_to_talk_hotkey = hold_to_talk_flag.clone();
    let hold_to_talk_poll = hold_to_talk_flag.clone();

    let res = tauri::Builder::default()
        .plugin(tauri_plugin_store::Builder::new().build())
        .manage(AppState {
            auth_config: Mutex::new(None),
            http_client: reqwest::Client::new(),
            child_pids: child_pids.clone(),
            orb_close_rect,
            always_on: always_on_flag.clone(),
            hold_to_talk: hold_to_talk_flag.clone(),
            point_ring_gen: Arc::new(AtomicU64::new(0)),
        })
        .setup(move |app| {
            let _ = ensure_windows_autostart(always_on_initial);
            let start_in_background = std::env::args().any(|a| a == "--background" || a == "--minimized");
            if start_in_background {
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.hide();
                }
            }
            if let Some(orb_win) = app.get_webview_window("orb") {
                exclude_orb_from_capture(&orb_win);
                let _ = orb_win.set_ignore_cursor_events(true);
                let _ = orb_win.set_focusable(false);
                let _ = orb_win.hide();
            }
            if let Some(ring_win) = app.get_webview_window("ring") {
                exclude_orb_from_capture(&ring_win);
                let _ = ring_win.set_ignore_cursor_events(true);
                let _ = ring_win.set_focusable(false);
                let _ = ring_win.hide();
            }

            #[cfg(windows)]
            {
                let hotkey_handle = app.handle().clone();
                let always_on_hk = always_on_hotkey.clone();
                let hold_to_talk_hk = hold_to_talk_hotkey.clone();
                std::thread::spawn(move || {
                    unsafe {
                        let registered = win_hotkey::RegisterHotKey(
                            std::ptr::null_mut(),
                            1,
                            win_hotkey::MOD_ALT | win_hotkey::MOD_NOREPEAT,
                            win_hotkey::VK_S,
                        );
                        if registered != 0 {
                            let mut msg: win_hotkey::Msg = std::mem::zeroed();
                            while win_hotkey::GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                                if msg.message == win_hotkey::WM_HOTKEY && msg.wparam == 1 {
                                    if !always_on_hk.load(Ordering::Relaxed) {
                                        continue;
                                    }
                                    if hold_to_talk_hk.load(Ordering::Relaxed) {
                                        let h = hotkey_handle.clone();
                                        let _ = hotkey_handle.run_on_main_thread(move || {
                                            show_orb_window_inner(&h);
                                            let _ = h.emit(
                                                "sunday:ptt-start",
                                                serde_json::json!({ "source": "global_hotkey" }),
                                            );
                                        });
                                        let h_async = hotkey_handle.clone();
                                        tauri::async_runtime::spawn(async move {
                                            let http = reqwest::Client::builder()
                                                .timeout(Duration::from_secs(2))
                                                .build()
                                                .unwrap_or_else(|_| reqwest::Client::new());
                                            let _ = http
                                                .post("http://127.0.0.1:8000/voice/ptt")
                                                .json(&serde_json::json!({ "action": "start" }))
                                                .send()
                                                .await;
                                            for _ in 0..3000 {
                                                tokio::time::sleep(Duration::from_millis(20)).await;
                                                let s_down = (win_hotkey::GetAsyncKeyState(win_hotkey::VK_S as i32) as u16 & 0x8000) != 0;
                                                let alt_down = (win_hotkey::GetAsyncKeyState(win_hotkey::VK_MENU) as u16 & 0x8000) != 0;
                                                if !s_down || !alt_down {
                                                    break;
                                                }
                                            }
                                            let _ = http
                                                .post("http://127.0.0.1:8000/voice/ptt")
                                                .json(&serde_json::json!({ "action": "stop" }))
                                                .send()
                                                .await;
                                            let h_done = h_async.clone();
                                            let _ = h_async.run_on_main_thread(move || {
                                                let _ = h_done.emit(
                                                    "sunday:ptt-stop",
                                                    serde_json::json!({ "source": "global_hotkey" }),
                                                );
                                            });
                                        });
                                    } else {
                                        let h = hotkey_handle.clone();
                                        let _ = hotkey_handle.run_on_main_thread(move || {
                                            show_orb_window_inner(&h);
                                            let _ = h.emit(
                                                "sunday:wake-toggle",
                                                serde_json::json!({ "source": "global_hotkey" }),
                                            );
                                        });
                                    }
                                }
                            }
                        }
                    }
                });
            }

            let wake_handle = app.handle().clone();
            let always_on_p = always_on_poll.clone();
            let hold_to_talk_p = hold_to_talk_poll.clone();
            tauri::async_runtime::spawn(async move {
                let client = reqwest::Client::builder()
                    .timeout(Duration::from_secs(2))
                    .build()
                    .unwrap_or_else(|_| reqwest::Client::new());
                let mut last_seq: u64 = 0;
                let mut was_awake: bool = false;
                if let Ok(resp) = client.get("http://127.0.0.1:8000/voice/wake-events?since=0").send().await {
                    if let Ok(json) = resp.json::<serde_json::Value>().await {
                        if let Some(ao) = json.get("always_on").and_then(|v| v.as_bool()) {
                            always_on_p.store(ao, Ordering::Relaxed);
                        }
                        if let Some(htt) = json.get("hold_to_talk").and_then(|v| v.as_bool()) {
                            hold_to_talk_p.store(htt, Ordering::Relaxed);
                        }
                        if let Some(seq) = json.get("latest_seq").and_then(|v| v.as_u64()) {
                            last_seq = seq;
                        }
                    }
                }
                loop {
                    tokio::time::sleep(Duration::from_millis(250)).await;
                    let url = format!("http://127.0.0.1:8000/voice/wake-events?since={}", last_seq);
                    if let Ok(resp) = client.get(&url).send().await {
                        if let Ok(json) = resp.json::<serde_json::Value>().await {
                            if let Some(ao) = json.get("always_on").and_then(|v| v.as_bool()) {
                                always_on_p.store(ao, Ordering::Relaxed);
                            }
                            if let Some(htt) = json.get("hold_to_talk").and_then(|v| v.as_bool()) {
                                hold_to_talk_p.store(htt, Ordering::Relaxed);
                            }
                            if !always_on_p.load(Ordering::Relaxed) {
                                if was_awake {
                                    was_awake = false;
                                    let h = wake_handle.clone();
                                    let _ = wake_handle.run_on_main_thread(move || {
                                        hide_orb_window_inner(&h);
                                    });
                                }
                                continue;
                            }
                            if let Some(seq) = json.get("latest_seq").and_then(|v| v.as_u64()) {
                                if seq > last_seq {
                                    last_seq = seq;
                                }
                            }
                            let is_awake = json.get("awake").and_then(|v| v.as_bool()).unwrap_or(false);
                            if was_awake && !is_awake {
                                let h = wake_handle.clone();
                                let _ = wake_handle.run_on_main_thread(move || {
                                    hide_orb_window_inner(&h);
                                });
                            }
                            was_awake = is_awake;
                            if let Some(events) = json.get("events").and_then(|v| v.as_array()) {
                                if let Some(ev) = events.last() {
                                    let transcript = ev
                                        .get("transcript")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("Sunday")
                                        .to_string();
                                    let seq_val = ev.get("seq").and_then(|v| v.as_u64()).unwrap_or(last_seq);
                                    let awake_at_cap = ev
                                        .get("awake_at_capture")
                                        .and_then(|v| v.as_bool())
                                        .unwrap_or(is_awake);
                                    let h = wake_handle.clone();
                                    let _ = wake_handle.run_on_main_thread(move || {
                                        show_orb_window_inner(&h);
                                        let _ = h.emit(
                                            "sunday:wake-utterance",
                                            serde_json::json!({
                                                "transcript": transcript,
                                                "seq": seq_val,
                                                "awake_at_capture": awake_at_cap
                                            }),
                                        );
                                    });
                                }
                            }
                        }
                    }
                }
            });

            #[cfg(windows)]
            {
                let hit_handle = app.handle().clone();
                let rect_ref = hit_test_rect.clone();
                tauri::async_runtime::spawn(async move {
                    let http = reqwest::Client::builder()
                        .timeout(Duration::from_secs(2))
                        .build()
                        .unwrap_or_else(|_| reqwest::Client::new());
                    let mut was_over_close = false;
                    let mut was_lbutton_down = false;
                    loop {
                        let visible = hit_handle
                            .get_webview_window("orb")
                            .and_then(|w| w.is_visible().ok())
                            .unwrap_or(false);
                        if !visible {
                            if was_over_close {
                                was_over_close = false;
                                if let Some(w) = hit_handle.get_webview_window("orb") {
                                    let _ = w.set_ignore_cursor_events(true);
                                }
                            }
                            was_lbutton_down = false;
                            tokio::time::sleep(Duration::from_millis(200)).await;
                            continue;
                        }

                        let mut inside = false;
                        if let Some(win) = hit_handle.get_webview_window("orb") {
                            if let (Ok(pos), Ok(scale)) = (win.outer_position(), win.scale_factor()) {
                                let mut pt = win_hotkey::Point { x: 0, y: 0 };
                                let ok = unsafe { win_hotkey::GetCursorPos(&mut pt) != 0 };
                                if ok && scale > 0.0 {
                                    let lx = (pt.x - pos.x) as f64 / scale;
                                    let ly = (pt.y - pos.y) as f64 / scale;
                                    let (rx, ry, rw, rh) = rect_ref
                                        .lock()
                                        .ok()
                                        .and_then(|g| *g)
                                        .unwrap_or((236.0, 26.0, 32.0, 32.0));
                                    let pad = 8.0;
                                    inside = lx >= (rx - pad)
                                        && lx <= (rx + rw + pad)
                                        && ly >= (ry - pad)
                                        && ly <= (ry + rh + pad);
                                }
                            }
                            if inside != was_over_close {
                                was_over_close = inside;
                                let _ = win.set_ignore_cursor_events(!inside);
                            }
                        }

                        let lbutton_down = unsafe { (win_hotkey::GetAsyncKeyState(win_hotkey::VK_LBUTTON) as u16 & 0x8000) != 0 };
                        if inside && lbutton_down && !was_lbutton_down {
                            let h = hit_handle.clone();
                            let _ = hit_handle.run_on_main_thread(move || {
                                hide_orb_window_inner(&h);
                                let _ = h.emit("sunday:orb-dismiss", serde_json::json!({ "source": "close_button" }));
                            });
                            let _ = http
                                .post("http://127.0.0.1:8000/voice/wake-activate")
                                .json(&serde_json::json!({ "active": false }))
                                .send()
                                .await;
                        }
                        was_lbutton_down = lbutton_down;
                        tokio::time::sleep(Duration::from_millis(45)).await;
                    }
                });
            }

            let state: State<AppState> = app.state();
            tauri::async_runtime::block_on(async move {
                if let Err(e) = reset_startup_auth_and_load_url(&state).await {
                    eprintln!("Failed to initialize startup auth state: {}", e);
                }
            });
            Ok(())
        })
        .on_window_event(move |window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "orb" || window.label() == "ring" {
                    api.prevent_close();
                    let _ = window.hide();
                } else if window.label() == "main" {
                    hide_orb_window_inner(window.app_handle());
                    let pids = close_pids.lock().map(|g| g.clone()).unwrap_or_default();
                    kill_child_pids(&pids);
                    window.app_handle().exit(0);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_stored_token,
            store_token,
            clear_token,
            get_backend_url,
            set_backend_url,
            check_backend_health,
            get_system_status,
            create_task,
            list_tasks,
            cancel_task,
            show_main_window,
            hide_main_window,
            show_orb_window,
            hide_orb_window,
            set_orb_close_rect,
            set_windows_autostart,
            set_always_on_mode,
            set_hold_to_talk,
            show_point_ring,
        ])
        .run(tauri::generate_context!());

    if let Err(e) = res {
        log_supervisor(&repo_root, &format!("Fatal error in Tauri run: {:?}", e));
    }
}

fn main() {
    run();
}
