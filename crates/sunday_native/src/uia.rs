use std::time::Instant;

use serde::Serialize;
use windows::core::Interface;
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::{
    CUIAutomation, CUIAutomation8, IUIAutomation, IUIAutomation2, IUIAutomationCondition,
    IUIAutomationElement, IUIAutomationTextPattern, TreeScope_Descendants,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ButtonControlTypeId,
    UIA_CheckBoxControlTypeId, UIA_ComboBoxControlTypeId, UIA_ControlTypePropertyId,
    UIA_DocumentControlTypeId, UIA_EditControlTypeId, UIA_HyperlinkControlTypeId,
    UIA_IsEnabledPropertyId, UIA_IsOffscreenPropertyId, UIA_IsReadOnlyAttributeId,
    UIA_IsTextPatternAvailablePropertyId, UIA_ListItemControlTypeId, UIA_MenuItemControlTypeId,
    UIA_NamePropertyId, UIA_RadioButtonControlTypeId, UIA_SplitButtonControlTypeId,
    UIA_TabItemControlTypeId, UIA_TextPatternId, UIA_TreeItemControlTypeId,
    UIA_ValueIsReadOnlyPropertyId, UiaGetReservedNotSupportedValue, UIA_CONTROLTYPE_ID,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetGUIThreadInfo, GetWindowLongW, GUITHREADINFO, GWL_STYLE,
};

use crate::ComGuard;

#[derive(Serialize)]
struct UiaControlOut {
    name: String,
    control_type: &'static str,
    center: [i32; 2],
    rect: [i32; 4],
    offscreen: bool,
    enabled: bool,
    automation_id: String,
}

#[derive(Serialize)]
struct UiaTabOut {
    name: String,
    control_type: &'static str,
    center: [i32; 2],
    rect: [i32; 4],
}

#[derive(Serialize)]
struct UiaSnapshotResponse {
    ok: bool,
    tabs: Vec<UiaTabOut>,
    controls: Vec<UiaControlOut>,
    elapsed_ms: f64,
}

fn control_type_name(id: UIA_CONTROLTYPE_ID) -> Option<&'static str> {
    if id == UIA_ButtonControlTypeId {
        Some("Button")
    } else if id == UIA_HyperlinkControlTypeId {
        Some("Hyperlink")
    } else if id == UIA_TabItemControlTypeId {
        Some("TabItem")
    } else if id == UIA_MenuItemControlTypeId {
        Some("MenuItem")
    } else if id == UIA_EditControlTypeId {
        Some("Edit")
    } else if id == UIA_ListItemControlTypeId {
        Some("ListItem")
    } else if id == UIA_CheckBoxControlTypeId {
        Some("CheckBox")
    } else if id == UIA_RadioButtonControlTypeId {
        Some("RadioButton")
    } else if id == UIA_ComboBoxControlTypeId {
        Some("ComboBox")
    } else if id == UIA_TreeItemControlTypeId {
        Some("TreeItem")
    } else if id == UIA_SplitButtonControlTypeId {
        Some("SplitButton")
    } else if id == UIA_DocumentControlTypeId {
        Some("Document")
    } else {
        None
    }
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    if s.chars().count() <= max_chars {
        s.to_string()
    } else {
        s.chars().take(max_chars).collect()
    }
}

pub fn uia_snapshot_json_impl(
    hwnd: isize,
    max_controls: u32,
    max_tabs: u32,
    win_rect: Option<[i32; 4]>,
    tabs_only: bool,
) -> String {
    let t0 = Instant::now();
    if hwnd == 0 {
        return serde_json::json!({"ok": false, "error": "null_hwnd"}).to_string();
    }
    match run_uia_snapshot(hwnd, max_controls, max_tabs, win_rect, tabs_only) {
        Ok((tabs, controls)) => {
            let resp = UiaSnapshotResponse {
                ok: true,
                tabs,
                controls,
                elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            };
            serde_json::to_string(&resp)
                .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
        }
        Err(err) => serde_json::json!({"ok": false, "error": err}).to_string(),
    }
}

