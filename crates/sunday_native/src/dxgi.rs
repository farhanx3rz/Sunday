use std::sync::{mpsc, Mutex, OnceLock};
use std::time::Instant;

use base64::{engine::general_purpose::STANDARD as BASE64_STD, Engine as _};
use serde::Serialize;
use windows::core::Interface;
use windows::Win32::Foundation::{HMODULE, RECT};
use windows::Win32::Graphics::Direct3D::D3D_DRIVER_TYPE_UNKNOWN;
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D,
    D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAPPED_SUBRESOURCE,
    D3D11_MAP_READ, D3D11_SDK_VERSION, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, IDXGIFactory1, IDXGIOutput1, IDXGIOutputDuplication, IDXGIResource,
    DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO,
};

use crate::capture::{
    capture_gdi_bgra, compute_dhash_pair_from_bgra, downsample_bgra_bilinear, encode_bgra_to_jpeg,
};

#[derive(Serialize)]
struct DeltaCaptureResponse {
    ok: bool,
    backend: &'static str,
    changed: bool,
    width: i32,
    height: i32,
    dhash: u64,
    dhash_hex: String,
    dhash_distance: u32,
    dirty_rects: Vec<[i32; 4]>,
    jpeg_b64: String,
    elapsed_ms: f64,
}

struct CaptureReq {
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
    has_prev_dhash: bool,
    timeout_ms: u32,
    force_encode: bool,
    reply: mpsc::Sender<String>,
}

struct RawCaptureReq {
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    timeout_ms: u32,
    reply: mpsc::Sender<Result<(Vec<u8>, &'static str), String>>,
}

enum WorkerCmd {
    Delta(CaptureReq),
    Raw(RawCaptureReq),
}

struct DxgiState {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    duplication: IDXGIOutputDuplication,
    staging: Option<ID3D11Texture2D>,
    staging_w: u32,
    staging_h: u32,
    output_rect: RECT,
}

struct WorkerState {
    dxgi: Option<DxgiState>,
    last_bgra: Option<Vec<u8>>,
    last_raw_bgra: Option<Vec<u8>>,
    last_left: i32,
    last_top: i32,
    last_raw_w: i32,
    last_raw_h: i32,
    last_dhash: u64,
    last_dhash_hex: String,
    last_out_w: i32,
    last_out_h: i32,
    has_last: bool,
}

impl WorkerState {
    fn new() -> Self {
        Self {
            dxgi: None,
            last_bgra: None,
            last_raw_bgra: None,
            last_left: 0,
            last_top: 0,
            last_raw_w: 0,
            last_raw_h: 0,
            last_dhash: 0,
            last_dhash_hex: "0000000000000000".to_string(),
            last_out_w: 0,
            last_out_h: 0,
            has_last: false,
        }
    }
}

static WORKER_TX: OnceLock<Mutex<mpsc::Sender<WorkerCmd>>> = OnceLock::new();

fn get_worker_tx() -> &'static Mutex<mpsc::Sender<WorkerCmd>> {
    WORKER_TX.get_or_init(|| {
        let (tx, rx) = mpsc::channel::<WorkerCmd>();
        std::thread::Builder::new()
            .name("sunday-dxgi-capture".to_string())
            .spawn(move || {
                let mut state = WorkerState::new();
                while let Ok(cmd) = rx.recv() {
                    match cmd {
                        WorkerCmd::Delta(req) => {
                            let out = handle_capture_req(&mut state, &req);
                            let _ = req.reply.send(out);
                        }
                        WorkerCmd::Raw(req) => {
                            let out = handle_raw_capture_req(&mut state, &req);
                            let _ = req.reply.send(out);
                        }
                    }
                }
            })
            .expect("spawn sunday-dxgi-capture thread");
        Mutex::new(tx)
    })
}

