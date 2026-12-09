use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex as StdMutex};
use std::time::Duration;
use tauri::{command, Emitter, Manager, State};

use crate::state::{AppState, InteractiveRect, NOTCH_FRAME_HEIGHT, NOTCH_FRAME_WIDTH};
use crate::win32::{bring_main_window_to_front, exclude_orb_from_capture};
#[cfg(windows)]
use crate::win32::win_hotkey;

#[command]
pub async fn show_point_ring(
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

pub fn show_orb_window_inner(app: &tauri::AppHandle) {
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

pub fn hide_orb_window_inner(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("orb") {
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.hide();
    }
}

#[command]
pub async fn show_main_window(app: tauri::AppHandle) -> Result<(), String> {
    bring_main_window_to_front(&app);
    Ok(())
}

#[command]
pub async fn hide_main_window(app: tauri::AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.hide();
    }
    Ok(())
}

#[command]
pub async fn show_orb_window(app: tauri::AppHandle) -> Result<(), String> {
    show_orb_window_inner(&app);
    Ok(())
}

#[command]
pub async fn hide_orb_window(app: tauri::AppHandle) -> Result<(), String> {
    hide_orb_window_inner(&app);
    Ok(())
}

#[command]
pub async fn set_orb_close_rect(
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

#[command]
pub async fn set_orb_interactive_rects(
    state: State<'_, AppState>,
    rects: Vec<InteractiveRect>,
) -> Result<(), String> {
    if let Ok(mut guard) = state.orb_interactive_rects.lock() {
        *guard = rects.into_iter().map(|r| (r.x, r.y, r.width, r.height)).collect();
    }
    Ok(())
}

pub fn position_notch_window(app: &tauri::AppHandle, expanded: bool) {
    if let Some(win) = app.get_webview_window("notch") {
        exclude_orb_from_capture(&win);
        if let Ok(Some(mon)) = win.primary_monitor() {
            let pos = mon.position();
            let size = mon.size();
            let scale = mon.scale_factor();
            let pw = (NOTCH_FRAME_WIDTH * scale) as i32;
            let ph = (NOTCH_FRAME_HEIGHT * scale) as i32;
            let x = pos.x + ((size.width as i32 - pw) / 2);
            let y = pos.y;
            let _ = win.set_size(tauri::Size::Physical(tauri::PhysicalSize::new(
                pw as u32,
                ph as u32,
            )));
            let _ = win.set_position(tauri::Position::Physical(tauri::PhysicalPosition::new(x, y)));
        }
        let _ = win.set_focusable(expanded);
        let _ = win.set_always_on_top(true);
        let _ = win.show();
        if expanded {
            let _ = win.set_ignore_cursor_events(false);
            let _ = win.set_focus();
        }
    }
}

pub fn position_canvas_fullscreen(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("canvas") {
        let was_visible = win.is_visible().unwrap_or(false);
        exclude_orb_from_capture(&win);
        #[cfg(target_os = "windows")]
        let target_monitor = {
            let mut pt = win_hotkey::Point { x: 0, y: 0 };
            let has_cursor = unsafe { win_hotkey::GetCursorPos(&mut pt) != 0 };
            let cursor_mon = if has_cursor {
                win.available_monitors().ok().and_then(|mons| {
                    mons.into_iter().find(|mon| {
                        let pos = mon.position();
                        let size = mon.size();
                        pt.x >= pos.x
                            && pt.x < pos.x + size.width as i32
                            && pt.y >= pos.y
                            && pt.y < pos.y + size.height as i32
                    })
                })
            } else {
                None
            };
            cursor_mon.or_else(|| win.primary_monitor().ok().flatten())
        };
        #[cfg(not(target_os = "windows"))]
        let target_monitor = win.primary_monitor().ok().flatten();

        if let Some(mon) = target_monitor {
            let pos = mon.position();
            let size = mon.size();
            let pos_differs = win
                .outer_position()
                .map(|p| p.x != pos.x || p.y != pos.y)
                .unwrap_or(true);
            let size_differs = win
                .outer_size()
                .map(|s| s.width != size.width || s.height != size.height)
                .unwrap_or(true);
            if !was_visible || pos_differs {
                let _ = win.set_position(tauri::Position::Physical(tauri::PhysicalPosition::new(pos.x, pos.y)));
            }
            if !was_visible || size_differs {
                let _ = win.set_size(tauri::Size::Physical(tauri::PhysicalSize::new(size.width, size.height)));
            }
        }
        if !was_visible {
            let _ = win.set_ignore_cursor_events(true);
        }
        let _ = win.set_focusable(false);
        let _ = win.set_always_on_top(true);
    }
}

pub fn position_dock_right_edge(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("dock") {
        exclude_orb_from_capture(&win);
        if let Ok(Some(mon)) = win.primary_monitor() {
            let pos = mon.position();
            let size = mon.size();
            let scale = mon.scale_factor();
            let dw = (340.0 * scale) as i32;
            let dh = (520.0 * scale) as i32;
            let margin_x = (14.0 * scale) as i32;
            let x = pos.x + size.width as i32 - dw - margin_x;
            let y = pos.y + (64.0 * scale) as i32;
            let _ = win.set_size(tauri::Size::Physical(tauri::PhysicalSize::new(dw as u32, dh as u32)));
            let _ = win.set_position(tauri::Position::Physical(tauri::PhysicalPosition::new(x, y)));
        }
        let _ = win.set_ignore_cursor_events(false);
        let _ = win.set_focusable(false);
        let _ = win.set_always_on_top(true);
    }
}

pub fn update_notch_rect(rect_lock: &Arc<StdMutex<(f64, f64, f64, f64)>>, width: f64, height: f64) {
    let w = width.clamp(80.0, NOTCH_FRAME_WIDTH);
    let h = height.clamp(18.0, NOTCH_FRAME_HEIGHT);
    let rx = ((NOTCH_FRAME_WIDTH - w) / 2.0).max(0.0);
    if let Ok(mut guard) = rect_lock.lock() {
        *guard = (rx, 0.0, w, h);
    }
}

#[command]
pub async fn set_notch_interactive_rect(
    state: State<'_, AppState>,
    width: f64,
    height: f64,
) -> Result<(), String> {
    update_notch_rect(&state.notch_active_rect, width, height);
    Ok(())
}

#[command]
pub async fn set_notch_expanded(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    expanded: bool,
    width: Option<f64>,
    height: Option<f64>,
) -> Result<(), String> {
    if expanded {
        let _ = state
            .http_client
            .post("http://127.0.0.1:8000/companion/snapshot-selection")
            .timeout(Duration::from_millis(180))
            .send()
            .await;
    }
    state.notch_expanded.store(expanded, Ordering::Relaxed);
    let w = width.unwrap_or(if expanded { 396.0 } else { 116.0 });
    let h = height.unwrap_or(if expanded { 452.0 } else { 22.0 });
    update_notch_rect(&state.notch_active_rect, w, h);
    position_notch_window(&app, expanded);
    let _ = app.emit("sunday:notch-expanded-changed", serde_json::json!({ "expanded": expanded }));
    Ok(())
}

#[command]
pub async fn show_canvas_overlay(app: tauri::AppHandle) -> Result<(), String> {
    position_canvas_fullscreen(&app);
    if let Some(win) = app.get_webview_window("canvas") {
        let _ = win.show();
    }
    Ok(())
}

#[command]
pub async fn hide_canvas_overlay(app: tauri::AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    if let Ok(mut guard) = state.canvas_interactive_rects.lock() {
        guard.clear();
    }
    if let Some(win) = app.get_webview_window("canvas") {
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.hide();
    }
    Ok(())
}

#[command]
pub async fn set_canvas_interactive_rects(
    state: State<'_, AppState>,
    rects: Vec<InteractiveRect>,
) -> Result<(), String> {
    if let Ok(mut guard) = state.canvas_interactive_rects.lock() {
        *guard = rects.into_iter().map(|r| (r.x, r.y, r.width, r.height)).collect();
    }
    Ok(())
}

#[command]
pub async fn dispatch_canvas_ops(app: tauri::AppHandle, ops: serde_json::Value) -> Result<(), String> {
    position_canvas_fullscreen(&app);
    if let Some(win) = app.get_webview_window("canvas") {
        let _ = win.show();
    }
    let _ = app.emit("sunday:canvas-ops", ops);
    Ok(())
}

#[command]
pub async fn dispatch_canvas_subtitle(
    app: tauri::AppHandle,
    text: String,
    speaking: Option<bool>,
    clear: Option<bool>,
) -> Result<(), String> {
    let should_show = !text.trim().is_empty() && !clear.unwrap_or(false);
    if should_show {
        position_canvas_fullscreen(&app);
        if let Some(win) = app.get_webview_window("canvas") {
            let _ = win.show();
        }
    }
    let _ = app.emit(
        "sunday:canvas-subtitle",
        serde_json::json!({
            "text": text,
            "speaking": speaking.unwrap_or(should_show),
            "clear": clear.unwrap_or(false),
        }),
    );
    Ok(())
}

#[command]
pub async fn dispatch_tts_line(
    app: tauri::AppHandle,
    line: Option<i64>,
    text: Option<String>,
    flush: Option<bool>,
    reset: Option<bool>,
) -> Result<(), String> {
    let _ = app.emit(
        "sunday:tts-line",
        serde_json::json!({
            "line": line,
            "text": text,
            "flush": flush.unwrap_or(false),
            "reset": reset.unwrap_or(false),
        }),
    );
    Ok(())
}

#[command]
pub async fn show_dock_window(app: tauri::AppHandle) -> Result<(), String> {
    position_dock_right_edge(&app);
    if let Some(win) = app.get_webview_window("dock") {
        let _ = win.show();
    }
    Ok(())
}

#[command]
pub async fn hide_dock_window(app: tauri::AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("dock") {
        let _ = win.hide();
    }
    Ok(())
}
