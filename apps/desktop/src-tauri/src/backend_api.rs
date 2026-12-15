use tauri::{command, State};

use crate::state::{AppState, BackendStatus};

#[command]
pub async fn check_backend_health(state: State<'_, AppState>) -> Result<BackendStatus, String> {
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
pub async fn get_system_status(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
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
pub async fn overlay_backend_request(
    window: tauri::WebviewWindow,
    state: State<'_, AppState>,
    method: String,
    path: String,
    body: Option<serde_json::Value>,
) -> Result<serde_json::Value, String> {
    if !matches!(window.label(), "main" | "orb" | "notch" | "canvas" | "ring" | "dock") {
        return Err("Forbidden window".to_string());
    }
    let clean_path = path.trim();
    if !(clean_path.starts_with("/voice/") || clean_path.starts_with("/companion/"))
        || clean_path.contains("..")
        || clean_path.contains("://")
    {
        return Err("Forbidden overlay endpoint path".to_string());
    }
    let (backend_url, token) = {
        let cfg = state.auth_config.lock().await;
        (
            cfg.as_ref()
                .map(|c| c.backend_url.clone())
                .unwrap_or_else(|| "http://127.0.0.1:8000".to_string()),
            cfg.as_ref().map(|c| c.token.clone()).unwrap_or_default(),
        )
    };
    let url = format!("{}{}", backend_url.trim_end_matches('/'), clean_path);
    let mut req = match method.trim().to_ascii_uppercase().as_str() {
        "GET" => state.http_client.get(&url),
        "POST" => state.http_client.post(&url),
        _ => return Err("Unsupported HTTP method".to_string()),
    };
    if !token.trim().is_empty() {
        req = req.header("Authorization", format!("Bearer {}", token.trim()));
    }
    if let Some(json_body) = body {
        req = req.json(&json_body);
    }
    let resp = req
        .send()
        .await
        .map_err(|e| format!("Overlay request failed: {}", e))?;
    if !resp.status().is_success() {
        return Err(format!("Backend error: {}", resp.status()));
    }
    resp.json::<serde_json::Value>()
        .await
        .map_err(|e| format!("Failed to parse backend JSON: {}", e))
}

#[command]
pub async fn create_task(state: State<'_, AppState>, user_request: String, task_type: String) -> Result<serde_json::Value, String> {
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
pub async fn list_tasks(state: State<'_, AppState>) -> Result<serde_json::Value, String> {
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
pub async fn cancel_task(state: State<'_, AppState>, task_id: String) -> Result<serde_json::Value, String> {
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