fn run_uia_snapshot(
    hwnd: isize,
    max_controls: u32,
    max_tabs: u32,
    win_rect: Option<[i32; 4]>,
    tabs_only: bool,
) -> Result<(Vec<UiaTabOut>, Vec<UiaControlOut>), String> {
    let _com = ComGuard::init_mta()?;

    let uia: IUIAutomation = unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) }
        .map_err(|e| format!("CoCreateInstance(CUIAutomation): {e}"))?;

    let root = unsafe { uia.ElementFromHandle(HWND(hwnd as *mut _)) }
        .map_err(|e| format!("ElementFromHandle: {e}"))?;

    let cr = unsafe { uia.CreateCacheRequest() }.map_err(|e| format!("CreateCacheRequest: {e}"))?;
    unsafe {
        cr.AddProperty(UIA_NamePropertyId)
            .map_err(|e| format!("AddProperty Name: {e}"))?;
        cr.AddProperty(UIA_BoundingRectanglePropertyId)
            .map_err(|e| format!("AddProperty Rect: {e}"))?;
        if !tabs_only {
            cr.AddProperty(UIA_ControlTypePropertyId)
                .map_err(|e| format!("AddProperty ControlType: {e}"))?;
            cr.AddProperty(UIA_IsOffscreenPropertyId)
                .map_err(|e| format!("AddProperty IsOffscreen: {e}"))?;
            cr.AddProperty(UIA_IsEnabledPropertyId)
                .map_err(|e| format!("AddProperty IsEnabled: {e}"))?;
            cr.AddProperty(UIA_AutomationIdPropertyId)
                .map_err(|e| format!("AddProperty AutomationId: {e}"))?;
        }
    }

    let cond: IUIAutomationCondition = if tabs_only {
        let v = VARIANT::from(UIA_TabItemControlTypeId.0);
        unsafe { uia.CreatePropertyCondition(UIA_ControlTypePropertyId, &v) }
            .map_err(|e| format!("CreatePropertyCondition(TabItem): {e}"))?
    } else {
        let type_ids = [
            UIA_ButtonControlTypeId,
            UIA_HyperlinkControlTypeId,
            UIA_TabItemControlTypeId,
            UIA_MenuItemControlTypeId,
            UIA_EditControlTypeId,
            UIA_ListItemControlTypeId,
            UIA_CheckBoxControlTypeId,
            UIA_RadioButtonControlTypeId,
            UIA_ComboBoxControlTypeId,
            UIA_TreeItemControlTypeId,
            UIA_SplitButtonControlTypeId,
            UIA_DocumentControlTypeId,
        ];
        let mut combined: Option<IUIAutomationCondition> = None;
        for tid in type_ids {
            let v = VARIANT::from(tid.0);
            let c = unsafe { uia.CreatePropertyCondition(UIA_ControlTypePropertyId, &v) }
                .map_err(|e| format!("CreatePropertyCondition: {e}"))?;
            combined = Some(match combined {
                None => c,
                Some(prev) => unsafe { uia.CreateOrCondition(&prev, &c) }
                    .map_err(|e| format!("CreateOrCondition: {e}"))?,
            });
        }
        combined.ok_or_else(|| "empty_condition".to_string())?
    };

    let arr = unsafe { root.FindAllBuildCache(TreeScope_Descendants, &cond, &cr) }
        .map_err(|e| format!("FindAllBuildCache: {e}"))?;
    let count = unsafe { arr.Length() }.map_err(|e| format!("arr.Length: {e}"))?;

    let mut tabs: Vec<UiaTabOut> = Vec::new();
    let mut controls: Vec<UiaControlOut> = Vec::new();

    for idx in 0..count {
        if tabs_only && max_tabs > 0 && tabs.len() >= max_tabs as usize {
            break;
        }
        if !tabs_only
            && (max_controls == 0 || controls.len() >= max_controls as usize)
            && (max_tabs == 0 || tabs.len() >= max_tabs as usize)
        {
            break;
        }

        let Ok(el) = (unsafe { arr.GetElement(idx) }) else {
            continue;
        };
        let Ok(name_bstr) = (unsafe { el.CachedName() }) else {
            continue;
        };
        let name = name_bstr.to_string().trim().to_string();
        if name.is_empty() {
            continue;
        }
        let Ok(rect) = (unsafe { el.CachedBoundingRectangle() }) else {
            continue;
        };
        let left = rect.left as i32;
        let top = rect.top as i32;
        let right = rect.right as i32;
        let bottom = rect.bottom as i32;
        if right <= left || bottom <= top {
            continue;
        }
        let cx = (left + right) / 2;
        let cy = (top + bottom) / 2;
        if cx <= 0 && cy <= 0 {
            continue;
        }

        if tabs_only {
            tabs.push(UiaTabOut {
                name: truncate_chars(&name, 120),
                control_type: "TabItem",
                center: [cx, cy],
                rect: [left, top, right, bottom],
            });
            continue;
        }

        let Ok(ctype_id) = (unsafe { el.CachedControlType() }) else {
            continue;
        };
        let Some(ctype) = control_type_name(ctype_id) else {
            continue;
        };

        if ctype_id == UIA_TabItemControlTypeId && max_tabs > 0 && tabs.len() < max_tabs as usize {
            tabs.push(UiaTabOut {
                name: truncate_chars(&name, 120),
                control_type: "TabItem",
                center: [cx, cy],
                rect: [left, top, right, bottom],
            });
        }

        if max_controls > 0 && controls.len() < max_controls as usize {
            let is_offscreen = unsafe { el.CachedIsOffscreen() }
                .map(|b| b.as_bool())
                .unwrap_or(false);
            let is_enabled = unsafe { el.CachedIsEnabled() }
                .map(|b| b.as_bool())
                .unwrap_or(true);
            if is_offscreen || !is_enabled {
                continue;
            }
            if let Some([wl, wt, wr, wb]) = win_rect {
                if cx < wl - 8 || cx > wr + 8 || cy < wt - 8 || cy > wb + 8 {
                    continue;
                }
            }
            let auto_id = unsafe { el.CachedAutomationId() }
                .map(|b| truncate_chars(b.to_string().trim(), 80))
                .unwrap_or_default();

            controls.push(UiaControlOut {
                name: truncate_chars(&name, 120),
                control_type: ctype,
                center: [cx, cy],
                rect: [left, top, right, bottom],
                offscreen: false,
                enabled: true,
                automation_id: auto_id,
            });
        }
    }

    tabs.sort_by_key(|t| (t.rect[1].div_euclid(40), t.rect[0]));
    Ok((tabs, controls))
}