fn init_dxgi_for_rect(left: i32, top: i32, width: i32, height: i32) -> Result<DxgiState, String> {
    unsafe {
        let factory: IDXGIFactory1 =
            CreateDXGIFactory1().map_err(|e| format!("CreateDXGIFactory1: {e}"))?;
        let cx = left + width / 2;
        let cy = top + height / 2;

        let mut chosen_adapter = None;
        let mut chosen_output = None;
        let mut chosen_rect = RECT::default();

        let mut a_idx = 0u32;
        while let Ok(adapter) = factory.EnumAdapters1(a_idx) {
            let mut o_idx = 0u32;
            while let Ok(output) = adapter.EnumOutputs(o_idx) {
                if let Ok(desc) = output.GetDesc() {
                    let r = desc.DesktopCoordinates;
                    let contains = cx >= r.left && cx < r.right && cy >= r.top && cy < r.bottom;
                    if contains || chosen_output.is_none() {
                        chosen_adapter = Some(adapter.clone());
                        chosen_output = Some(output.clone());
                        chosen_rect = r;
                        if contains {
                            break;
                        }
                    }
                }
                o_idx += 1;
            }
            if chosen_output.is_some()
                && cx >= chosen_rect.left
                && cx < chosen_rect.right
                && cy >= chosen_rect.top
                && cy < chosen_rect.bottom
            {
                break;
            }
            a_idx += 1;
        }

        let adapter = chosen_adapter.ok_or_else(|| "no_dxgi_adapter".to_string())?;
        let output = chosen_output.ok_or_else(|| "no_dxgi_output".to_string())?;
        let output1: IDXGIOutput1 = output.cast().map_err(|e| format!("cast IDXGIOutput1: {e}"))?;

        let mut device: Option<ID3D11Device> = None;
        let mut context: Option<ID3D11DeviceContext> = None;
        D3D11CreateDevice(
            &adapter,
            D3D_DRIVER_TYPE_UNKNOWN,
            HMODULE::default(),
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            None,
            D3D11_SDK_VERSION,
            Some(&mut device),
            None,
            Some(&mut context),
        )
        .map_err(|e| format!("D3D11CreateDevice: {e}"))?;

        let device = device.ok_or_else(|| "null_d3d11_device".to_string())?;
        let context = context.ok_or_else(|| "null_d3d11_context".to_string())?;
        let duplication = output1
            .DuplicateOutput(&device)
            .map_err(|e| format!("DuplicateOutput: {e}"))?;

        Ok(DxgiState {
            device,
            context,
            duplication,
            staging: None,
            staging_w: 0,
            staging_h: 0,
            output_rect: chosen_rect,
        })
    }
}

