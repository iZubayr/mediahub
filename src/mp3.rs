//! Both the post soundtrack and a matched song use this encoder. Keep a
//! bounded number of PCM packets and publish only a completely decoded MP3.
use super::music_timing::{Stage, Timing};
use crate::media::Problem;
use anyhow::{Context, Result, ensure};
use rusty_mp3::{Error, Mp3Decoder, Mp3Encoder, Mp3EncoderConfig};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    io::{BufWriter, Read, Seek, Write},
    path::Path,
    process::Stdio,
    sync::{LazyLock, mpsc::sync_channel},
    thread,
    time::{Duration, Instant},
};
use symphonia::core::{
    codecs::registry::CodecRegistry,
    common::Limit,
    formats::{FormatReader, TrackType, probe::Hint},
    io::MediaSourceStream,
    meta::MetadataOptions,
};
use tempfile::NamedTempFile;
use tokio::{task::spawn_blocking, time::timeout};
use tokio_util::{io::SyncIoBridge, sync::CancellationToken};

#[cfg(test)]
#[path = "spec/codec.rs"]
mod tests;

static CODECS: LazyLock<CodecRegistry> = LazyLock::new(|| {
    let mut codecs = CodecRegistry::new();
    symphonia::default::register_enabled_codecs(&mut codecs);
    codecs.register_audio_decoder::<symphonia_adapter_oporus::OpusDecoder>();
    codecs
});

fn open(path: &Path) -> Result<Box<dyn FormatReader>> {
    let stream = MediaSourceStream::new(Box::new(File::open(path)?), Default::default());
    let metadata = MetadataOptions::default()
        .limit_tag_bytes(Limit::Maximum(4096))
        .limit_visual_bytes(Limit::Maximum(0));
    Ok(
        symphonia::default::get_probe().probe(
            &Hint::new(),
            stream,
            Default::default(),
            metadata,
        )?,
    )
}

pub(super) async fn duration(path: &Path) -> Option<f64> {
    let path = path.to_owned();
    spawn_blocking(move || {
        let reader = open(&path).ok()?;
        let track = reader.default_track(TrackType::Audio)?;
        // WebM often stores duration only on the segment, MP4 on the movie
        // or the track. Prefer the container, as the FFprobe fallback does.
        let media = reader.media_info();
        let seconds = media
            .time_base
            .zip(media.duration)
            .or_else(|| track.time_base.zip(track.duration))
            .and_then(|(base, ticks)| base.calc_duration(ticks))?
            .as_secs_f64();
        (seconds > 0.).then_some(seconds)
    })
    .await
    .ok()
    .flatten()
}

struct Output {
    file: BufWriter<NamedTempFile>,
    encoder: Mp3Encoder,
    encoder_time: Duration,
    remaining: u64,
    packets: usize,
    frames: u64,
    rate: u32,
    channels: u16,
    expected: Option<f64>,
}

impl Output {
    fn new(file: NamedTempFile, max: u64, expected: Option<f64>) -> Self {
        Self {
            file: BufWriter::new(file),
            encoder: Mp3Encoder::new(Mp3EncoderConfig {
                bitrate_kbps: 160,
                vbr_quality: None,
            }),
            encoder_time: Duration::ZERO,
            remaining: max,
            packets: 0,
            frames: 0,
            rate: 0,
            channels: 0,
            expected,
        }
    }

    fn push(&mut self, pcm: &[f32], rate: u32, channels: usize) -> Result<()> {
        ensure!(channels > 0 && rate > 0, Problem::Audio);
        ensure!(channels <= 2, Error::unsupported("multichannel downmix"));
        ensure!(
            self.frames == 0 || (self.rate == rate && self.channels as usize == channels),
            Problem::Audio
        );
        self.rate = rate;
        self.channels = channels as u16;
        self.frames += (pcm.len() / channels) as u64;
        if let Some(seconds) = self.expected {
            ensure!(
                self.frames as f64 <= (seconds + 0.25) * f64::from(self.rate),
                "duration"
            );
        }
        let started = Instant::now();
        self.encoder.push_pcm_f32(pcm, self.channels, rate)?;
        self.drain()?;
        self.encoder_time += started.elapsed();
        Ok(())
    }

    fn drain(&mut self) -> Result<()> {
        loop {
            match self.encoder.next_packet() {
                Ok(packet) => {
                    self.remaining = self
                        .remaining
                        .checked_sub(packet.len() as u64)
                        .context(Problem::Size)?;
                    self.file.write_all(&packet)?;
                    self.packets += 1;
                }
                Err(Error::Again | Error::Eof) => return Ok(()),
                Err(e) => return Err(e.into()),
            }
        }
    }