#[derive(Serialize)]
struct TextFocusProbeResponse {
    ok: bool,
    available: bool,
    is_password: bool,
    is_writable: bool,
    is_editable_text: bool,
    control_type: String,
    automation_id: String,
    name: String,
    rect: Option<[i32; 4]>,
    elapsed_ms: f64,
}

fn control_type_label(id: UIA_CONTROLTYPE_ID) -> String {
    if let Some(s) = control_type_name(id) {
        return s.to_string();
    }
    if id == UIA_CONTROLTYPE_ID(50030) {
        "Window".to_string()
    } else if id == UIA_CONTROLTYPE_ID(50032) {
        "Pane".to_string()
    } else if id == UIA_CONTROLTYPE_ID(50020) {
        "Text".to_string()
    } else {
        format!("Type({})", id.0)
    }
}

fn variant_bool(v: &VARIANT) -> Option<bool> {
    if let Ok(b) = bool::try_from(v) {
        return Some(b);
    }
    None
}

pub fn probe_text_focus_json_impl(timeout_ms: u32) -> String {
    let t0 = Instant::now();
    let clamped_ms = timeout_ms.clamp(20, 500);
    match run_probe_text_focus(clamped_ms) {
        Ok(mut resp) => {
            resp.elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            serde_json::to_string(&resp)
                .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
        }
        Err(err) => serde_json::json!({"ok": false, "error": err}).to_string(),
    }
}