enum DxgiGrabOutcome {
    Frame {
        bgra: Vec<u8>,
        dirty_rects: Vec<[i32; 4]>,
    },
    UnchangedTimeout,
    AccessLost,
    Fatal(#[allow(dead_code)] String),
}

fn try_dxgi_grab_rect(
    dx: &mut DxgiState,
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    timeout_ms: u32,
) -> DxgiGrabOutcome {
    unsafe {
        let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
        let mut desktop_res: Option<IDXGIResource> = None;
        let hr = dx
            .duplication
            .AcquireNextFrame(timeout_ms, &mut frame_info, &mut desktop_res);

        if let Err(e) = hr {
            if e.code() == DXGI_ERROR_WAIT_TIMEOUT {
                return DxgiGrabOutcome::UnchangedTimeout;
            }
            if e.code() == DXGI_ERROR_ACCESS_LOST {
                return DxgiGrabOutcome::AccessLost;
            }
            return DxgiGrabOutcome::Fatal(format!("AcquireNextFrame: {e}"));
        }

        // Always release the DXGI frame before returning.
        struct ReleaseGuard<'a>(&'a IDXGIOutputDuplication);
        impl<'a> Drop for ReleaseGuard<'a> {
            fn drop(&mut self) {
                unsafe {
                    let _ = self.0.ReleaseFrame();
                }
            }
        }
        let _guard = ReleaseGuard(&dx.duplication);

        let mut dirty_rects: Vec<[i32; 4]> = Vec::new();
        let dirty_bytes = frame_info.TotalMetadataBufferSize;
        if dirty_bytes > 0 {
            let rect_size = std::mem::size_of::<RECT>() as u32;
            let cap = ((dirty_bytes + rect_size - 1) / rect_size) as usize;
            let mut rect_buf = vec![RECT::default(); cap.max(1)];
            let mut req_size = 0u32;
            if dx
                .duplication
                .GetFrameDirtyRects(dirty_bytes, rect_buf.as_mut_ptr(), &mut req_size)
                .is_ok()
            {
                let count = (req_size / rect_size) as usize;
                for r in rect_buf.iter().take(count) {
                    if r.right > r.left && r.bottom > r.top {
                        dirty_rects.push([r.left, r.top, r.right, r.bottom]);
                    }
                }
            }
        }

        let Some(res) = desktop_res else {
            return DxgiGrabOutcome::UnchangedTimeout;
        };
        let tex: ID3D11Texture2D = match res.cast() {
            Ok(t) => t,
            Err(e) => return DxgiGrabOutcome::Fatal(format!("cast ID3D11Texture2D: {e}")),
        };

        let mut desc = D3D11_TEXTURE2D_DESC::default();
        tex.GetDesc(&mut desc);
        let tex_w = desc.Width;
        let tex_h = desc.Height;

        if dx.staging.is_none() || dx.staging_w != tex_w || dx.staging_h != tex_h {
            let mut sdesc = D3D11_TEXTURE2D_DESC::default();
            sdesc.Width = tex_w;
            sdesc.Height = tex_h;
            sdesc.MipLevels = 1;
            sdesc.ArraySize = 1;
            sdesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
            sdesc.SampleDesc.Count = 1;
            sdesc.Usage = D3D11_USAGE_STAGING;
            sdesc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;

            let mut staging_tex: Option<ID3D11Texture2D> = None;
            if let Err(e) = dx.device.CreateTexture2D(&sdesc, None, Some(&mut staging_tex)) {
                return DxgiGrabOutcome::Fatal(format!("CreateTexture2D staging: {e}"));
            }
            dx.staging = staging_tex;
            dx.staging_w = tex_w;
            dx.staging_h = tex_h;
        }

        let Some(staging) = dx.staging.as_ref() else {
            return DxgiGrabOutcome::Fatal("missing_staging_texture".to_string());
        };
        dx.context.CopyResource(staging, &tex);

        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
        if let Err(e) = dx.context.Map(staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped)) {
            return DxgiGrabOutcome::Fatal(format!("Map staging: {e}"));
        }

        let rel_l = (left - dx.output_rect.left).clamp(0, tex_w as i32) as usize;
        let rel_t = (top - dx.output_rect.top).clamp(0, tex_h as i32) as usize;
        let copy_w = (width.max(0) as usize).min((tex_w as usize).saturating_sub(rel_l));
        let copy_h = (height.max(0) as usize).min((tex_h as usize).saturating_sub(rel_t));

        let mut out_bgra = vec![0u8; (width as usize) * (height as usize) * 4];
        let src_ptr = mapped.pData as *const u8;
        let src_pitch = mapped.RowPitch as usize;
        let dst_stride = (width as usize) * 4;
        let row_bytes = copy_w * 4;

        for y in 0..copy_h {
            let src_row = src_ptr.add((rel_t + y) * src_pitch + rel_l * 4);
            let dst_row = out_bgra.as_mut_ptr().add(y * dst_stride);
            std::ptr::copy_nonoverlapping(src_row, dst_row, row_bytes);
        }

        dx.context.Unmap(staging, 0);

        DxgiGrabOutcome::Frame {
            bgra: out_bgra,
            dirty_rects,
        }
    }
}