    fn finish(mut self, decode_time: Duration, parallel: bool) -> Result<Encoded> {
        ensure!(self.frames > 0, Problem::Audio);
        if let Some(seconds) = self.expected {
            let actual = self.frames as f64 / f64::from(self.rate);
            ensure!((seconds - actual).abs() < 0.25, "incomplete audio");
        }
        let started = Instant::now();
        self.encoder.finish();
        self.drain()?;
        // The first packet reserves space for the final gapless seek tag.
        self.file.rewind()?;
        self.file
            .write_all(self.encoder.lame_tag_frame().context(Problem::Audio)?)?;
        self.file.flush()?;
        Ok(Encoded {
            file: self.file.into_inner()?,
            encoder_time: self.encoder_time + started.elapsed(),
            decode_time,
            parallel,
            packets: self.packets,
            rate: self.rate,
            channels: self.channels,
        })
    }
}

struct Encoded {
    file: NamedTempFile,
    encoder_time: Duration,
    decode_time: Duration,
    parallel: bool,
    packets: usize,
    rate: u32,
    channels: u16,
}

impl Encoded {
    fn validate(mut self, stop: &CancellationToken) -> Result<NamedTempFile> {
        validate_mp3(
            self.file.as_file_mut(),
            stop,
            Some((self.rate, self.channels, self.packets)),
            f64::INFINITY,
            None,
        )?;
        Ok(self.file)
    }
}

pub(super) struct LibraryAudio {
    pub file: File,
    pub seconds: f64,
    pub digest: String,
}

pub(super) async fn library_audio(path: &Path, limit: u64, max: u64) -> Option<LibraryAudio> {
    let path = path.to_owned();
    let stop = CancellationToken::new();
    let _guard = stop.clone().drop_guard();
    spawn_blocking(move || {
        let mut file = File::open(&path).ok()?;
        let meta = file.metadata().ok()?;
        if !meta.is_file() || !(1..=max).contains(&meta.len()) {
            return None;
        }
        let mut hash = Sha256::new();
        let seconds =
            validate_mp3(&mut file, &stop, None, limit as f64 + 0.1, Some(&mut hash)).ok()?;
        if seconds < 60. || file.stream_position().ok()? != meta.len() {
            return None;
        }
        file.rewind().ok()?;
        Some(LibraryAudio {
            file,
            seconds,
            digest: hex::encode(hash.finalize()),
        })
    })
    .await
    .ok()
    .flatten()
}

fn validate_mp3(
    file: &mut File,
    stop: &CancellationToken,
    expected: Option<(u32, u16, usize)>,
    limit: f64,
    mut digest: Option<&mut Sha256>,
) -> Result<f64> {
    let mut decoder = Mp3Decoder::new();
    let mut bytes = [0; 16384];
    let mut count = 0;
    file.rewind()?;
    let mut seconds = 0.;
    loop {
        ensure!(!stop.is_cancelled(), Problem::Timeout);
        let n = file.read(&mut bytes)?;
        if n == 0 {
            decoder.flush();
        } else {
            if let Some(h) = digest.as_mut() {
                h.update(&bytes[..n]);
            }
            decoder.push(&bytes[..n]);
        }
        loop {
            match decoder.next_frame() {
                Ok(frame) => {
                    if let Some((rate, channels, _)) = expected {
                        ensure!(
                            frame.sample_rate == rate && frame.channels == channels,
                            Problem::Audio
                        );
                    }
                    seconds += frame.samples.len() as f64
                        / f64::from(frame.channels)
                        / f64::from(frame.sample_rate);
                    ensure!(seconds <= limit, Problem::Size);
                    count += 1;
                }
                Err(Error::Again) => break,
                Err(Error::Eof) => {
                    ensure!(
                        count > 1 && expected.is_none_or(|(_, _, packets)| count == packets),
                        Problem::Audio
                    );
                    return Ok(seconds);
                }
                Err(e) => return Err(e.into()),
            }
        }
    }
}

fn decode(
    src: &Path,
    stop: &CancellationToken,
    mut consume: impl FnMut(&[f32], u32, usize) -> Result<()>,
) -> Result<Duration> {
    let started = Instant::now();
    let mut consumer_time = Duration::ZERO;
    let mut reader = open(src)?;
    let track = reader
        .default_track(TrackType::Audio)
        .context(Problem::Audio)?;
    let id = track.id;
    let params = track
        .codec_params
        .as_ref()
        .and_then(|p| p.audio())
        .context(Problem::Audio)?;
    let mut decoder = CODECS.make_audio_decoder(params, &Default::default())?;
    let mut pcm = Vec::new();
    while let Some(packet) = reader.next_packet()? {
        ensure!(!stop.is_cancelled(), Problem::Timeout);
        if packet.track_id != id {
            continue;
        }
        let audio = decoder.decode(&packet)?;
        if audio.frames() == 0 {
            continue;
        }
        ensure!(audio.samples_interleaved() <= 2 * 65536, Problem::Size);
        pcm.resize(audio.samples_interleaved(), 0f32);
        audio.copy_to_slice_interleaved(&mut pcm);
        let ready = Instant::now();
        consume(&pcm, audio.spec().rate(), audio.spec().channels().count())?;
        consumer_time += ready.elapsed();
    }
    Ok(started.elapsed().saturating_sub(consumer_time))
}

