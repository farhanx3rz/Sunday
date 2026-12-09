use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex as StdMutex};
use std::time::Duration;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

use crate::state::{CREATE_NO_WINDOW, DevicePairingResult};
#[cfg(windows)]
use crate::win32::win_hotkey;

pub fn find_repo_root() -> PathBuf {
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
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn is_port_open(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(350)).is_ok()
}

pub fn find_python_executable(repo_root: &Path) -> PathBuf {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        let appdata_py = PathBuf::from(local_app)
            .join("Programs")
            .join("Python")
            .join("Python312")
            .join("python.exe");
        if appdata_py.exists() {
            return appdata_py;
        }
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

pub fn log_supervisor(repo_root: &Path, msg: &str) {
    use std::io::Write;
    let log_path = repo_root.join("sunday_supervisor.log");
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(log_path) {
        let _ = writeln!(f, "[Sunday] {}", msg);
    }
}

pub fn kill_child_pids(pids: &[u32]) {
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

pub fn find_ollama_executable() -> Option<PathBuf> {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        let p = PathBuf::from(local_app).join("Programs").join("Ollama").join("ollama.exe");
        if p.exists() {
            return Some(p);
        }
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

pub fn ensure_ollama_running(repo_root: &Path) {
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

pub fn ensure_prism_llama_running(repo_root: &Path) {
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

pub fn ensure_gemini_web2api_running(repo_root: &Path, pids_container: Arc<StdMutex<Vec<u32>>>) {
    if is_port_open(8081) {
        log_supervisor(repo_root, "Gemini Web2API proxy is already running on port 8081.");
        return;
    }
    let gemini_dir = repo_root.join("third_party").join("gemini-web2api");
    let gemini_exe = gemini_dir.join("gemini-web2api.exe");
    let gemini_cfg = gemini_dir.join("config.json");
    if !gemini_exe.exists() || !gemini_cfg.exists() {
        return;
    }
    log_supervisor(repo_root, &format!("Starting Gemini Web2API proxy on port 8081: {}", gemini_exe.display()));
    let mut cmd = std::process::Command::new(&gemini_exe);
    cmd.args(["--config", &gemini_cfg.to_string_lossy()]);
    cmd.current_dir(&gemini_dir);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    match cmd.spawn() {
        Ok(mut child) => {
            let pid = child.id();
            if let Ok(mut pids) = pids_container.lock() {
                pids.push(pid);
            }
            let mut attempts = 0;
            while !is_port_open(8081) && attempts < 16 {
                if let Ok(Some(status)) = child.try_wait() {
                    log_supervisor(repo_root, &format!("Gemini Web2API exited prematurely with status: {}", status));
                    return;
                }
                std::thread::sleep(Duration::from_millis(200));
                attempts += 1;
            }
            if is_port_open(8081) {
                log_supervisor(repo_root, &format!("Gemini Web2API proxy is listening on port 8081 (PID: {}).", pid));
            } else {
                log_supervisor(repo_root, "Timed out waiting for Gemini Web2API proxy on port 8081.");
            }
        }
        Err(e) => {
            log_supervisor(repo_root, &format!("Failed to spawn Gemini Web2API proxy: {}", e));
        }
    }
}

#[cfg(target_os = "windows")]
pub fn check_or_replace_blind_backend(repo_root: &Path) {
    let mut pt = win_hotkey::Point { x: 0, y: 0 };
    let interactive = unsafe { win_hotkey::GetCursorPos(&mut pt) != 0 };
    if !interactive {
        return;
    }
    let addr: SocketAddr = ([127, 0, 0, 1], 8000).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(400)) else {
        return;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let req = "GET /companion/desktop-health HTTP/1.1\r\nHost: 127.0.0.1:8000\r\nConnection: close\r\n\r\n";
    if stream.write_all(req.as_bytes()).is_err() {
        return;
    }
    let mut resp = String::new();
    let _ = stream.read_to_string(&mut resp);
    if resp.contains("\"has_desktop\":true") || resp.contains("\"has_desktop\": true") {
        return;
    }

    log_supervisor(repo_root, "Existing port-8000 backend lacks interactive desktop access or desktop-health; replacing it.");
    let mut target_pid: Option<u32> = None;
    if let Some(pos) = resp.find("\"pid\"") {
        let after = &resp[pos + 5..];
        let digits: String = after
            .chars()
            .skip_while(|c| !c.is_ascii_digit())
            .take_while(|c| c.is_ascii_digit())
            .collect();
        if let Ok(pid) = digits.parse::<u32>() {
            if pid > 0 {
                target_pid = Some(pid);
            }
        }
    }
    if target_pid.is_none() {
        let mut ns = std::process::Command::new("netstat");
        ns.args(["-ano", "-p", "tcp"]);
        ns.creation_flags(CREATE_NO_WINDOW);
        if let Ok(out) = ns.output() {
            let text = String::from_utf8_lossy(&out.stdout);
            for line in text.lines() {
                if (line.contains("127.0.0.1:8000") || line.contains("0.0.0.0:8000"))
                    && line.to_ascii_uppercase().contains("LISTENING")
                {
                    if let Some(last) = line.split_whitespace().last() {
                        if let Ok(pid) = last.parse::<u32>() {
                            if pid > 0 {
                                target_pid = Some(pid);
                                break;
                            }
                        }
                    }
                }
            }
        }
    }
    if let Some(pid) = target_pid {
        let mut tk = std::process::Command::new("taskkill");
        tk.args(["/F", "/PID", &pid.to_string()]);
        tk.creation_flags(CREATE_NO_WINDOW);
        let _ = tk.status();
        for _ in 0..15 {
            if !is_port_open(8000) {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
}

pub fn spawn_background_services(repo_root: &Path, pids_container: Arc<StdMutex<Vec<u32>>>) {
    ensure_ollama_running(repo_root);
    ensure_prism_llama_running(repo_root);
    ensure_gemini_web2api_running(repo_root, pids_container.clone());
    let py = find_python_executable(repo_root);
    log_supervisor(repo_root, &format!("Detected Python: {}", py.display()));

    let postgres_available = is_port_open(15432);
    let db_url = if postgres_available {
        "postgresql+asyncpg://sunday:sunday@127.0.0.1:15432/sunday".to_string()
    } else {
        let db_path = repo_root.join("sunday.db").display().to_string().replace('\\', "/");
        format!("sqlite+aiosqlite:///{}", db_path)
    };

    #[cfg(target_os = "windows")]
    if is_port_open(8000) {
        check_or_replace_blind_backend(repo_root);
    }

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

    let user_profile = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .unwrap_or_else(|_| ".".to_string());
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