fn process_and_encode(
    state: &mut WorkerState,
    req: &CaptureReq,
    raw_bgra: Vec<u8>,
    backend: &'static str,
    dirty_rects: Vec<[i32; 4]>,
    t0: Instant,
) -> String {
    let (out_w, out_h, mut out_bgra) = if req.max_width > 0 && req.width > req.max_width {
        let scale = (req.max_width as f32) / (req.width as f32);
        let nw = req.max_width as usize;
        let nh = ((req.height as f32 * scale) as usize).max(1);
        (
            nw as i32,
            nh as i32,
            downsample_bgra_bilinear(&raw_bgra, req.width as usize, req.height as usize, nw, nh),
        )
    } else {
        (req.width, req.height, raw_bgra)
    };

    if req.orb_r > req.orb_l && req.orb_b > req.orb_t {
        let x1 = req.orb_l.clamp(0, out_w) as usize;
        let y1 = req.orb_t.clamp(0, out_h) as usize;
        let x2 = req.orb_r.clamp(0, out_w) as usize;
        let y2 = req.orb_b.clamp(0, out_h) as usize;
        let stride = out_w as usize;
        for y in y1..y2 {
            for x in x1..x2 {
                let off = (y * stride + x) * 4;
                out_bgra[off] = 18;
                out_bgra[off + 1] = 14;
                out_bgra[off + 2] = 12;
                out_bgra[off + 3] = 255;
            }
        }
    }

    let (dhash, dhash_hex) = compute_dhash_pair_from_bgra(&out_bgra, out_w as usize, out_h as usize);
    let dhash_distance = if req.has_prev_dhash {
        (dhash ^ req.prev_dhash).count_ones()
    } else {
        64
    };
    let changed = !req.has_prev_dhash || dhash_distance > 0 || !dirty_rects.is_empty();

    let jpeg_b64 = if req.force_encode || changed {
        match encode_bgra_to_jpeg(&out_bgra, out_w, out_h, req.quality) {
            Ok(b) => BASE64_STD.encode(&b),
            Err(e) => return serde_json::json!({"ok": false, "error": e}).to_string(),
        }
    } else {
        String::new()
    };

    state.last_bgra = Some(out_bgra);
    state.last_left = req.left;
    state.last_top = req.top;
    state.last_raw_w = req.width;
    state.last_raw_h = req.height;
    state.last_dhash = dhash;
    state.last_dhash_hex = dhash_hex.clone();
    state.last_out_w = out_w;
    state.last_out_h = out_h;
    state.has_last = true;

    let resp = DeltaCaptureResponse {
        ok: true,
        backend,
        changed,
        width: out_w,
        height: out_h,
        dhash,
        dhash_hex,
        dhash_distance,
        dirty_rects,
        jpeg_b64,
        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
    };
    serde_json::to_string(&resp).unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
}

fn ensure_dxgi_for_rect(state: &mut WorkerState, left: i32, top: i32, width: i32, height: i32) {
    let cx = left + width / 2;
    let cy = top + height / 2;
    let needs_reinit = match state.dxgi.as_ref() {
        None => true,
        Some(dx) => {
            let r = dx.output_rect;
            !(cx >= r.left && cx < r.right && cy >= r.top && cy < r.bottom)
        }
    };
    if needs_reinit {
        state.dxgi = init_dxgi_for_rect(left, top, width, height).ok();
    }
}

