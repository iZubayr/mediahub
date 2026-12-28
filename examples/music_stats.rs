//! Summarize the bot's anonymous timing lines. Usage: pipe logs to
//! cargo run --quiet --locked --example music_stats
use regex::Regex;
use std::{
    collections::BTreeMap,
    io::{self, BufRead},
};

const TIMES: &str = "webhook_to_api_ms total_ms before_audio_ms inbox_ms access_ms admission_ms \
    queue_ms resolve_ms source_lock_ms result_cache_ms heavy_queue_ms video_ms sample_ms \
    fingerprint_ms shazam_ms song_lock_ms file_cache_ms file_api_ms youtube_queue_ms search_ms \
    download_ms probe_ms transcode_ms mp3_ms decode_ms validate_ms upload_ms text_ms";

type Groups = BTreeMap<String, BTreeMap<&'static str, Vec<u64>>>;

fn collect(input: impl BufRead) -> io::Result<Groups> {
    let ansi = Regex::new(r"\x1b\[[0-9;]*m").unwrap();
    let mut groups = Groups::new();
    for line in input.lines() {
        let line = line?;
        let clean = ansi.replace_all(&line, "");
        let Some((_, rest)) = clean.split_once("music timing ") else {
            continue;
        };
        let fields: BTreeMap<_, _> = rest
            .split_ascii_whitespace()
            .filter_map(|field| field.split_once('='))
            .collect();
        let get = |key| fields.get(key).copied().unwrap_or("").trim_matches('"');
        let (mode, route, verify) = (get("mode"), get("route"), get("verify"));
        // Never echo unknown labels, identifiers or the original log line.
        if !matches!(mode, "song" | "post")
            || !matches!(route, "upload" | "file_id" | "text" | "failed")
            || !matches!(verify, "true" | "false")
            || get("total_ms").parse::<u64>().is_err()
        {
            continue;
        }
        let key = format!("{mode} / {route} / verify={verify}");
        let group = groups.entry(key).or_default();
        for field in TIMES.split_ascii_whitespace() {
            if let Ok(ms) = get(field).parse::<u64>() {
                group.entry(field).or_default().push(ms);
            }
        }
    }
    Ok(groups)
}

fn stats(values: &mut [u64]) -> (f64, u64) {
    values.sort_unstable();
    let n = values.len();
    let median = (values[(n - 1) / 2] as f64 + values[n / 2] as f64) / 2.;
    (median, values[(95 * n).div_ceil(100) - 1])
}

fn main() -> io::Result<()> {
    let groups = collect(io::stdin().lock())?;
    if groups.is_empty() {
        eprintln!("To‘liq «music timing» yozuvi topilmadi.");
    }
    for (label, mut group) in groups {
        println!("\n{label}  n={}", group["total_ms"].len());
        println!(
            "{:<22} {:>7} {:>12} {:>10}",
            "Bosqich", "n", "Mediana, ms", "p95, ms"
        );
        for key in TIMES.split_ascii_whitespace() {
            if let Some(values) = group.get_mut(key) {
                let (median, p95) = stats(values);
                if values.last() != Some(&0) || matches!(key, "total_ms" | "webhook_to_api_ms") {
                    println!("{key:<22} {:>7} {median:>12.1} {p95:>10}", values.len());
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_rank_and_even_median() {
        let mut values: Vec<_> = (1..=20).rev().collect();
        assert_eq!(stats(&mut values), (10.5, 19));
        assert_eq!(stats(&mut [9]), (9., 9));
    }

    #[test]
    fn groups_routes_and_keeps_missing_values_out_of_medians() {
        let rows = "INFO \x1b[2mmusic timing\x1b[0m route=\"upload\" mode=\"song\" verify=false total_ms=30 inbox_ms=5 unknown_ms=9\n\
                    music timing mode=song route=upload verify=false total_ms=20\n\
                    music timing mode=song route=upload verify=true total_ms=60\n\
                    music timing mode=song route=file_id verify=false total_ms=7";
        let groups = collect(rows.as_bytes()).unwrap();
        assert_eq!(groups.len(), 3);
        let fresh = &groups["song / upload / verify=false"];
        assert_eq!(fresh["total_ms"], [30, 20]);
        assert_eq!(fresh["inbox_ms"], [5]);
        assert!(!fresh.contains_key("unknown_ms"));
    }

    #[test]
    fn skips_other_logs_incomplete_lines_and_unsafe_labels() {
        let rows = "INFO timing mode=song route=file_id verify=false total_ms=8\n\
                    music timing mode=song route=secret verify=true total_ms=9\n\
                    music timing mode=post route=failed verify=false total_ms=bad";
        assert!(collect(rows.as_bytes()).unwrap().is_empty());
    }
}
