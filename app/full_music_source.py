"""Small isolated, anonymous yt-dlp search/download worker.

The parent invokes this script with ``python -I -S`` and the trusted installed
yt-dlp package path. Stdout is one bounded
JSON record; extractor errors, cookies and signed stream URLs are never sent
back to the bot process. No user supplied URL is accepted.
"""

import json
import importlib.util
import os
import math
from pathlib import Path
import re
import sys
from contextlib import contextmanager
from time import monotonic


VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
MIN_DURATION = 60
MAX_OUTPUT = 32768
_reuse_clients = False
_shared_client = None


def _load_isolated_package(directory):
    """Load only yt-dlp; the caller starts Python with -I -S.

    Optional requests/curl/crypto packages are unnecessary for public YouTube
    audio and otherwise duplicate the web bot's imported libraries.
    """
    directory = Path(directory).resolve(strict=True)
    if directory.name != "yt_dlp" or not (directory / "__init__.py").is_file():
        raise ValueError("Invalid installed source package")
    spec = importlib.util.spec_from_file_location(
        "yt_dlp", directory / "__init__.py", submodule_search_locations=[str(directory)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["yt_dlp"] = module
    spec.loader.exec_module(module)


class _QuietLogger:
    def debug(self, *args, **kwargs):
        pass

    info = warning = error = debug


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _options():
    # Keep native libraries bounded inside this short-lived worker.
    os.environ["NODE_OPTIONS"] = "--max-old-space-size=64"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"
    return {
        "quiet": True, "no_warnings": True, "logger": _QuietLogger(),
        "cachedir": False, "noplaylist": True, "retries": 0,
        "fragment_retries": 0, "extractor_retries": 0,
        "socket_timeout": 15, "concurrent_fragment_downloads": 1,
        # No JS child process on the 256 MiB host. Public audio formats that
        # require a JS challenge fail safely instead of increasing the budget.
        "js_runtimes": {}, "remote_components": set(),
        "proxy": "", "cookiefile": None, "cookiesfrombrowser": None,
        "nocheckcertificate": False,
    }


@contextmanager
def _client(options):
    """Reuse only anonymous network/extractor state, never song results."""
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.youtube import YoutubeIE, YoutubeSearchIE

    global _shared_client
    if not _reuse_clients:
        with YoutubeDL(options, auto_init=False) as downloader:
            yield downloader
        return
    if _shared_client is None:
        _shared_client = YoutubeDL({**options, "format": "bestaudio[ext=m4a][acodec^=mp4a]"}, auto_init=False)
        _shared_client.add_info_extractor(YoutubeIE())
        _shared_client.add_info_extractor(YoutubeSearchIE())
    # Per-request paths, limits and closures must not survive into the next
    # command. Keep only the bounded client's connections and extractor code.
    _shared_client.params.update({"skip_download": False, "extract_flat": False,
                                  "match_filter": None, **options})
    _shared_client.params["outtmpl"] = {"default": options.get("outtmpl", "%(id)s.%(ext)s")}
    _shared_client._progress_hooks = list(options.get("progress_hooks", []))
    yield _shared_client


def search(query):
    from yt_dlp.extractor.youtube import YoutubeIE, YoutubeSearchIE

    if not isinstance(query, str) or not query.strip() or len(query) > 800:
        raise ValueError("Invalid query")
    options = {**_options(), "extract_flat": "in_playlist", "playlistend": 12,
               "skip_download": True}
    with _client(options) as downloader:
        if not _reuse_clients:
            downloader.add_info_extractor(YoutubeIE())
            downloader.add_info_extractor(YoutubeSearchIE())
        return _search(downloader, query)


def _search(downloader, query):
    result = downloader.extract_info(f"ytsearch12:{query}", download=False)
    entries = []
    for item in (result or {}).get("entries", [])[:12]:
        if not isinstance(item, dict) or not VIDEO_ID.fullmatch(str(item.get("id", ""))):
            continue
        duration = item.get("duration")
        if not _number(duration) or duration < MIN_DURATION:
            continue
        entries.append({
            "id": item["id"], "title": str(item.get("title") or "")[:500],
            "duration": float(duration),
            "channel": str(item.get("channel") or item.get("uploader") or "")[:300],
        })
    return {"entries": entries}


def _destination(output_path, max_bytes, max_duration):
    max_bytes, max_duration = int(max_bytes), int(max_duration)
    if not 1024 <= max_bytes <= 50 * 1024 * 1024 or not MIN_DURATION <= max_duration <= 3600:
        raise ValueError("Invalid source bounds")
    output = Path(output_path)
    if not output.parent.is_dir() or output.exists():
        raise ValueError("Invalid output destination")
    return output, max_bytes, max_duration


def _download_options(output, max_bytes, max_duration, expected_duration=None):
    def check(info, *, incomplete=False):
        duration = info.get("duration")
        if incomplete and duration is None:
            return None
        if (not _number(duration) or not MIN_DURATION <= duration <= max_duration
                or info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}):
            return "Source duration is unavailable or outside the limit"
        if expected_duration is not None and abs(duration - expected_duration) > max(10, expected_duration * .08):
            return "Source duration does not match the recording"
        declared_size = info.get("filesize")
        if _number(declared_size) and declared_size > max_bytes:
            return "Source exceeds the byte limit"
        return None

    def progress(data):
        received = data.get("downloaded_bytes")
        if _number(received) and received > max_bytes:
            raise ValueError("Source exceeds the byte limit")
        # Some downloaders report a temporary filename but no byte counter.
        # Inspect only yt-dlp's own local output inside our temporary folder.
        for candidate in (output, Path(f"{output}.part")):
            if candidate.is_file() and candidate.stat().st_size > max_bytes:
                raise ValueError("Source exceeds the byte limit")

    return {
        **_options(), "format": "bestaudio[ext=m4a][acodec^=mp4a]",
        "outtmpl": str(output), "overwrites": True, "continuedl": False,
        "max_filesize": max_bytes, "match_filter": check,
        "progress_hooks": [progress], "postprocessors": [],
        "writethumbnail": False, "writeinfojson": False,
    }


def _download(downloader, video_id, output, max_bytes, check):
    result = downloader.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    if (not isinstance(result, dict) or result.get("id") != video_id or check(result)
            or result.get("ext") != "m4a" or result.get("vcodec") != "none"
            or not str(result.get("acodec", "")).startswith("mp4a")
            or not output.is_file() or not 0 < output.stat().st_size <= max_bytes):
        raise ValueError("Source download was incomplete")
    return {"id": video_id, "duration": float(result["duration"]), "size": output.stat().st_size}


def download(video_id, output_path, max_bytes, max_duration):
    from yt_dlp.extractor.youtube import YoutubeIE
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("Invalid video ID")
    output, max_bytes, max_duration = _destination(output_path, max_bytes, max_duration)
    options = _download_options(output, max_bytes, max_duration)
    with _client(options) as downloader:
        if not _reuse_clients:
            downloader.add_info_extractor(YoutubeIE())
        return _download(downloader, video_id, output, max_bytes, options["match_filter"])


def _candidate_policy():
    # -I -S excludes the application and site-packages from sys.path. Load
    # only this trusted sibling; no bot/HTTP/database libraries are imported.
    spec = importlib.util.spec_from_file_location("mediahub_music_candidates", Path(__file__).with_name("music_candidates.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(metadata, output_path, max_bytes, max_duration):
    from yt_dlp.extractor.youtube import YoutubeIE, YoutubeSearchIE
    if not isinstance(metadata, str) or len(metadata) > 4096:
        raise ValueError("Invalid recording metadata")
    value = json.loads(metadata)
    if (not isinstance(value, dict) or any(not isinstance(value.get(key), str)
            or not 0 < len(value[key].strip()) <= 300 for key in ("title", "artist"))):
        raise ValueError("Invalid recording identity")
    expected = value.get("duration")
    require_identity = value.get("require_identity", False)
    if type(require_identity) is not bool:
        raise ValueError("Invalid metadata verification mode")
    output, max_bytes, max_duration = _destination(output_path, max_bytes, max_duration)
    if expected is not None and (not _number(expected) or not MIN_DURATION <= expected <= max_duration):
        raise ValueError("Invalid recording duration")
    policy = _candidate_policy()
    query = policy.search_query(value["title"], value["artist"], expected, simple=require_identity)
    options = {**_download_options(output, max_bytes, max_duration, expected),
               "extract_flat": "in_playlist", "playlistend": 12}
    with _client(options) as downloader:
        if not _reuse_clients:
            downloader.add_info_extractor(YoutubeIE())
            downloader.add_info_extractor(YoutubeSearchIE())
        started = monotonic()
        entries = _search(downloader, query)["entries"]
        search_ms = round((monotonic() - started) * 1000)
        candidates = policy.rank_candidates(entries, value["title"], value["artist"], expected, max_duration,
            require_identity=require_identity)
        if not candidates:
            raise ValueError("No matching full-song metadata")
        downloader.params["extract_flat"] = False
        for index, candidate in enumerate(candidates):
            completed = False
            try:
                started = monotonic()
                result = _download(downloader, candidate["id"], output, max_bytes, options["match_filter"])
                result.update(candidates=candidates, candidate_index=index, search_ms=search_ms,
                              download_ms=round((monotonic() - started) * 1000))
                completed = True
                return result
            except Exception as error:
                message = str(error).casefold()
                if "sign in to confirm" in message or re.search(r"http (?:error )?429\b", message):
                    raise
            finally:
                if not completed:
                    output.unlink(missing_ok=True)
                    Path(f"{output}.part").unlink(missing_ok=True)
    raise ValueError("No usable full-song source")


def _command(arguments):
    try:
        command, *args = arguments
        if command == "search" and len(args) == 1:
            result = search(args[0])
        elif command == "download" and len(args) == 4:
            result = download(*args)
        elif command == "prepare" and len(args) == 4:
            result = prepare(*args)
        else:
            raise ValueError("Invalid command")
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False)
        if len(payload) > MAX_OUTPUT:
            raise ValueError("Response exceeds the limit")
        print(payload, flush=True)
        return 0
    except Exception as error:
        message = str(error).casefold()
        reason = next((label for marker, label in (
            ("no matching full-song metadata", "no_match"),
            ("sign in to confirm", "bot_check"), ("requested format", "format_unavailable"),
            ("timed out", "timeout"), ("certificate", "tls"),
            ("challenge", "challenge"),
        ) if marker in message), "unavailable")
        status = re.search(r"http (?:error )?(\d{3})", message)
        # Return a fixed category, never extractor messages or stream URLs.
        print(json.dumps({"error":"source_unavailable", "kind":type(error).__name__,
                          "reason":reason, "status":int(status[1]) if status else None}), flush=True)
        return 2


def main():
    global _reuse_clients
    arguments = sys.argv[1:]
    if arguments[:1] == ["--package"] and len(arguments) >= 3:
        _load_isolated_package(arguments[1])
        arguments = arguments[2:]
    if arguments != ["serve"]:
        return _command(arguments)
    _reuse_clients = True
    try:
        for _ in range(8):
            line = sys.stdin.buffer.readline(8193)
            if not line:
                break
            try:
                args = json.loads(line)
                if len(line) > 8192 or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                    return 2
            except (ValueError, UnicodeError):
                return 2
            _command(args)
    finally:
        if _shared_client is not None:
            _shared_client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