fn handle_capture_req(state: &mut WorkerState, req: &CaptureReq) -> String {
    let t0 = Instant::now();
    if req.width <= 0 || req.height <= 0 {
        return serde_json::json!({"ok": false, "error": "invalid_dimensions"}).to_string();
    }

    ensure_dxgi_for_rect(state, req.left, req.top, req.width, req.height);

    let mut dxgi_grab: Option<DxgiGrabOutcome> = None;
    if let Some(dx) = state.dxgi.as_mut() {
        dxgi_grab = Some(try_dxgi_grab_rect(
            dx,
            req.left,
            req.top,
            req.width,
            req.height,
            req.timeout_ms,
        ));
    }

    if matches!(dxgi_grab, Some(DxgiGrabOutcome::AccessLost)) {
        state.dxgi = init_dxgi_for_rect(req.left, req.top, req.width, req.height).ok();
        if let Some(dx) = state.dxgi.as_mut() {
            dxgi_grab = Some(try_dxgi_grab_rect(
                dx,
                req.left,
                req.top,
                req.width,
                req.height,
                req.timeout_ms,
            ));
        }
    }

    match dxgi_grab {
        Some(DxgiGrabOutcome::Frame { bgra, dirty_rects }) => {
            return process_and_encode(state, req, bgra, "dxgi", dirty_rects, t0);
        }
        Some(DxgiGrabOutcome::UnchangedTimeout) => {
            if state.has_last
                && state.last_left == req.left
                && state.last_top == req.top
                && state.last_raw_w == req.width
                && state.last_raw_h == req.height
            {
                let dhash_distance = if req.has_prev_dhash {
                    (state.last_dhash ^ req.prev_dhash).count_ones()
                } else {
                    64
                };
                let changed = !req.has_prev_dhash || dhash_distance > 0;
                if !req.force_encode && !changed {
                    let resp = DeltaCaptureResponse {
                        ok: true,
                        backend: "dxgi",
                        changed: false,
                        width: state.last_out_w,
                        height: state.last_out_h,
                        dhash: state.last_dhash,
                        dhash_hex: state.last_dhash_hex.clone(),
                        dhash_distance: 0,
                        dirty_rects: Vec::new(),
                        jpeg_b64: String::new(),
                        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
                    };
                    return serde_json::to_string(&resp)
                        .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string());
                }
                if let Some(cached) = state.last_bgra.as_ref() {
                    let jpeg_b64 = match encode_bgra_to_jpeg(
                        cached,
                        state.last_out_w,
                        state.last_out_h,
                        req.quality,
                    ) {
                        Ok(b) => BASE64_STD.encode(&b),
                        Err(e) => return serde_json::json!({"ok": false, "error": e}).to_string(),
                    };
                    let resp = DeltaCaptureResponse {
                        ok: true,
                        backend: "dxgi",
                        changed,
                        width: state.last_out_w,
                        height: state.last_out_h,
                        dhash: state.last_dhash,
                        dhash_hex: state.last_dhash_hex.clone(),
                        dhash_distance,
                        dirty_rects: Vec::new(),
                        jpeg_b64,
                        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
                    };
                    return serde_json::to_string(&resp)
                        .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string());
                }
            }
        }
        Some(DxgiGrabOutcome::AccessLost) | Some(DxgiGrabOutcome::Fatal(_)) => {
            state.dxgi = None;
        }
        None => {}
    }

    // Fallback to GDI BitBlt (also seeds initial frame when DXGI has no new desktop flip yet)
    match capture_gdi_bgra(req.left, req.top, req.width, req.height) {
        Ok(bgra) => process_and_encode(state, req, bgra, "gdi", Vec::new(), t0),
        Err(e) => serde_json::json!({"ok": false, "error": e}).to_string(),
    }
}

fn handle_raw_capture_req(
    state: &mut WorkerState,
    req: &RawCaptureReq,
) -> Result<(Vec<u8>, &'static str), String> {
    if req.width <= 0 || req.height <= 0 {
        return Err("invalid_dimensions".to_string());
    }

    ensure_dxgi_for_rect(state, req.left, req.top, req.width, req.height);

    let mut dxgi_grab: Option<DxgiGrabOutcome> = None;
    if let Some(dx) = state.dxgi.as_mut() {
        dxgi_grab = Some(try_dxgi_grab_rect(
            dx,
            req.left,
            req.top,
            req.width,
            req.height,
            req.timeout_ms,
        ));
    }

    if matches!(dxgi_grab, Some(DxgiGrabOutcome::AccessLost)) {
        state.dxgi = init_dxgi_for_rect(req.left, req.top, req.width, req.height).ok();
        if let Some(dx) = state.dxgi.as_mut() {
            dxgi_grab = Some(try_dxgi_grab_rect(
                dx,
                req.left,
                req.top,
                req.width,
                req.height,
                req.timeout_ms,
            ));
        }
    }

    match dxgi_grab {
        Some(DxgiGrabOutcome::Frame { bgra, .. }) => {
            state.last_raw_bgra = Some(bgra.clone());
            state.last_left = req.left;
            state.last_top = req.top;
            state.last_raw_w = req.width;
            state.last_raw_h = req.height;
            return Ok((bgra, "dxgi"));
        }
        Some(DxgiGrabOutcome::UnchangedTimeout) => {
            if state.last_left == req.left
                && state.last_top == req.top
                && state.last_raw_w == req.width
                && state.last_raw_h == req.height
            {
                if let Some(cached) = state.last_raw_bgra.as_ref() {
                    return Ok((cached.clone(), "dxgi"));
                }
            }
        }
        Some(DxgiGrabOutcome::AccessLost) | Some(DxgiGrabOutcome::Fatal(_)) => {
            state.dxgi = None;
        }
        None => {}
    }

    let bgra = capture_gdi_bgra(req.left, req.top, req.width, req.height)?;
    state.last_raw_bgra = Some(bgra.clone());
    state.last_left = req.left;
    state.last_top = req.top;
    state.last_raw_w = req.width;
    state.last_raw_h = req.height;
    Ok((bgra, "gdi"))
}

