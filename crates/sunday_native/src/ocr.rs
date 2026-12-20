use std::time::Instant;

use serde::Serialize;
use windows::Graphics::Imaging::{BitmapDecoder, BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Storage::Streams::{DataWriter, InMemoryRandomAccessStream};

use crate::ComGuard;

#[derive(Serialize)]
struct OcrLineOut {
    text: String,
    x1: f64,
    y1: f64,
    x2: f64,
    y2: f64,
}

#[derive(Serialize)]
struct OcrResponse {
    ok: bool,
    items: Vec<OcrLineOut>,
    elapsed_ms: f64,
}

pub fn winrt_ocr_json_impl(image_bytes: &[u8]) -> String {
    let t0 = Instant::now();
    match run_winrt_ocr(image_bytes) {
        Ok(items) => {
            let resp = OcrResponse {
                ok: true,
                items,
                elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
            };
            serde_json::to_string(&resp)
                .unwrap_or_else(|_| r#"{"ok":false,"error":"serialize"}"#.to_string())
        }
        Err(err) => serde_json::json!({"ok": false, "error": err}).to_string(),
    }
}

fn run_winrt_ocr(image_bytes: &[u8]) -> Result<Vec<OcrLineOut>, String> {
    let _com = ComGuard::init_mta()?;

    let stream = InMemoryRandomAccessStream::new()
        .map_err(|e| format!("InMemoryRandomAccessStream: {e}"))?;
    {
        let out_stream = stream
            .GetOutputStreamAt(0)
            .map_err(|e| format!("GetOutputStreamAt: {e}"))?;
        let writer =
            DataWriter::CreateDataWriter(&out_stream).map_err(|e| format!("CreateDataWriter: {e}"))?;
        writer
            .WriteBytes(image_bytes)
            .map_err(|e| format!("WriteBytes: {e}"))?;
        writer
            .StoreAsync()
            .map_err(|e| format!("StoreAsync: {e}"))?
            .join()
            .map_err(|e| format!("StoreAsync.join: {e}"))?;
        writer
            .FlushAsync()
            .map_err(|e| format!("FlushAsync: {e}"))?
            .join()
            .map_err(|e| format!("FlushAsync.join: {e}"))?;
        let _ = writer.DetachStream();
    }
    stream.Seek(0).map_err(|e| format!("Seek(0): {e}"))?;

    let decoder = BitmapDecoder::CreateAsync(&stream)
        .map_err(|e| format!("BitmapDecoder::CreateAsync: {e}"))?
        .join()
        .map_err(|e| format!("BitmapDecoder.join: {e}"))?;

    let raw_bmp = decoder
        .GetSoftwareBitmapAsync()
        .map_err(|e| format!("GetSoftwareBitmapAsync: {e}"))?
        .join()
        .map_err(|e| format!("GetSoftwareBitmapAsync.join: {e}"))?;

    let bitmap = if raw_bmp.BitmapPixelFormat().ok() == Some(BitmapPixelFormat::Bgra8) {
        raw_bmp
    } else {
        SoftwareBitmap::Convert(&raw_bmp, BitmapPixelFormat::Bgra8)
            .map_err(|e| format!("SoftwareBitmap::Convert: {e}"))?
    };

    let engine = OcrEngine::TryCreateFromUserProfileLanguages()
        .map_err(|e| format!("OcrEngine::TryCreateFromUserProfileLanguages: {e}"))?;
    let result = engine
        .RecognizeAsync(&bitmap)
        .map_err(|e| format!("RecognizeAsync: {e}"))?
        .join()
        .map_err(|e| format!("RecognizeAsync.join: {e}"))?;

    let lines = result.Lines().map_err(|e| format!("result.Lines: {e}"))?;
    let line_count = lines.Size().map_err(|e| format!("lines.Size: {e}"))?;
    let mut items = Vec::with_capacity(line_count as usize);

    for i in 0..line_count {
        let Ok(line) = lines.GetAt(i) else { continue };
        let Ok(text_h) = line.Text() else { continue };
        let text = text_h.to_string_lossy();
        let trimmed = text.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(words) = line.Words() else { continue };
        let w_count = words.Size().unwrap_or(0);
        if w_count == 0 {
            continue;
        }
        let mut min_x = f64::INFINITY;
        let mut min_y = f64::INFINITY;
        let mut max_x = f64::NEG_INFINITY;
        let mut max_y = f64::NEG_INFINITY;
        for wi in 0..w_count {
            let Ok(word) = words.GetAt(wi) else { continue };
            let Ok(r) = word.BoundingRect() else { continue };
            let x = r.X as f64;
            let y = r.Y as f64;
            let x2 = x + (r.Width as f64);
            let y2 = y + (r.Height as f64);
            if x < min_x {
                min_x = x;
            }
            if y < min_y {
                min_y = y;
            }
            if x2 > max_x {
                max_x = x2;
            }
            if y2 > max_y {
                max_y = y2;
            }
        }
        if min_x.is_finite() && min_y.is_finite() && max_x.is_finite() && max_y.is_finite() {
            items.push(OcrLineOut {
                text: trimmed.to_string(),
                x1: min_x,
                y1: min_y,
                x2: max_x,
                y2: max_y,
            });
        }
    }
    Ok(items)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::capture::capture_screen_json_impl;
    use base64::{engine::general_purpose::STANDARD as BASE64_STD, Engine as _};

    #[test]
    fn test_winrt_ocr_on_live_capture_does_not_error() {
        let cap_raw = capture_screen_json_impl(0, 0, 640, 360, 640, 0, 0, 0, 0, 85);
        let cap: serde_json::Value = serde_json::from_str(&cap_raw).unwrap();
        let jpeg = BASE64_STD.decode(cap["jpeg_b64"].as_str().unwrap()).unwrap();
        let ocr_raw = winrt_ocr_json_impl(&jpeg);
        let ocr: serde_json::Value = serde_json::from_str(&ocr_raw).unwrap();
        assert_eq!(ocr["ok"], true, "winrt ocr failed: {ocr_raw}");
    }
}
