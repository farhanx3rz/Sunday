use std::ffi::c_void;
use std::time::Instant;

use base64::{engine::general_purpose::STANDARD as BASE64_STD, Engine as _};
use serde::Serialize;
use windows::core::Interface;
use windows::Foundation::{PropertyType, PropertyValue};
use windows::Graphics::Imaging::{
    BitmapEncoder, BitmapPixelFormat, BitmapPropertySet, BitmapTypedValue, SoftwareBitmap,
};
use windows::Storage::Streams::{
    Buffer, DataReader, InMemoryRandomAccessStream, InputStreamOptions,
};
use windows::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC, GetDIBits,
    ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, CAPTUREBLT, DIB_RGB_COLORS,
    SRCCOPY,
};

use crate::ComGuard;

#[derive(Serialize)]
struct CaptureResponse {
    ok: bool,
    width: i32,
    height: i32,
    dhash: u64,
    dhash_hex: String,
    jpeg_b64: String,
    elapsed_ms: f64,
}

pub(crate) fn compute_dhash_pair_from_bgra(bgra: &[u8], width: usize, height: usize) -> (u64, String) {
    if width == 0 || height == 0 || bgra.len() < width * height * 4 {
        return (0, "0000000000000000".to_string());
    }
    // Sample 9x8 grayscale grid using box-like bilinear centers
    let mut gray = [0u8; 9 * 8];
    for gy in 0..8 {
        let sy = ((gy * height) + (height / 16)) / 8;
        let sy = sy.min(height - 1);
        for gx in 0..9 {
            let sx = ((gx * width) + (width / 18)) / 9;
            let sx = sx.min(width - 1);
            let off = (sy * width + sx) * 4;
            let b = bgra[off] as u32;
            let g = bgra[off + 1] as u32;
            let r = bgra[off + 2] as u32;
            // Rec.601 luma matching PIL convert("L")
            gray[gy * 9 + gx] = ((r * 299 + g * 587 + b * 114 + 500) / 1000) as u8;
        }
    }

    let mut lsb_bits: u64 = 0;
    let mut msb_bits: u64 = 0;
    let mut idx = 0u32;
    for row in 0..8 {
        let row_off = row * 9;
        for col in 0..8 {
            let diff = gray[row_off + col] > gray[row_off + col + 1];
            if diff {
                lsb_bits |= 1u64 << idx;
            }
            msb_bits = (msb_bits << 1) | if diff { 1 } else { 0 };
            idx += 1;
        }
    }
    (lsb_bits, format!("{:016x}", msb_bits))
}

pub(crate) fn downsample_bgra_bilinear(src: &[u8], src_w: usize, src_h: usize, dst_w: usize, dst_h: usize) -> Vec<u8> {
    let mut dst = vec![0u8; dst_w * dst_h * 4];
    let x_ratio = (src_w as f32) / (dst_w as f32);
    let y_ratio = (src_h as f32) / (dst_h as f32);

    for dy in 0..dst_h {
        let sy_f = (dy as f32 + 0.5) * y_ratio - 0.5;
        let sy0 = sy_f.floor().max(0.0) as usize;
        let sy1 = (sy0 + 1).min(src_h - 1);
        let wy = (sy_f - sy0 as f32).clamp(0.0, 1.0);
        let wy_inv = 1.0 - wy;

        for dx in 0..dst_w {
            let sx_f = (dx as f32 + 0.5) * x_ratio - 0.5;
            let sx0 = sx_f.floor().max(0.0) as usize;
            let sx1 = (sx0 + 1).min(src_w - 1);
            let wx = (sx_f - sx0 as f32).clamp(0.0, 1.0);
            let wx_inv = 1.0 - wx;

            let i00 = (sy0 * src_w + sx0) * 4;
            let i10 = (sy0 * src_w + sx1) * 4;
            let i01 = (sy1 * src_w + sx0) * 4;
            let i11 = (sy1 * src_w + sx1) * 4;

            let out_i = (dy * dst_w + dx) * 4;
            let w00 = wx_inv * wy_inv;
            let w10 = wx * wy_inv;
            let w01 = wx_inv * wy;
            let w11 = wx * wy;

            for c in 0..3 {
                let v = src[i00 + c] as f32 * w00
                    + src[i10 + c] as f32 * w10
                    + src[i01 + c] as f32 * w01
                    + src[i11 + c] as f32 * w11;
                dst[out_i + c] = v.round().clamp(0.0, 255.0) as u8;
            }
            dst[out_i + 3] = 255;
        }
    }
    dst
}