fn encode(
    src: &Path,
    mut output: Output,
    stop: &CancellationToken,
    parallel: bool,
) -> Result<Encoded> {
    // A single encoder retains all MP3 state and packet order. For longer
    // songs, overlap its work with decoding two packets ahead, never a track.
    if parallel {
        let result = thread::scope(|scope| -> Result<Option<Duration>> {
            let (tx, rx) = sync_channel(2);
            let reader = thread::Builder::new().spawn_scoped(scope, move || {
                decode(src, stop, |pcm, rate, channels| {
                    tx.send((pcm.to_vec(), rate, channels))
                        .map_err(|_| Problem::Audio.into())
                })
            });
            let Ok(reader) = reader else { return Ok(None) };
            // Dropping rx on error unblocks the producer before scope joins.
            for (pcm, rate, channels) in rx {
                ensure!(!stop.is_cancelled(), Problem::Timeout);
                output.push(&pcm, rate, channels)?;
            }
            Ok(Some(reader.join().map_err(|_| Problem::Audio)??))
        })?;
        if let Some(elapsed) = result {
            return output.finish(elapsed, true);
        }
    }
    let elapsed = decode(src, stop, |pcm, rate, channels| {
        output.push(pcm, rate, channels)
    })?;
    output.finish(elapsed, false)
}

// Only use FFmpeg as a PCM reader for unsupported formats, rates or channel
// layouts. It never writes MP3 and never sees credentials or an output path.
async fn decode_pcm(
    binary: &str,
    src: &Path,
    open_output: impl FnOnce() -> std::io::Result<Output> + Send + 'static,
    stop: CancellationToken,
) -> Result<Encoded> {
    let mut command = super::ffmpeg(binary, src);
    command.args(["-ac", "2", "-ar", "48000", "-f", "f32le", "pipe:1"]);
    let mut child = crate::extract::isolated_child(&mut command)
        .stderr(Stdio::null())
        .spawn()?;
    let mut pipe = SyncIoBridge::new(child.stdout.take().context("PCM pipe")?);
    let encoded = spawn_blocking(move || {
        let mut output = open_output()?;
        let mut bytes = [0; 32768];
        let mut pending = 0;
        let mut pcm = Vec::with_capacity(bytes.len() / 4);
        loop {
            ensure!(!stop.is_cancelled(), Problem::Timeout);
            let n = pipe.read(&mut bytes[pending..])?;
            if n == 0 {
                break;
            }
            let end = pending + n;
            pending = end % 8;
            let aligned = end - pending;
            if aligned > 0 {
                pcm.clear();
                pcm.extend(
                    bytes[..aligned]
                        .as_chunks::<4>()
                        .0
                        .iter()
                        .copied()
                        .map(f32::from_le_bytes),
                );
                output.push(&pcm, 48000, 2)?;
            }
            bytes.copy_within(aligned..end, 0);
        }
        ensure!(pending == 0, Problem::Audio);
        output.finish(Duration::ZERO, false)
    })
    .await??;
    ensure!(child.wait().await?.success(), Problem::Audio);
    Ok(encoded)
}

fn unsupported(e: &anyhow::Error) -> bool {
    matches!(
        e.downcast_ref(),
        Some(symphonia::core::errors::Error::Unsupported(_))
    ) || matches!(e.downcast_ref(), Some(Error::Unsupported(_)))
}

pub(super) async fn mp3(
    binary: &str,
    src: &Path,
    out: &Path,
    seconds: u64,
    max: u64,
    expected: Option<f64>,
    timing: &mut Timing,
) -> Result<()> {
    timing.enter(Stage::Encode);
    // Construct the encoder on the blocking worker. Carrying it across an
    // await would also inflate every enclosing Telegram and video future.
    let parent = out.parent().context("output directory")?.to_owned();
    let new_output = move || NamedTempFile::new_in(&parent).map(|f| Output::new(f, max, expected));
    let stop = CancellationToken::new();
    // Dropping a JoinHandle does not cancel spawn_blocking. Stop decoding
    // even if the enclosing song timeout or the request itself is cancelled.
    let _guard = stop.clone().drop_guard();
    let encoded = timeout(Duration::from_secs(seconds), async {
        let cancel = stop.clone();
        let path = src.to_owned();
        let open_output = new_output.clone();
        let worker = spawn_blocking(move || {
            let output = open_output()?;
            let parallel = expected.is_some_and(|s| s >= 60.)
                && thread::available_parallelism().is_ok_and(|n| n.get() > 1);
            encode(&path, output, &cancel, parallel)
        });
        match worker.await? {
            Err(e) if unsupported(&e) => {
                timing.decoder_fallback = true;
                decode_pcm(binary, src, new_output, stop.clone()).await
            }
            result => result,
        }
    })
    .await
    .map_err(|_| Problem::Timeout)??;
    timing.encoder_time += encoded.encoder_time;
    timing.decode_time += encoded.decode_time;
    timing.parallel = encoded.parallel;
    timing.enter(Stage::Validate);
    let file = timeout(
        Duration::from_secs(seconds),
        spawn_blocking(move || encoded.validate(&stop)),
    )
    .await
    .map_err(|_| Problem::Timeout)???;
    file.persist(out)?;
    Ok(())
}
