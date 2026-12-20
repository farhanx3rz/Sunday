use std::time::Instant;

use serde::Serialize;
use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationCondition, TreeScope_Descendants,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ButtonControlTypeId,
    UIA_CheckBoxControlTypeId, UIA_ComboBoxControlTypeId, UIA_ControlTypePropertyId,
    UIA_DocumentControlTypeId, UIA_EditControlTypeId, UIA_HyperlinkControlTypeId,
    UIA_IsEnabledPropertyId, UIA_IsOffscreenPropertyId, UIA_ListItemControlTypeId,
    UIA_MenuItemControlTypeId, UIA_NamePropertyId, UIA_RadioButtonControlTypeId,
    UIA_SplitButtonControlTypeId, UIA_TabItemControlTypeId, UIA_TreeItemControlTypeId,
    UIA_CONTROLTYPE_ID,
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

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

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
