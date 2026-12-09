use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicBool, AtomicU64};
use std::sync::{Arc, Mutex as StdMutex};
use tokio::sync::Mutex;

pub const CREATE_NO_WINDOW: u32 = 0x08000000;
pub const SERVICE_NAME: &str = "sunday";
pub const TOKEN_KEY: &str = "api_token";
pub const TOKEN_NAME_KEY: &str = "token_name";
pub const BACKEND_URL_KEY: &str = "backend_url";

#[derive(Debug, Serialize, Deserialize, Clone)]
pub struct AuthConfig {
    pub token: String,
    pub token_name: String,
    pub backend_url: String,
}

#[derive(Debug, Serialize, Deserialize, Clone)]
pub struct BackendStatus {
    pub connected: bool,
    pub mode: Option<String>,
    pub offline_lock: Option<String>,
    pub tasks_total: Option<u32>,
    pub tasks_running: Option<u32>,
}

#[derive(Debug, Deserialize)]
pub struct DevicePairingResult {
    pub device_id: Option<String>,
    pub credential_epoch: Option<serde_json::Value>,
}

#[derive(Debug, Serialize, Deserialize, Clone)]
pub struct InteractiveRect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

pub const NOTCH_FRAME_WIDTH: f64 = 420.0;
pub const NOTCH_FRAME_HEIGHT: f64 = 480.0;
pub const NOTCH_COLLAPSED_RECT: (f64, f64, f64, f64) = ((NOTCH_FRAME_WIDTH - 116.0) / 2.0, 0.0, 116.0, 22.0);

pub struct AppState {
    pub auth_config: Mutex<Option<AuthConfig>>,
    pub http_client: reqwest::Client,
    #[allow(dead_code)]
    pub child_pids: Arc<StdMutex<Vec<u32>>>,
    pub orb_close_rect: Arc<StdMutex<Option<(f64, f64, f64, f64)>>>,
    pub orb_interactive_rects: Arc<StdMutex<Vec<(f64, f64, f64, f64)>>>,
    pub canvas_interactive_rects: Arc<StdMutex<Vec<(f64, f64, f64, f64)>>>,
    pub notch_active_rect: Arc<StdMutex<(f64, f64, f64, f64)>>,
    pub notch_expanded: Arc<AtomicBool>,
    pub always_on: Arc<AtomicBool>,
    pub hold_to_talk: Arc<AtomicBool>,
    pub point_ring_gen: Arc<AtomicU64>,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            auth_config: Mutex::new(None),
            http_client: reqwest::Client::new(),
            child_pids: Arc::new(StdMutex::new(Vec::new())),
            orb_close_rect: Arc::new(StdMutex::new(None)),
            orb_interactive_rects: Arc::new(StdMutex::new(Vec::new())),
            canvas_interactive_rects: Arc::new(StdMutex::new(Vec::new())),
            notch_active_rect: Arc::new(StdMutex::new(NOTCH_COLLAPSED_RECT)),
            notch_expanded: Arc::new(AtomicBool::new(false)),
            always_on: Arc::new(AtomicBool::new(true)),
            hold_to_talk: Arc::new(AtomicBool::new(false)),
            point_ring_gen: Arc::new(AtomicU64::new(0)),
        }
    }
}
