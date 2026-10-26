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


def base_title(title):
    return re.sub(r"\s*\((?:feat\.?|ft\.?)\s+[^)]*\)", "", title, flags=re.I).strip()


def featured_artists(title):
    return [words(value) for value in re.findall(r"\((?:feat\.?|ft\.?)\s+([^)]*)\)", title, re.I)
            if words(value)]


def search_query(title, artist, expected_duration, *, simple=False):
    if simple:
        return re.sub(r"[\x00-\x1f\x7f]+", " ", f"{artist} - {base_title(title)} audio")[:700]
    variant = "full album version" if expected_duration is not None and expected_duration >= 240 else "full audio"
    return re.sub(r"[\x00-\x1f\x7f]+", " ", f"{artist} - {title} {variant}")[:700]


def metadata_matches(entry, title, artist):
    label, channel = entry.get("title"), entry.get("channel") or ""
    if not isinstance(label, str) or not isinstance(channel, str):
        return False
    expected, performer = words(base_title(title)), words(artist)
    actual = words(label)
    credited = featured_artists(title)
    found_performers = actual | words(channel)
    artist_matches = (bool(performer) and len(found_performers & performer) / len(performer) >= .5
        or any(len(found_performers & credit) / len(credit) >= .75 for credit in credited))
    return bool(expected and performer
        and len(actual & expected) / len(expected) >= .75
        and artist_matches
        and not (actual & VARIANTS) - expected)


def rank_candidates(entries, title, artist, expected_duration, max_duration, *, require_identity=False):
    if not isinstance(entries, list):
        raise ValueError("Invalid source entries")
    expected_words, artist_words = words(base_title(title) if require_identity else title), words(artist)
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
        if require_identity and not metadata_matches(entry, title, artist):
            continue
        seen.add(video_id)
        channel_words = words(str(entry.get("channel") or ""))
        artist_score = len((title_words | channel_words) & artist_words) / max(1, len(artist_words))
        if require_identity:
            artist_score = max([artist_score, *(len((title_words | channel_words) & credit) / len(credit)
                                               for credit in featured_artists(title))])
        score = (4 * len(title_words & expected_words) / max(1, len(expected_words))
                 + 2 * artist_score
                 + bool(channel_words & {"official", "topic"}))
        if expected_duration is not None:
            score -= abs(duration - expected_duration) / max(1, expected_duration)
        candidate = {"id": video_id, "title": label[:500], "duration": float(duration)}
        if require_identity:
            candidate["channel"] = str(entry.get("channel") or "")[:500]
        result.append((score, candidate))
    result.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in result[:3]]
