use keyring::Entry;
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use tauri::{command, Emitter, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

use crate::overlays::hide_orb_window_inner;
use crate::state::{AuthConfig, AppState, BACKEND_URL_KEY, CREATE_NO_WINDOW, SERVICE_NAME, TOKEN_KEY, TOKEN_NAME_KEY};

pub fn get_credential_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, TOKEN_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

pub fn get_token_name_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, TOKEN_NAME_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

pub fn get_backend_url_entry() -> Result<Entry, String> {
    Entry::new(SERVICE_NAME, BACKEND_URL_KEY).map_err(|e| format!("Failed to create keyring entry: {}", e))
}

pub fn desktop_auth_file() -> Option<PathBuf> {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .ok()?;
    Some(PathBuf::from(home).join(".sunday").join("desktop_auth.json"))
}

pub fn wake_config_file() -> Option<PathBuf> {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .ok()?;
    Some(PathBuf::from(home).join(".sunday").join("wake_config.json"))
}

pub fn load_always_on_enabled() -> bool {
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

pub fn load_hold_to_talk_enabled() -> bool {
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

pub fn clear_desktop_auth_fallback() {
    if let Some(path) = desktop_auth_file() {
        let _ = std::fs::remove_file(path);
    }
}

#[command]
pub async fn get_stored_token(state: State<'_, AppState>) -> Result<Option<String>, String> {
    let config = state.auth_config.lock().await;
    if let Some(ref c) = *config {
        if !c.token.trim().is_empty() {
            return Ok(Some(c.token.clone()));
        }
    }
    Ok(None)
}

#[command]
pub async fn store_token(state: State<'_, AppState>, token: String, token_name: String) -> Result<(), String> {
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
            backend_url: "http://127.0.0.1:8000".to_string(),
        });
    }
    Ok(())
}

#[command]
pub async fn clear_token(state: State<'_, AppState>) -> Result<(), String> {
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
pub async fn get_backend_url(state: State<'_, AppState>) -> Result<String, String> {
    let config = state.auth_config.lock().await;
    Ok(config.as_ref().map(|c| c.backend_url.clone()).unwrap_or_else(|| "http://127.0.0.1:8000".to_string()))
}

#[command]
pub async fn set_backend_url(state: State<'_, AppState>, url: String) -> Result<(), String> {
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

pub async fn reset_startup_auth_and_load_url(state: &AppState) -> Result<(), String> {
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

pub fn ensure_windows_autostart(enabled: bool) -> Result<bool, String> {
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
pub async fn set_windows_autostart(enabled: bool) -> Result<bool, String> {
    ensure_windows_autostart(enabled)
}

#[command]
pub async fn set_always_on_mode(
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
pub async fn set_hold_to_talk(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<bool, String> {
    state.hold_to_talk.store(enabled, Ordering::Relaxed);
    let _ = app.emit("sunday:hold-to-talk-changed", serde_json::json!({ "enabled": enabled }));
    Ok(enabled)
}
