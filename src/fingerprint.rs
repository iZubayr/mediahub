//! Spectral landmark signature for mono signed 16 kHz PCM.
//! A 128-sample hop gives an 8 ms clock. Keep only the neighborhood needed
//! for peak selection, independent of clip duration.
use base64::{Engine, engine::general_purpose::STANDARD};
use rustfft::{FftPlanner, num_complex::Complex32};

#[derive(Default)]
struct Band {
    last: u32,
    bytes: Vec<u8>,
}
impl Band {
    fn peak(&mut self, frame: u32, level: u16, bin: u16) {
        if frame - self.last >= 255 {
            self.bytes.push(255);
            self.bytes.extend(frame.to_le_bytes());
            self.last = frame;
        }
        self.bytes.push((frame - self.last) as u8);
        self.bytes.extend(level.to_le_bytes());
        self.bytes.extend(bin.to_le_bytes());
        self.last = frame;
    }
}
fn encode(n: u32, bands: [Band; 4]) -> String {
    let mut out: Vec<u8> = [
        0xcafe2580u32,
        0,
        0,
        0x94119c00,
        0,
        0,
        0,
        3 << 27,
        0,
        0,
        n + 3840,
        0x7c0000,
        0x40000000,
        0,
    ]
    .into_iter()
    .flat_map(u32::to_le_bytes)
    .collect();
    for (index, b) in bands.into_iter().enumerate() {
        if b.bytes.is_empty() {
            continue;
        }
        out.extend((0x60030040u32 + index as u32).to_le_bytes());
        out.extend((b.bytes.len() as u32).to_le_bytes());
        out.extend(b.bytes);
        out.resize(out.len().next_multiple_of(4), 0);
    }
    let len = (out.len() as u32 - 48).to_le_bytes();
    out[8..12].copy_from_slice(&len);
    out[52..56].copy_from_slice(&len);
    let crc = crc32fast::hash(&out[8..]);
    out[4..8].copy_from_slice(&crc.to_le_bytes());
    format!("data:audio/vnd.shazam.sig;base64,{}", STANDARD.encode(out))
}
pub fn signature(pcm: &[u8]) -> Option<String> {
    if !(32000..=384000).contains(&pcm.len()) {
        return None;
    }
    let mut bands: [Band; 4] = Default::default();
    let mut samples = vec![0f32; 1920];
    samples.extend(
        pcm.as_chunks::<2>()
            .0
            .iter()
            .map(|p| i16::from_le_bytes(*p) as f32),
    );
    let window: Vec<_> = (1..=2048)
        .map(|i| (std::f64::consts::PI * i as f64 / 2049.).sin().powi(2) as f32)
        .collect();
    let fft = FftPlanner::<f32>::new().plan_fft_forward(2048);
    let mut work = vec![Complex32::default(); 2048];
    let mut scratch = vec![Complex32::default(); fft.get_inplace_scratch_len()];
    let mut power = vec![[0f32; 720]; 46];
    let mut maxima = vec![[0f32; 720]; 92];
    for (i, x) in samples.windows(2048).step_by(128).enumerate() {
        for ((a, s), w) in work.iter_mut().zip(x).zip(&window) {
            *a = Complex32::new(s * w, 0.)
        }
        fft.process_with_scratch(&mut work, &mut scratch);
        let p = &mut power[i % 46];
        for (a, f) in p.iter_mut().zip(&work) {
            *a = (f.norm_sqr() / 131072.).max(1e-10)
        }
        for (b, block) in p.windows(3).enumerate() {
            let peak = block[0].max(block[1]).max(block[2]);
            maxima[i % 92][b] = peak;
            for dt in [1, 3, 6] {
                let v = &mut maxima[(i + 92 - dt) % 92][b];
                *v = v.max(peak)
            }
        }
        if i < 45 {
            continue;
        }
        let frame = i - 45;
        let p = &power[frame % 46];
        let near = &maxima[(frame + 89) % 92];
        for b in 31..=705 {
            let val = p[b];
            if val < 1. / 64.
                || val < near[b - 1]
                || [b - 10, b - 7, b - 4, b - 3, b + 1, b + 2, b + 5, b + 8]
                    .iter()
                    .any(|&j| near[j] >= val)
            {
                continue;
            }
            if [53, 45, 91, 84, 77, 70, 63, 56, 42, 35, 28, 21, 14, 7]
                .iter()
                .any(|dt| maxima[(i + 93 - dt) % 92][b - 1] >= val)
            {
                continue;
            }
            let level = |j: usize| p[j].ln().max(1. / 64.) * 1477.3 + 6144.;
            let (l, c, r) = (level(b - 1), level(b), level(b + 1));
            let curvature = 2. * c - l - r;
            if curvature <= 0. {
                continue;
            }
            let bin = (b as i32 * 64 + ((r - l) * 32. / curvature) as i32) as u16;
            let band = match bin as u32 * 16000 / 131072 {
                250..520 => 0,
                520..1450 => 1,
                1450..3500 => 2,
                3500..=5500 => 3,
                _ => continue,
            };
            bands[band].peak(frame as u32, c as u16, bin)
        }
    }
    if bands.iter().all(|b| b.bytes.is_empty()) {
        return None;
    }
    Some(encode(pcm.len() as u32 / 2, bands))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn signature_integrity() {
        let pcm: Vec<_> = (0..48000)
            .map(|i| {
                ((i as f32 * 0.171).sin() * ((i % 8000) as f32))
                    .round()
                    .clamp(-32767., 32767.) as i16
            })
            .flat_map(i16::to_le_bytes)
            .collect();
        let uri = signature(&pcm).unwrap();
        let b = STANDARD.decode(uri.split_once(',').unwrap().1).unwrap();
        assert_eq!(&b[4..8], &crc32fast::hash(&b[8..]).to_le_bytes());
        assert_eq!(&b[8..12], &(b.len() as u32 - 48).to_le_bytes());
        assert_eq!(signature(&[0; 32000]), None);
    }
}
