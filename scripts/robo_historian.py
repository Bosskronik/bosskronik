"""Refresh ROBO Historian's public videos and follower counts (no API key)."""
from __future__ import annotations

import copy
import html
import json
import logging
import re
import urllib.request
from datetime import datetime, timezone

import update_videos as uv

YOUTUBE = "https://www.youtube.com/@RoboHistorian-k8q"
RUMBLE = "https://rumble.com/c/c-8015230"
CHANNEL_ID = "UCW9g6tstbyquJD9NWCpRycg"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=20) as response:
        return response.read()


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def timestamp(value):
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0


def future(value):
    return timestamp(value) > datetime.now(timezone.utc).timestamp()


def whole(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"\d[\d,]*", value.strip()):
        if re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", value.strip()):
            return int(value.strip().replace(",", ""))
    return None


def is_channel(node):
    return isinstance(node, dict) and any(
        isinstance(node.get(k), str) and node[k].rstrip("/").casefold() == RUMBLE.casefold()
        for k in ("url", "channel_url", "author_url")
    )


def parse_rumble(page):
    decoder = json.JSONDecoder()
    videos = {}
    counts = set()

    def consider(node):
        if is_channel(node) and "followers" in node:
            n = whole(node.get("followers"))
            if n is not None:
                counts.add(n)
        if node.get("object_type") != "video" or not is_channel(node.get("by")):
            return
        url = node.get("url")
        title = node.get("title")
        published = node.get("upload_date") or ""
        if not uv.is_rumble_watch(url) or not isinstance(title, str) or not title.strip():
            return
        if node.get("visibility") not in (None, "public") or node.get("is_processing") or future(published):
            return
        embed = node.get("eid")
        videos[url] = {
            "title": html.unescape(title).strip(),
            "rumble_url": url,
            "rumble_embed_url": f"https://rumble.com/embed/{embed}/" if isinstance(embed, str) and re.fullmatch(r"[A-Za-z0-9_-]+", embed) else None,
            "rumble_thumbnail": node.get("thumb") or "",
            "published": published,
            "duration": node.get("duration"),
            "format": "short" if node.get("is_short") else "long",
        }

    for match in re.finditer(r'\{"object_type"\s*:\s*"video"', page):
        try:
            item, _ = decoder.raw_decode(page, match.start())
        except ValueError:
            continue
        consider(item)

    # Some channel layouts keep the follower count in a separate channel object.
    if not counts:
        normalized = html.unescape(page)
        for match in re.finditer(re.escape(RUMBLE), normalized, re.I):
            start = normalized.rfind("{", max(0, match.start() - 1000), match.start())
            end = normalized.find("}", match.end(), match.end() + 1500)
            if start >= 0 and end >= 0:
                chunk = normalized[start:end + 1]
                try:
                    node = json.loads(chunk)
                except ValueError:
                    continue
                if is_channel(node):
                    n = whole(node.get("followers"))
                    if n is not None:
                        counts.add(n)
    if len(counts) > 1:
        logging.info("ROBO Historian: conflicting Rumble follower counts; keeping previous count")
    count = next(iter(counts)) if len(counts) == 1 else None
    ordered = sorted(videos.values(), key=lambda v: (timestamp(v["published"]), v["rumble_url"]), reverse=True)
    return ordered, count


def parse_youtube_count(page):
    try:
        data = uv.extract_initial_data(page)
    except (ValueError, json.JSONDecodeError):
        return None
    metadata = data.get("metadata", {}).get("channelMetadataRenderer", {})
    if metadata.get("externalId") and metadata["externalId"] != CHANNEL_ID:
        raise ValueError("unexpected YouTube channel")
    header = data.get("header") or {}
    candidates = []

    def add(value):
        if not isinstance(value, str):
            return
        value = value.strip()
        if re.fullmatch(r"No subscribers", value, re.I):
            candidates.append("0")
            return
        m = re.fullmatch(r"([\d.,]+[KMB]?)\s+subscribers?", value, re.I)
        if m and whole(m.group(1)) is not None:
            candidates.append(f"{whole(m.group(1)):,}")
        elif m and re.fullmatch(r"\d+(?:\.\d+)?[KMB]", m.group(1), re.I):
            candidates.append(m.group(1).upper())

    for root in (header, data.get("onResponseReceivedEndpoints", []), data.get("onResponseReceivedActions", []), data.get("contents", {})):
        for node in walk(root):
            about = node.get("aboutChannelViewModel")
            if isinstance(about, dict) and about.get("channelId") in (None, CHANNEL_ID):
                add(about.get("subscriberCountText"))
            sub = node.get("subscriberCountText")
            if isinstance(sub, dict):
                add(sub.get("simpleText"))
                add("".join(str(r.get("text", "")) for r in sub.get("runs", []) if isinstance(r, dict)))
            elif isinstance(sub, str):
                add(sub)
    for node in walk(header):
        for key in ("content", "accessibilityLabel", "simpleText"):
            add(node.get(key))
    return candidates[0] if candidates else None