pub(crate) fn encode_bgra_to_jpeg(bgra: &[u8], width: i32, height: i32, quality: u8) -> Result<Vec<u8>, String> {
    let _com = ComGuard::init_mta()?;

    let buf = Buffer::Create(bgra.len() as u32).map_err(|e| format!("Buffer::Create: {e}"))?;
    buf.SetLength(bgra.len() as u32)
        .map_err(|e| format!("Buffer::SetLength: {e}"))?;
    unsafe {
        let byte_access: windows::Win32::System::WinRT::IBufferByteAccess = buf
            .cast()
            .map_err(|e| format!("cast IBufferByteAccess: {e}"))?;
        let ptr = byte_access
            .Buffer()
            .map_err(|e| format!("IBufferByteAccess::Buffer: {e}"))?;
        std::ptr::copy_nonoverlapping(bgra.as_ptr(), ptr, bgra.len());
    }

    let soft_bmp = SoftwareBitmap::CreateCopyFromBuffer(
        &buf,
        BitmapPixelFormat::Bgra8,
        width,
        height,
    )
    .map_err(|e| format!("CreateCopyFromBuffer: {e}"))?;

    let stream = InMemoryRandomAccessStream::new()
        .map_err(|e| format!("InMemoryRandomAccessStream: {e}"))?;
    let encoder_id = BitmapEncoder::JpegEncoderId().map_err(|e| format!("JpegEncoderId: {e}"))?;

    let q_f32 = (quality.clamp(10, 100) as f32) / 100.0;
    let prop_set = BitmapPropertySet::new().map_err(|e| format!("BitmapPropertySet: {e}"))?;
    let q_insp = PropertyValue::CreateSingle(q_f32).map_err(|e| format!("PropertyValue::CreateSingle: {e}"))?;
    let q_val = BitmapTypedValue::Create(&q_insp, PropertyType::Single)
        .map_err(|e| format!("BitmapTypedValue::Create: {e}"))?;
    prop_set
        .Insert(&windows::core::HSTRING::from("ImageQuality"), &q_val)
        .map_err(|e| format!("Insert ImageQuality: {e}"))?;

    let encoder = BitmapEncoder::CreateWithEncodingOptionsAsync(encoder_id, &stream, &prop_set)
        .map_err(|e| format!("CreateWithEncodingOptionsAsync: {e}"))?
        .join()
        .map_err(|e| format!("CreateWithEncodingOptionsAsync.join: {e}"))?;

    encoder
        .SetSoftwareBitmap(&soft_bmp)
        .map_err(|e| format!("SetSoftwareBitmap: {e}"))?;
    encoder
        .FlushAsync()
        .map_err(|e| format!("FlushAsync: {e}"))?
        .join()
        .map_err(|e| format!("FlushAsync.join: {e}"))?;

    let out_size = stream.Size().map_err(|e| format!("stream.Size: {e}"))? as usize;
    stream.Seek(0).map_err(|e| format!("stream.Seek: {e}"))?;
    let input_stream = stream
        .GetInputStreamAt(0)
        .map_err(|e| format!("GetInputStreamAt: {e}"))?;
    let reader = DataReader::CreateDataReader(&input_stream)
        .map_err(|e| format!("CreateDataReader: {e}"))?;
    reader
        .SetInputStreamOptions(InputStreamOptions::Partial)
        .map_err(|e| format!("SetInputStreamOptions: {e}"))?;
    reader
        .LoadAsync(out_size as u32)
        .map_err(|e| format!("LoadAsync: {e}"))?
        .join()
        .map_err(|e| format!("LoadAsync.join: {e}"))?;

    let mut out = vec![0u8; out_size];
    reader
        .ReadBytes(&mut out)
        .map_err(|e| format!("ReadBytes: {e}"))?;
    Ok(out)
}

