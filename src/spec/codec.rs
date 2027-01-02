//! Exercise the whole codec with no subprocesses or external media.
use super::*;

#[test]
fn telegram_future_does_not_carry_the_encoder() {
    let path = Path::new("unused");
    let mut timing = Timing::new();
    let task = mp3("unused", path, path, 1, 64000, None, &mut timing);
    assert!(std::mem::size_of_val(&task) < std::mem::size_of::<Mp3Encoder>());
}

fn wave() -> Result<NamedTempFile> {
    let mut wav = NamedTempFile::new()?;
    // One second of 48 kHz, 16-bit mono PCM.
    for part in [
        b"RIFF",
        &(36u32 + 96000).to_le_bytes(),
        b"WAVE",
        b"fmt ",
        &16u32.to_le_bytes(),
        &[1, 0, 1, 0],
        &48000u32.to_le_bytes(),
        &96000u32.to_le_bytes(),
        &[2, 0, 16, 0],
        b"data",
        &96000u32.to_le_bytes(),
    ] {
        wav.write_all(part)?;
    }
    let pcm: Vec<u8> = (0..48000)
        .flat_map(|i| (((i % 96) as i16 - 48) * 100).to_le_bytes())
        .collect();
    wav.write_all(&pcm)?;
    Ok(wav)
}

fn output(max: u64) -> Result<Output> {
    Ok(Output::new(NamedTempFile::new()?, max, Some(1.0)))
}

#[test]
fn parallel_and_serial_mp3_are_identical() -> Result<()> {
    let input = wave()?;
    let stop = CancellationToken::new();
    let serial = encode(input.path(), output(65536)?, &stop, false)?;
    let parallel = encode(input.path(), output(65536)?, &stop, true)?;
    assert!(!serial.parallel && parallel.parallel);
    assert_eq!(serial.packets, parallel.packets);
    let left = serial.validate(&stop)?;
    let right = parallel.validate(&stop)?;
    assert!(std::fs::read(left.path())? == std::fs::read(right.path())?);
    Ok(())
}

#[test]
fn reject_a_truncated_mp3_before_sending() -> Result<()> {
    let input = wave()?;
    let stop = CancellationToken::new();
    let encoded = encode(input.path(), output(65536)?, &stop, false)?;
    let file = encoded.file.as_file();
    file.set_len(file.metadata()?.len() - 1)?;
    assert!(encoded.validate(&stop).is_err());
    Ok(())
}

#[tokio::test]
async fn full_library_files_must_decode_and_fit_the_duration_limit() -> Result<()> {
    let input = wave()?;
    let stop = CancellationToken::new();
    let encoded = encode(input.path(), output(65536)?, &stop, false)?;
    let file = encoded.validate(&stop)?;
    assert!(library_audio(file.path(), 600, u64::MAX).await.is_none());
    let mut full = NamedTempFile::new()?;
    let bytes = std::fs::read(file.path())?;
    for _ in 0..61 {
        full.write_all(&bytes)?;
    }
    full.flush()?;
    let entry = library_audio(full.path(), 600, u64::MAX).await.unwrap();
    assert_eq!(
        entry.digest,
        crate::state::hash(std::fs::read(full.path())?)
    );
    assert!(library_audio(full.path(), 600, 100).await.is_none());
    assert!(library_audio(full.path(), 60, u64::MAX).await.is_none());
    Ok(())
}

#[test]
fn parallel_producer_exits_on_size_limit_or_cancellation() -> Result<()> {
    let input = wave()?;
    let stop = CancellationToken::new();
    let result = encode(input.path(), output(512)?, &stop, true);
    assert_eq!(
        result.err().unwrap().downcast_ref::<Problem>(),
        Some(&Problem::Size)
    );
    stop.cancel();
    let result = encode(input.path(), output(65536)?, &stop, true);
    assert_eq!(
        result.err().unwrap().downcast_ref::<Problem>(),
        Some(&Problem::Timeout)
    );
    Ok(())
}
