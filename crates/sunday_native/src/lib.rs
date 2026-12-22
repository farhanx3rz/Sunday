use std::ffi::{CStr, CString};
use std::os::raw::c_char;
use std::panic::{catch_unwind, AssertUnwindSafe};

pub mod capture;
pub mod dxgi;
pub mod ocr;
pub mod start_apps;
pub mod uia;

use windows::core::HRESULT;
use windows::Win32::Foundation::{RPC_E_CHANGED_MODE, S_FALSE, S_OK};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_MULTITHREADED};

pub(crate) struct ComGuard {
    should_uninit: bool,
}

impl ComGuard {
    pub(crate) fn init_mta() -> Result<Self, String> {
        let hr: HRESULT = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        if hr == S_OK || hr == S_FALSE {
            Ok(Self {
                should_uninit: true,
            })
        } else if hr == RPC_E_CHANGED_MODE {
            Ok(Self {
                should_uninit: false,
            })
        } else {
            Err(format!("CoInitializeEx failed: 0x{:08X}", hr.0 as u32))
        }
    }
}

impl Drop for ComGuard {
    fn drop(&mut self) {
        if self.should_uninit {
            unsafe { CoUninitialize() };
        }
    }
}

fn to_c_string(s: String) -> *mut c_char {
    let sanitized = if s.contains('\0') {
        s.replace('\0', "")
    } else {
        s
    };
    match CString::new(sanitized) {
        Ok(cs) => cs.into_raw(),
        Err(_) => CString::new(r#"{"ok":false,"error":"cstring_encode_failed"}"#)
            .unwrap()
            .into_raw(),
    }
}

fn err_json(msg: &str) -> String {
    serde_json::json!({
        "ok": false,
        "error": msg
    })
    .to_string()
}

#[no_mangle]
pub extern "C" fn sunday_native_version() -> *mut c_char {
    to_c_string(env!("CARGO_PKG_VERSION").to_string())
}

#[no_mangle]
pub extern "C" fn sunday_free_str(ptr: *mut c_char) {
    if !ptr.is_null() {
        unsafe {
            let _ = CString::from_raw(ptr);
        }
    }
}

#[no_mangle]
pub extern "C" fn sunday_capture_screen_json(
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    max_width: i32,
    orb_l: i32,
    orb_t: i32,
    orb_r: i32,
    orb_b: i32,
    quality: u8,
) -> *mut c_char {
    let res = catch_unwind(AssertUnwindSafe(|| {
        capture::capture_screen_json_impl(
            left, top, width, height, max_width, orb_l, orb_t, orb_r, orb_b, quality,
        )
    }));
    match res {
        Ok(json_str) => to_c_string(json_str),
        Err(_) => to_c_string(err_json("panic_in_capture")),
    }
}

#[no_mangle]
pub extern "C" fn sunday_capture_delta_json(
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    max_width: i32,
    orb_l: i32,
    orb_t: i32,
    orb_r: i32,
    orb_b: i32,
    quality: u8,
    prev_dhash: u64,
    has_prev_dhash: i32,
    timeout_ms: u32,
    force_encode: i32,
) -> *mut c_char {
    let res = catch_unwind(AssertUnwindSafe(|| {
        dxgi::capture_delta_json_impl(
            left,
            top,
            width,
            height,
            max_width,
            orb_l,
            orb_t,
            orb_r,
            orb_b,
            quality,
            prev_dhash,
            has_prev_dhash != 0,
            timeout_ms,
            force_encode != 0,
        )
    }));
    match res {
        Ok(json_str) => to_c_string(json_str),
        Err(_) => to_c_string(err_json("panic_in_dxgi_capture")),
    }
}

#[no_mangle]
pub extern "C" fn sunday_winrt_ocr_json(data_ptr: *const u8, data_len: usize) -> *mut c_char {
    let res = catch_unwind(AssertUnwindSafe(|| {
        if data_ptr.is_null() || data_len == 0 {
            return err_json("empty_image_bytes");
        }
        let slice = unsafe { std::slice::from_raw_parts(data_ptr, data_len) };
        ocr::winrt_ocr_json_impl(slice)
    }));
    match res {
        Ok(json_str) => to_c_string(json_str),
        Err(_) => to_c_string(err_json("panic_in_ocr")),
    }
}

#[no_mangle]
pub extern "C" fn sunday_uia_snapshot_json(
    hwnd: isize,
    max_controls: u32,
    max_tabs: u32,
    win_l: i32,
    win_t: i32,
    win_r: i32,
    win_b: i32,
    has_win_rect: i32,
    tabs_only: i32,
) -> *mut c_char {
    let res = catch_unwind(AssertUnwindSafe(|| {
        let rect = if has_win_rect != 0 {
            Some([win_l, win_t, win_r, win_b])
        } else {
            None
        };
        uia::uia_snapshot_json_impl(hwnd, max_controls, max_tabs, rect, tabs_only != 0)
    }));
    match res {
        Ok(json_str) => to_c_string(json_str),
        Err(_) => to_c_string(err_json("panic_in_uia")),
    }
}

#[no_mangle]
pub extern "C" fn sunday_index_start_apps_json() -> *mut c_char {
    let res = catch_unwind(AssertUnwindSafe(start_apps::index_start_apps_json_impl));
    match res {
        Ok(json_str) => to_c_string(json_str),
        Err(_) => to_c_string(err_json("panic_in_start_apps")),
    }
}

#[allow(dead_code)]
pub(crate) fn cstr_to_str<'a>(ptr: *const c_char) -> Option<&'a str> {
    if ptr.is_null() {
        return None;
    }
    unsafe { CStr::from_ptr(ptr) }.to_str().ok()
}
