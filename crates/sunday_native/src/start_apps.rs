use std::collections::HashMap;
use std::path::Path;
use std::time::Instant;

use serde::Serialize;
use windows::core::{GUID, PWSTR};
use windows::Win32::Foundation::PROPERTYKEY;
use windows::Win32::System::Com::StructuredStorage::PropVariantToStringAlloc;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::UI::Shell::PropertiesSystem::IPropertyStore;
use windows::Win32::UI::Shell::{
    BHID_EnumItems, BHID_PropertyStore, FOLDERID_AppsFolder, IEnumShellItems, IShellItem,
    SHGetKnownFolderItem, KF_FLAG_DEFAULT, SIGDN_NORMALDISPLAY,
};

use crate::ComGuard;

#[derive(Serialize)]
struct StartAppEntry {
    name: String,
    kind: &'static str,
    target: String,
}

#[derive(Serialize)]
struct StartAppsResponse {
    ok: bool,
    apps: Vec<StartAppEntry>,
    elapsed_ms: f64,
}

// PKEY_AppUserModel_ID: {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}, pid 5
const PKEY_APPUSERMODEL_ID: PROPERTYKEY = PROPERTYKEY {
    fmtid: GUID::from_u128(0x9F4C2855_9F79_4B39_A8D0_E1D42DE1D5F3),
    pid: 5,
};

fn walk_lnk_dir(dir: &Path, entries: &mut HashMap<String, StartAppEntry>) {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return;
    };
    for ent in rd.flatten() {
        let path = ent.path();
        let Ok(ft) = ent.file_type() else {
            continue;
        };
        if ft.is_dir() {
            walk_lnk_dir(&path, entries);
        } else if ft.is_file() {
            let is_lnk = path
                .extension()
                .and_then(|e| e.to_str())
                .map(|e| e.eq_ignore_ascii_case("lnk"))
                .unwrap_or(false);
            if !is_lnk {
                continue;
            }
            let Some(stem_raw) = path.file_stem().and_then(|s| s.to_str()) else {
                continue;
            };
            let stem = stem_raw.trim();
            if stem.is_empty() {
                continue;
            }
            let low = stem.to_lowercase();
            if low.contains("uninstall") || low.contains("uninst") {
                continue;
            }
            entries.entry(low).or_insert_with(|| StartAppEntry {
                name: stem.to_string(),
                kind: "lnk",
                target: path.to_string_lossy().to_string(),
            });
        }
    }
}

fn collect_uwp_apps(entries: &mut HashMap<String, StartAppEntry>) {
    let Ok(_com) = ComGuard::init_mta() else {
        return;
    };
    let Ok(apps_folder): Result<IShellItem, _> =
        (unsafe { SHGetKnownFolderItem(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None) })
    else {
        return;
    };
    let Ok(enum_items): Result<IEnumShellItems, _> =
        (unsafe { apps_folder.BindToHandler(None, &BHID_EnumItems) })
    else {
        return;
    };

    let mut batch: [Option<IShellItem>; 1] = [None];
    let mut fetched = 0u32;
    while unsafe { enum_items.Next(&mut batch, Some(&mut fetched)) }.is_ok() && fetched == 1 {
        let Some(item) = batch[0].take() else {
            continue;
        };
        let Ok(name_pwstr) = (unsafe { item.GetDisplayName(SIGDN_NORMALDISPLAY) }) else {
            continue;
        };
        let name = unsafe { name_pwstr.to_string() }.unwrap_or_default();
        unsafe { CoTaskMemFree(Some(name_pwstr.0 as *const _)) };
        let name = name.trim().to_string();
        if name.is_empty() {
            continue;
        }
        let low = name.to_lowercase();
        if low.contains("uninstall") || low.contains("uninst") {
            continue;
        }

        let Ok(prop_store): Result<IPropertyStore, _> =
            (unsafe { item.BindToHandler(None, &BHID_PropertyStore) })
        else {
            continue;
        };
        let Ok(pv) = (unsafe { prop_store.GetValue(&PKEY_APPUSERMODEL_ID) }) else {
            continue;
        };
        let app_id = unsafe { PropVariantToStringAlloc(&pv) }
            .ok()
            .and_then(|pw: PWSTR| unsafe {
                let s = pw.to_string().ok();
                CoTaskMemFree(Some(pw.0 as *const _));
                s
            })
            .unwrap_or_default();
        let app_id = app_id.trim().to_string();
        if app_id.is_empty() {
            continue;
        }

        entries.entry(low).or_insert(StartAppEntry {
            name,
            kind: "uwp",
            target: app_id,
        });
    }
}

pub fn index_start_apps_json_impl() -> String {
    let t0 = Instant::now();
    let mut entries: HashMap<String, StartAppEntry> = HashMap::new();

    if let Ok(appdata) = std::env::var("APPDATA") {
        walk_lnk_dir(
            &Path::new(&appdata).join(r"Microsoft\Windows\Start Menu\Programs"),
            &mut entries,
        );
    }
    if let Ok(progdata) = std::env::var("PROGRAMDATA") {
        walk_lnk_dir(
            &Path::new(&progdata).join(r"Microsoft\Windows\Start Menu\Programs"),
            &mut entries,
        );
    }
    if let Ok(userprof) = std::env::var("USERPROFILE") {
        walk_lnk_dir(&Path::new(&userprof).join("Desktop"), &mut entries);
    }
    if let Ok(pubdir) = std::env::var("PUBLIC") {
        walk_lnk_dir(&Path::new(&pubdir).join("Desktop"), &mut entries);
    }

    collect_uwp_apps(&mut entries);

    let apps: Vec<StartAppEntry> = entries.into_values().collect();
    let resp = StartAppsResponse {
        ok: true,
        apps,
        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
    };
    serde_json::to_string(&resp)
        .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_index_start_apps_returns_entries() {
        let raw = index_start_apps_json_impl();
        let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["ok"], true, "start_apps failed: {raw}");
        assert!(!v["apps"].as_array().unwrap().is_empty());
    }
}
