"""Shared, stdlib-only YouTube candidate policy for the bot and isolated worker."""

import math
import re

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
MIN_DURATION = 60
VARIANTS = {"cover", "remix", "live", "karaoke", "nightcore", "slowed", "sped", "instrumental", "reaction"}


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def duration_matches(actual, expected):
    return abs(actual - expected) <= max(10, expected * .08)


def words(value):
    return set(re.findall(r"[^\W_]+", value.casefold()))


def search_query(title, artist, expected_duration):
    variant = "full album version" if expected_duration is not None and expected_duration >= 240 else "full audio"
    return re.sub(r"[\x00-\x1f\x7f]+", " ", f"{artist} - {title} {variant}")[:700]


def rank_candidates(entries, title, artist, expected_duration, max_duration):
    if not isinstance(entries, list):
        raise ValueError("Invalid source entries")
    expected_words, artist_words = words(title), words(artist)
    result, seen = [], set()
    for entry in entries[:12]:
        if not isinstance(entry, dict):
            continue
        video_id, label, duration = entry.get("id"), entry.get("title"), entry.get("duration")
        if (not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id) or video_id in seen
                or not isinstance(label, str) or not number(duration)
                or not MIN_DURATION <= duration <= max_duration):
            continue
        if expected_duration is not None and not duration_matches(duration, expected_duration):
            continue
        title_words = words(label)
        if (title_words & VARIANTS) - expected_words:
            continue
        seen.add(video_id)
        channel_words = words(str(entry.get("channel") or ""))
        score = (4 * len(title_words & expected_words) / max(1, len(expected_words))
                 + 2 * len((title_words | channel_words) & artist_words) / max(1, len(artist_words))
                 + bool(channel_words & {"official", "topic"}))
        if expected_duration is not None:
            score -= abs(duration - expected_duration) / max(1, expected_duration)
        result.append((score, {"id": video_id, "title": label[:500], "duration": float(duration)}))
    result.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in result[:3]]