def match_youtube(video, youtube):
    same = [y for y in youtube if y.get("format") == video.get("format")]
    title = uv.normalize_title(video.get("title", ""))
    exact = [y for y in same if uv.normalize_title(y.get("title", "")) == title]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None
    matched = uv.match_rumble({"title": video.get("title", ""), "format": video.get("format")}, [
        {"title": y.get("title", ""), "format": y.get("format"), "_video": y} for y in same
    ])
    return matched.get("_video") if matched else None


def refresh_robo(previous):
    result = copy.deepcopy(previous or {})
    result["name"] = "ROBO Historian"
    result["youtube_channel"] = YOUTUBE
    result["rumble_channel"] = RUMBLE
    platforms = result.setdefault("platforms", {})
    for key, label in (("youtube", "subscribers"), ("rumble", "followers")):
        platforms.setdefault(key, {"count": None, "label": label})

    def set_count(key, value):
        if value is None:
            return
        previous_count = platforms[key].get("count")
        current = 0 if str(value).strip() == "0" else None
        old = whole(previous_count)
        if current == 0 and old is not None and old > 0:
            logging.info("ROBO Historian %s: ignored sudden zero; keeping %s", key, previous_count)
            return
        platforms[key]["count"] = f"{value:,}" if isinstance(value, int) else str(value)

    rumble, youtube = [], []
    try:
        page = fetch(RUMBLE).decode("utf-8", "replace")
        rumble, count = parse_rumble(page)
        set_count("rumble", count)
        if not rumble:
            logging.info("ROBO Historian: no public Rumble videos read; keeping previous video")
    except Exception as error:
        logging.info("ROBO Historian: Rumble unavailable; keeping previous data (%s)", error)

    try:
        rss = fetch(f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}")
        youtube = uv.parse_rss(rss)
        if not youtube:
            raise ValueError("empty YouTube feed")
    except Exception as error:
        logging.info("ROBO Historian: YouTube feed unavailable (%s)", error)
        try:
            page = fetch(YOUTUBE + "/videos?hl=en&gl=US").decode("utf-8", "replace")
            youtube = uv.parse_videos_page(page)
        except Exception as fallback_error:
            logging.info("ROBO Historian: YouTube videos unavailable (%s)", fallback_error)
    youtube = [y for y in youtube if not future(y.get("published"))]

    try:
        page = fetch(YOUTUBE + "/about?hl=en&gl=US").decode("utf-8", "replace")
        count = parse_youtube_count(page)
        if count is None:
            logging.info("ROBO Historian: YouTube does not display a public subscriber count")
        set_count("youtube", count)
    except Exception as error:
        logging.info("ROBO Historian: YouTube count unavailable; keeping previous count (%s)", error)

    if rumble:
        newest = rumble[0]
        yt = match_youtube(newest, youtube)
        previous_latest = result.get("latest") or {}
        latest = dict(newest)
        if yt:
            latest.update({
                "id": yt["id"],
                "youtube_url": yt["url"],
                "thumb": yt["thumb"],
                "youtube_published": yt.get("published") or "",
            })
        elif previous_latest.get("rumble_url") == newest["rumble_url"]:
            for key in ("id", "youtube_url", "thumb", "youtube_published"):
                if key in previous_latest:
                    latest[key] = previous_latest[key]
        latest["thumb"] = latest.get("thumb") or latest.get("rumble_thumbnail") or ""
        result["latest"] = latest
        result["videos"] = rumble[:10]

    logging.info("ROBO Historian: latest=%s; YouTube=%s; Rumble=%s",
                 (result.get("latest") or {}).get("rumble_url"),
                 platforms["youtube"].get("count"), platforms["rumble"].get("count"))
    return result