pub fn capture_raw_bgra_impl(
    left: i32,
    top: i32,
    width: i32,
    height: i32,
    timeout_ms: u32,
) -> Result<(Vec<u8>, &'static str), String> {
    let (reply_tx, reply_rx) = mpsc::channel();
    let req = RawCaptureReq {
        left,
        top,
        width,
        height,
        timeout_ms,
        reply: reply_tx,
    };
    {
        let tx = get_worker_tx().lock().expect("dxgi worker mutex poisoned");
        if tx.send(WorkerCmd::Raw(req)).is_err() {
            return Err("dxgi_worker_dead".to_string());
        }
    }
    reply_rx.recv().map_err(|_| "dxgi_reply_dropped".to_string())?
}

pub fn capture_delta_json_impl(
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
    has_prev_dhash: bool,
    timeout_ms: u32,
    force_encode: bool,
) -> String {
    let (reply_tx, reply_rx) = mpsc::channel();
    let req = CaptureReq {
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
        has_prev_dhash,
        timeout_ms,
        force_encode,
        reply: reply_tx,
    };
    {
        let tx = get_worker_tx().lock().expect("dxgi worker mutex poisoned");
        if tx.send(WorkerCmd::Delta(req)).is_err() {
            return serde_json::json!({"ok": false, "error": "dxgi_worker_dead"}).to_string();
        }
    }
    reply_rx
        .recv()
        .unwrap_or_else(|_| r#"{"ok":false,"error":"dxgi_reply_dropped"}"#.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_dxgi_raw_bgra_capture() {
        let (bgra, backend) = capture_raw_bgra_impl(0, 0, 128, 128, 0).expect("raw bgra capture failed");
        assert_eq!(bgra.len(), 128 * 128 * 4);
        assert!(backend == "dxgi" || backend == "gdi");
    }

    #[test]
    fn test_dxgi_delta_capture_initial_and_skip_unchanged() {
        let first_raw =
            capture_delta_json_impl(0, 0, 128, 128, 128, 0, 0, 0, 0, 85, 0, false, 0, false);
        let first: serde_json::Value = serde_json::from_str(&first_raw).unwrap();
        assert_eq!(first["ok"], true, "initial delta capture failed: {first_raw}");
        assert_eq!(first["changed"], true);
        assert!(!first["jpeg_b64"].as_str().unwrap().is_empty());

        let prev_dhash = first["dhash"].as_u64().unwrap();
        let second_raw = capture_delta_json_impl(
            0, 0, 128, 128, 128, 0, 0, 0, 0, 85, prev_dhash, true, 0, false,
        );
        let second: serde_json::Value = serde_json::from_str(&second_raw).unwrap();
        assert_eq!(second["ok"], true, "second delta capture failed: {second_raw}");
        assert!(second["backend"] == "dxgi" || second["backend"] == "gdi");
        if second["changed"] == false {
            assert!(second["jpeg_b64"].as_str().unwrap().is_empty());
        }
    }
}
