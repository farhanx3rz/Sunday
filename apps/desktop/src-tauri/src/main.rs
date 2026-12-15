#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

// Sunday Tauri backend with secure credential storage and native process supervisor

mod auth;
mod backend_api;
mod overlays;
mod state;
mod supervisor;
mod win32;

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex as StdMutex};
use std::time::Duration;
use tauri::{Emitter, Manager, State};
use tokio::sync::Mutex;

use auth::{
    ensure_windows_autostart, load_always_on_enabled, load_hold_to_talk_enabled,
    reset_startup_auth_and_load_url,
};
use overlays::{
    hide_orb_window_inner, position_canvas_fullscreen, position_dock_right_edge,
    position_notch_window, show_orb_window_inner, update_notch_rect,
};
use state::{generate_ipc_secret, AppState, NOTCH_COLLAPSED_RECT};
use supervisor::{find_repo_root, kill_child_pids, log_supervisor, spawn_background_services};
use win32::exclude_orb_from_capture;
#[cfg(windows)]
use win32::win_hotkey;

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
    let orb_interactive_rects: Arc<StdMutex<Vec<(f64, f64, f64, f64)>>> = Arc::new(StdMutex::new(Vec::new()));
    let canvas_interactive_rects: Arc<StdMutex<Vec<(f64, f64, f64, f64)>>> = Arc::new(StdMutex::new(Vec::new()));
    let notch_active_rect: Arc<StdMutex<(f64, f64, f64, f64)>> = Arc::new(StdMutex::new(NOTCH_COLLAPSED_RECT));
    let notch_expanded = Arc::new(AtomicBool::new(false));
    let always_on_initial = load_always_on_enabled();
    let always_on_flag = Arc::new(AtomicBool::new(always_on_initial));
    let hold_to_talk_initial = load_hold_to_talk_enabled();
    let hold_to_talk_flag = Arc::new(AtomicBool::new(hold_to_talk_initial));
    let supervisor_pids = child_pids.clone();

    let supervisor_root = repo_root.clone();
    let ipc_secret = generate_ipc_secret();
    let supervisor_ipc_secret = ipc_secret.clone();
    // Start background services in supervisor thread
    std::thread::spawn(move || {
        spawn_background_services(&supervisor_root, supervisor_pids, &supervisor_ipc_secret);
    });

    let close_pids = child_pids.clone();
    let hit_test_rect = orb_close_rect.clone();
    let orb_action_rects = orb_interactive_rects.clone();
    let canvas_hit_rects = canvas_interactive_rects.clone();
    let notch_rect_poll = notch_active_rect.clone();
    let notch_expanded_poll = notch_expanded.clone();
    let always_on_hotkey = always_on_flag.clone();
    let always_on_poll = always_on_flag.clone();
    let hold_to_talk_hotkey = hold_to_talk_flag.clone();
    let hold_to_talk_poll = hold_to_talk_flag.clone();

    let res = tauri::Builder::default()
        .plugin(tauri_plugin_store::Builder::new().build())
        .manage(AppState {
            auth_config: Mutex::new(None),
            http_client: reqwest::Client::new(),
            ipc_secret,
            child_pids: child_pids.clone(),
            orb_close_rect,
            orb_interactive_rects,
            canvas_interactive_rects,
            notch_active_rect,
            notch_expanded,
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
            position_notch_window(app.handle(), false);
            if let Some(notch_win) = app.get_webview_window("notch") {
                let _ = notch_win.set_ignore_cursor_events(true);
            }
            position_canvas_fullscreen(app.handle());
            if let Some(canvas_win) = app.get_webview_window("canvas") {
                let _ = canvas_win.hide();
            }
            position_dock_right_edge(app.handle());
            if let Some(dock_win) = app.get_webview_window("dock") {
                let _ = dock_win.hide();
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
                                            // Invisible idle cursor: notify the top Notch instead of popping bottom-right orb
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
                let mut was_scroll_prompt: bool = false;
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
                            let prompt_obj = json.get("walkthrough_scroll_prompt");
                            let prompt_active = prompt_obj
                                .and_then(|v| v.get("active"))
                                .and_then(|v| v.as_bool())
                                .unwrap_or(false);
                            if prompt_active && !was_scroll_prompt {
                                let h = wake_handle.clone();
                                let p_payload = prompt_obj.cloned().unwrap_or_else(|| serde_json::json!({ "active": true }));
                                let _ = wake_handle.run_on_main_thread(move || {
                                    show_orb_window_inner(&h);
                                    let _ = h.emit("sunday:orb-scroll-prompt", p_payload);
                                });
                            } else if !prompt_active && was_scroll_prompt {
                                let h = wake_handle.clone();
                                let _ = wake_handle.run_on_main_thread(move || {
                                    let _ = h.emit("sunday:orb-scroll-prompt", serde_json::json!({ "active": false }));
                                });
                            }
                            was_scroll_prompt = prompt_active;
                            if was_awake && !is_awake && !prompt_active {
                                let h = wake_handle.clone();
                                let _ = wake_handle.run_on_main_thread(move || {
                                    hide_orb_window_inner(&h);
                                });
                            }
                            was_awake = is_awake || prompt_active;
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
                let orb_rects_ref = orb_action_rects.clone();
                let canvas_rects_ref = canvas_hit_rects.clone();
                let notch_rect_ref = notch_rect_poll.clone();
                let notch_exp_ref = notch_expanded_poll.clone();
                tauri::async_runtime::spawn(async move {
                    let http = reqwest::Client::builder()
                        .timeout(Duration::from_secs(2))
                        .build()
                        .unwrap_or_else(|_| reqwest::Client::new());
                    let mut was_over_close = false;
                    let mut was_over_canvas_item = false;
                    let mut was_over_notch = false;
                    let mut was_lbutton_down = false;
                    loop {
                        let mut pt = win_hotkey::Point { x: 0, y: 0 };
                        let has_cursor = unsafe { win_hotkey::GetCursorPos(&mut pt) != 0 };
                        let lbutton_down = unsafe { (win_hotkey::GetAsyncKeyState(win_hotkey::VK_LBUTTON) as u16 & 0x8000) != 0 };

                        // Selective click-through & outside-click collapse for fixed-frame morphing Notch
                        let mut cursor_near_top = false;
                        if let Some(nwin) = hit_handle.get_webview_window("notch") {
                            let is_exp = notch_exp_ref.load(Ordering::Relaxed);
                            let mut over_notch = false;
                            if has_cursor {
                                if let (Ok(npos), Ok(nscale)) = (nwin.outer_position(), nwin.scale_factor()) {
                                    if nscale > 0.0 {
                                        let lx = (pt.x - npos.x) as f64 / nscale;
                                        let ly = (pt.y - npos.y) as f64 / nscale;
                                        if ly <= 500.0 {
                                            cursor_near_top = true;
                                        }
                                        let (nx, ny, nw, nh) = notch_rect_ref
                                            .lock()
                                            .map(|g| *g)
                                            .unwrap_or(NOTCH_COLLAPSED_RECT);
                                        let pad = if is_exp { 0.0 } else { 4.0 };
                                        if lx >= (nx - pad)
                                            && lx <= (nx + nw + pad)
                                            && ly >= ny
                                            && ly <= (ny + nh + pad)
                                        {
                                            over_notch = true;
                                        }
                                    }
                                }
                            }
                            if over_notch != was_over_notch {
                                was_over_notch = over_notch;
                                let _ = nwin.set_ignore_cursor_events(!over_notch);
                            }
                            if is_exp && lbutton_down && !was_lbutton_down && has_cursor && !over_notch {
                                notch_exp_ref.store(false, Ordering::Relaxed);
                                update_notch_rect(&notch_rect_ref, 116.0, 22.0);
                                let _ = nwin.set_focusable(false);
                                let _ = nwin.set_ignore_cursor_events(true);
                                was_over_notch = false;
                                let _ = hit_handle.emit("sunday:notch-expanded-changed", serde_json::json!({ "expanded": false }));
                            }
                        }

                        // Selective click-through for full-screen canvas overlay (pinned cards, 3D stage, guided buttons)
                        let canvas_visible = hit_handle
                            .get_webview_window("canvas")
                            .and_then(|w| w.is_visible().ok())
                            .unwrap_or(false);
                        if canvas_visible {
                            let mut over_canvas_item = false;
                            if has_cursor {
                                if let Some(cwin) = hit_handle.get_webview_window("canvas") {
                                    if let (Ok(cpos), Ok(cscale)) = (cwin.outer_position(), cwin.scale_factor()) {
                                        if cscale > 0.0 {
                                            let lx = (pt.x - cpos.x) as f64 / cscale;
                                            let ly = (pt.y - cpos.y) as f64 / cscale;
                                            if let Ok(rects) = canvas_rects_ref.lock() {
                                                for (rx, ry, rw, rh) in rects.iter() {
                                                    if lx >= *rx && lx <= (*rx + *rw) && ly >= *ry && ly <= (*ry + *rh) {
                                                        over_canvas_item = true;
                                                        break;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    if over_canvas_item != was_over_canvas_item {
                                        was_over_canvas_item = over_canvas_item;
                                        let _ = cwin.set_ignore_cursor_events(!over_canvas_item);
                                    }
                                }
                            }
                        } else if was_over_canvas_item {
                            was_over_canvas_item = false;
                            if let Some(cwin) = hit_handle.get_webview_window("canvas") {
                                let _ = cwin.set_ignore_cursor_events(true);
                            }
                        }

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
                            was_lbutton_down = lbutton_down;
                            let sleep_ms = if cursor_near_top || canvas_visible || notch_exp_ref.load(Ordering::Relaxed) {
                                30
                            } else {
                                100
                            };
                            tokio::time::sleep(Duration::from_millis(sleep_ms)).await;
                            continue;
                        }

                        let mut inside_close = false;
                        let mut over_action = false;
                        if let Some(win) = hit_handle.get_webview_window("orb") {
                            if let (Ok(pos), Ok(scale)) = (win.outer_position(), win.scale_factor()) {
                                if has_cursor && scale > 0.0 {
                                    let lx = (pt.x - pos.x) as f64 / scale;
                                    let ly = (pt.y - pos.y) as f64 / scale;
                                    let (rx, ry, rw, rh) = rect_ref
                                        .lock()
                                        .ok()
                                        .and_then(|g| *g)
                                        .unwrap_or((236.0, 26.0, 32.0, 32.0));
                                    let pad = 8.0;
                                    inside_close = lx >= (rx - pad)
                                        && lx <= (rx + rw + pad)
                                        && ly >= (ry - pad)
                                        && ly <= (ry + rh + pad);
                                    if let Ok(rects) = orb_rects_ref.lock() {
                                        for (ax, ay, aw, ah) in rects.iter() {
                                            if lx >= (*ax - 4.0)
                                                && lx <= (*ax + *aw + 4.0)
                                                && ly >= (*ay - 4.0)
                                                && ly <= (*ay + *ah + 4.0)
                                            {
                                                over_action = true;
                                                break;
                                            }
                                        }
                                    }
                                }
                            }
                            let interactive_now = inside_close || over_action;
                            if interactive_now != was_over_close {
                                was_over_close = interactive_now;
                                let _ = win.set_ignore_cursor_events(!interactive_now);
                            }
                        }

                        if inside_close && lbutton_down && !was_lbutton_down {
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
                if matches!(window.label(), "orb" | "ring" | "notch" | "canvas" | "dock") {
                    api.prevent_close();
                    let _ = window.hide();
                } else if window.label() == "main" {
                    hide_orb_window_inner(window.app_handle());
                    for lbl in ["notch", "canvas", "dock", "ring"] {
                        if let Some(w) = window.app_handle().get_webview_window(lbl) {
                            let _ = w.hide();
                        }
                    }
                    let pids = close_pids.lock().map(|g| g.clone()).unwrap_or_default();
                    kill_child_pids(&pids);
                    window.app_handle().exit(0);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            auth::get_stored_token,
            auth::store_token,
            auth::clear_token,
            auth::get_backend_url,
            auth::set_backend_url,
            auth::generate_pairing_code_ipc,
            backend_api::check_backend_health,
            backend_api::get_system_status,
            backend_api::create_task,
            backend_api::list_tasks,
            backend_api::cancel_task,
            backend_api::overlay_backend_request,
            overlays::show_main_window,
            overlays::hide_main_window,
            overlays::show_orb_window,
            overlays::hide_orb_window,
            overlays::set_orb_close_rect,
            overlays::set_orb_interactive_rects,
            auth::set_windows_autostart,
            auth::set_always_on_mode,
            auth::set_hold_to_talk,
            overlays::show_point_ring,
            overlays::set_notch_interactive_rect,
            overlays::set_notch_expanded,
            overlays::show_canvas_overlay,
            overlays::hide_canvas_overlay,
            overlays::set_canvas_interactive_rects,
            overlays::dispatch_canvas_ops,
            overlays::dispatch_canvas_subtitle,
            overlays::dispatch_tts_line,
            overlays::show_dock_window,
            overlays::hide_dock_window,
        ])
        .run(tauri::generate_context!());

    if let Err(e) = res {
        log_supervisor(&repo_root, &format!("Fatal error in Tauri run: {:?}", e));
    }
}

fn main() {
    #[cfg(target_os = "windows")]
    {
        let existing = std::env::var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS").unwrap_or_default();
        if !existing.contains("--autoplay-policy=") {
            let updated = if existing.trim().is_empty() {
                "--autoplay-policy=no-user-gesture-required".to_string()
            } else {
                format!("{} --autoplay-policy=no-user-gesture-required", existing.trim())
            };
            std::env::set_var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", updated);
        }
    }
    run();
}