fn run_probe_text_focus(timeout_ms: u32) -> Result<TextFocusProbeResponse, String> {
    let _com = ComGuard::init_mta()?;

    let uia: IUIAutomation = if let Ok(uia2) =
        unsafe { CoCreateInstance::<_, IUIAutomation2>(&CUIAutomation8, None, CLSCTX_INPROC_SERVER) }
    {
        unsafe {
            let _ = uia2.SetConnectionTimeout(timeout_ms);
            let _ = uia2.SetTransactionTimeout(timeout_ms);
        }
        uia2.cast().map_err(|e| format!("cast IUIAutomation: {e}"))?
    } else {
        unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) }
            .map_err(|e| format!("CoCreateInstance(CUIAutomation): {e}"))?
    };

    let mut element: Option<IUIAutomationElement> = unsafe { uia.GetFocusedElement() }.ok();
    if element.is_none() {
        let mut gti = GUITHREADINFO {
            cbSize: std::mem::size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        if unsafe { GetGUIThreadInfo(0, &mut gti) }.is_ok() && !gti.hwndFocus.0.is_null() {
            element = unsafe { uia.ElementFromHandle(gti.hwndFocus) }.ok();
        }
    }

    let Some(el) = element else {
        return Ok(TextFocusProbeResponse {
            ok: true,
            available: false,
            is_password: false,
            is_writable: false,
            is_editable_text: false,
            control_type: String::new(),
            automation_id: String::new(),
            name: String::new(),
            rect: None,
            elapsed_ms: 0.0,
        });
    };

    let ctype_id = unsafe { el.CurrentControlType() }.unwrap_or(UIA_CONTROLTYPE_ID(0));
    let mut is_password = unsafe { el.CurrentIsPassword() }
        .map(|b| b.as_bool())
        .unwrap_or(false);

    let mut win32_readonly = false;
    if let Ok(native_hwnd) = unsafe { el.CurrentNativeWindowHandle() } {
        if !native_hwnd.0.is_null() {
            let style = unsafe { GetWindowLongW(native_hwnd, GWL_STYLE) } as u32;
            if (style & 0x0020) != 0 {
                is_password = true; // ES_PASSWORD
            }
            if (style & 0x0800) != 0 {
                win32_readonly = true; // ES_READONLY
            }
        }
    }

    let has_text_pattern = unsafe { el.GetCurrentPropertyValue(UIA_IsTextPatternAvailablePropertyId) }
        .ok()
        .and_then(|v| variant_bool(&v))
        .unwrap_or(false);

    let ro_var = unsafe { el.GetCurrentPropertyValueEx(UIA_ValueIsReadOnlyPropertyId, true) };
    let mut is_writable = false;
    if let Ok(ref v) = ro_var {
        if let Some(ro) = variant_bool(v) {
            is_writable = !ro;
        } else if has_text_pattern {
            if let Ok(not_supported) = unsafe { UiaGetReservedNotSupportedValue() } {
                let is_ns = windows::core::IUnknown::try_from(v)
                    .map(|unk| unk.as_raw() == not_supported.as_raw())
                    .unwrap_or(false);
                if is_ns {
                    if let Ok(tp) = unsafe { el.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId) } {
                        if let Ok(range) = unsafe { tp.DocumentRange() } {
                            if let Ok(attr) = unsafe { range.GetAttributeValue(UIA_IsReadOnlyAttributeId) } {
                                if let Some(ro_attr) = variant_bool(&attr) {
                                    is_writable = !ro_attr;
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    if win32_readonly {
        is_writable = false;
    }

    let is_text_control = ctype_id == UIA_EditControlTypeId
        || ctype_id == UIA_ComboBoxControlTypeId
        || (ctype_id == UIA_DocumentControlTypeId && has_text_pattern);

    let is_editable_text = is_password || (is_text_control && is_writable);

    let rect = unsafe { el.CurrentBoundingRectangle() }
        .ok()
        .and_then(|r| {
            let l = r.left as i32;
            let t = r.top as i32;
            let rr = r.right as i32;
            let b = r.bottom as i32;
            if rr > l && b > t {
                Some([l, t, rr, b])
            } else {
                None
            }
        });

    let automation_id = unsafe { el.CurrentAutomationId() }
        .map(|b| truncate_chars(b.to_string().trim(), 120))
        .unwrap_or_default();
    let name = if is_password {
        String::new()
    } else {
        unsafe { el.CurrentName() }
            .map(|b| truncate_chars(b.to_string().trim(), 160))
            .unwrap_or_default()
    };

    Ok(TextFocusProbeResponse {
        ok: true,
        available: true,
        is_password,
        is_writable,
        is_editable_text,
        control_type: control_type_label(ctype_id),
        automation_id,
        name,
        rect,
        elapsed_ms: 0.0,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    #[test]
    fn test_probe_text_focus_returns_ok() {
        let raw = probe_text_focus_json_impl(80);
        let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["ok"], true, "probe_text_focus failed: {raw}");
    }

    #[test]
    fn test_uia_snapshot_on_foreground_window() {
        let hwnd = unsafe { GetForegroundWindow() }.0 as isize;
        if hwnd != 0 {
            let raw = uia_snapshot_json_impl(hwnd, 50, 20, None, false);
            let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
            assert_eq!(v["ok"], true, "uia snapshot failed: {raw}");
        }
    }
}