pub(crate) fn capture_gdi_bgra(left: i32, top: i32, width: i32, height: i32) -> Result<Vec<u8>, String> {
    if width <= 0 || height <= 0 {
        return Err("invalid_dimensions".to_string());
    }
    let mut raw_bgra = vec![0u8; (width as usize) * (height as usize) * 4];
    unsafe {
        let screen_dc = GetDC(None);
        if screen_dc.is_invalid() {
            return Err("GetDC_failed".to_string());
        }
        let mem_dc = CreateCompatibleDC(Some(screen_dc));
        if mem_dc.is_invalid() {
            ReleaseDC(None, screen_dc);
            return Err("CreateCompatibleDC_failed".to_string());
        }
        let bmp = CreateCompatibleBitmap(screen_dc, width, height);
        if bmp.is_invalid() {
            let _ = DeleteDC(mem_dc);
            ReleaseDC(None, screen_dc);
            return Err("CreateCompatibleBitmap_failed".to_string());
        }
        let old = SelectObject(mem_dc, bmp.into());
        let blt_ok = BitBlt(
            mem_dc,
            0,
            0,
            width,
            height,
            Some(screen_dc),
            left,
            top,
            SRCCOPY | CAPTUREBLT,
        )
        .is_ok();

        let mut ok_bits = false;
        if blt_ok {
            let mut bmi = BITMAPINFO::default();
            bmi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
            bmi.bmiHeader.biWidth = width;
            bmi.bmiHeader.biHeight = -height; // top-down
            bmi.bmiHeader.biPlanes = 1;
            bmi.bmiHeader.biBitCount = 32;
            bmi.bmiHeader.biCompression = BI_RGB.0;

            let scanlines = GetDIBits(
                mem_dc,
                bmp,
                0,
                height as u32,
                Some(raw_bgra.as_mut_ptr() as *mut c_void),
                &mut bmi,
                DIB_RGB_COLORS,
            );
            ok_bits = scanlines > 0;
        }

        SelectObject(mem_dc, old);
        let _ = DeleteObject(bmp.into());
        let _ = DeleteDC(mem_dc);
        ReleaseDC(None, screen_dc);

        if !blt_ok || !ok_bits {
            return Err("BitBlt_or_GetDIBits_failed".to_string());
        }
    }
    Ok(raw_bgra)
}

pub fn capture_screen_json_impl(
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
) -> String {
    let t0 = Instant::now();
    let raw_bgra = match capture_gdi_bgra(left, top, width, height) {
        Ok(b) => b,
        Err(e) => return serde_json::json!({"ok": false, "error": e}).to_string(),
    };

    let (out_w, out_h, mut out_bgra) = if max_width > 0 && width > max_width {
        let scale = (max_width as f32) / (width as f32);
        let nw = max_width as usize;
        let nh = ((height as f32 * scale) as usize).max(1);
        (
            nw as i32,
            nh as i32,
            downsample_bgra_bilinear(&raw_bgra, width as usize, height as usize, nw, nh),
        )
    } else {
        (width, height, raw_bgra)
    };

    // Mask the floating Sunday Orb rectangle (12, 14, 18) if non-empty
    if orb_r > orb_l && orb_b > orb_t {
        let x1 = orb_l.clamp(0, out_w) as usize;
        let y1 = orb_t.clamp(0, out_h) as usize;
        let x2 = orb_r.clamp(0, out_w) as usize;
        let y2 = orb_b.clamp(0, out_h) as usize;
        let stride = out_w as usize;
        for y in y1..y2 {
            for x in x1..x2 {
                let off = (y * stride + x) * 4;
                out_bgra[off] = 18;     // B
                out_bgra[off + 1] = 14; // G
                out_bgra[off + 2] = 12; // R
                out_bgra[off + 3] = 255;
            }
        }
    }

    let (dhash, dhash_hex) = compute_dhash_pair_from_bgra(&out_bgra, out_w as usize, out_h as usize);

    let jpeg_bytes = match encode_bgra_to_jpeg(&out_bgra, out_w, out_h, quality) {
        Ok(b) => b,
        Err(e) => return serde_json::json!({"ok": false, "error": e}).to_string(),
    };

    let resp = CaptureResponse {
        ok: true,
        width: out_w,
        height: out_h,
        dhash,
        dhash_hex,
        jpeg_b64: BASE64_STD.encode(&jpeg_bytes),
        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
    };
    serde_json::to_string(&resp).unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_dhash_gradient_matches_expected_bits() {
        // 9x8 image where each row goes bright->dark left-to-right (every col > col+1)
        let mut bgra = vec![0u8; 9 * 8 * 4];
        for y in 0..8 {
            for x in 0..9 {
                let val = (255 - x * 25) as u8;
                let off = (y * 9 + x) * 4;
                bgra[off] = val;
                bgra[off + 1] = val;
                bgra[off + 2] = val;
                bgra[off + 3] = 255;
            }
        }
        let (lsb, hex) = compute_dhash_pair_from_bgra(&bgra, 9, 8);
        assert_eq!(lsb, u64::MAX);
        assert_eq!(hex, "ffffffffffffffff");
    }

    #[test]
    fn test_capture_small_screen_rect() {
        let raw = capture_screen_json_impl(0, 0, 128, 128, 128, 0, 0, 0, 0, 85);
        let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["ok"], true, "capture failed: {raw}");
        assert_eq!(v["width"], 128);
        assert_eq!(v["height"], 128);
        assert!(!v["jpeg_b64"].as_str().unwrap().is_empty());
    }
}
