#!/usr/bin/env python3
"""Refresh data/videos.json from BossKronik's public YouTube uploads.

Prefers the public channel RSS feed (no API key). If that feed does not
return Atom XML, falls back to the public /videos tab, which lists only
videos YouTube is already showing on the channel. Scheduled and private
videos are not included. The file is rewritten only when the public list
or the channel counts actually change.
"""

from __future__ import annotations

import copy
import html
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from xml.etree import ElementTree

CHANNEL_ID = "UCQzwqsRr5IfwatqzGlUWxyg"
RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
VIDEOS_PAGE = "https://www.youtube.com/@bosskronik/videos"
ABOUT_PAGE = "https://www.youtube.com/@bosskronik/about"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "videos.json"
UA = "Mozilla/5.0 (compatible; BossKronikSite/1.0; +https://bosskronik.github.io/bosskronik/)"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def fetch(url: str, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    last_error: Exception | None = None
    for _ in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            last_error = error
            if error.code in (404, 400, 401, 403):
                raise
        except urllib.error.URLError as error:
            last_error = error
    raise RuntimeError(f"failed to fetch {url}: {last_error}")


def clean_title(title: str) -> str:
    cleaned = re.sub(r"\bPOV\b", "", title, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+\|", " |", cleaned)
    cleaned = re.sub(r"\|\s+", "| ", cleaned)
    return cleaned.strip(" -|")


def video_record(video_id: str, title: str, published: str | None = None, format: str | None = None) -> dict:
    record = {
        "id": video_id,
        "title": clean_title(title),
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "thumb": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    }
    if published:
        record["published"] = published
    if format:
        record["format"] = format
    return record


def parse_rss(payload: bytes) -> list[dict]:
    root = ElementTree.fromstring(payload)
    videos = []
    for entry in root.findall("atom:entry", NS):
        video_id = (entry.findtext("yt:videoId", default="", namespaces=NS) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=NS) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=NS) or "").strip()
        if not video_id or not title:
            continue
        link = entry.find("atom:link", NS)
        href = link.attrib.get("href", "") if link is not None else ""
        fmt = "short" if "/shorts/" in href else ("long" if "/watch" in href else None)
        record = video_record(video_id, title, published or None, fmt)
        if href:
            record["source_url"] = href
        videos.append(record)
    return videos


def extract_initial_data(html: str) -> dict:
    marker = "ytInitialData"
    start = html.find(marker)
    if start < 0:
        raise ValueError("ytInitialData missing")
    start = html.find("{", start)
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(html[start:], start):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[start : index + 1])
    raise ValueError("ytInitialData was not closed")


def text_content(node: dict | None) -> str:
    if not isinstance(node, dict):
        return ""
    if isinstance(node.get("content"), str):
        return node["content"]
    if isinstance(node.get("simpleText"), str):
        return node["simpleText"]
    return ""


def parse_videos_page(html: str) -> list[dict]:
    data = extract_initial_data(html)
    found: list[dict] = []
    seen: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            metadata = node.get("metadata")
            if isinstance(metadata, dict) and "lockupMetadataViewModel" in metadata:
                lockup = metadata["lockupMetadataViewModel"]
                title = text_content(lockup.get("title"))
                video_ids = []

                def find_ids(item) -> None:
                    if isinstance(item, dict):
                        video_id = item.get("videoId")
                        if isinstance(video_id, str) and len(video_id) == 11:
                            video_ids.append(video_id)
                        for value in item.values():
                            find_ids(value)
                    elif isinstance(item, list):
                        for value in item:
                            find_ids(value)

                find_ids(node)
                video_id = next((item for item in video_ids if item not in seen), "")
                if video_id and title:
                    seen.add(video_id)
                    found.append(video_record(video_id, title, format="long"))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return found


def parse_channel_counts(*pages: str) -> dict:
    counts = {}
    combined = "\n".join(pages)
    patterns = {
        "subs": r'"content":"([\d.,]+[KMB]?) subscribers"',
        "videos": r'"content":"([\d.,]+) videos"',
        "views": r'"viewCountText":"([\d.,]+) views"',
    }
    fallbacks = {
        "subs": r'"subscriberCountText"\s*:\s*"([\d.,]+[KMB]?) subscribers"',
        "videos": r'"videoCountText"\s*:\s*"([\d.,]+) videos"',
        "views": r'"viewCountText"\s*:\s*"([\d.,]+) views"',
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, combined, re.IGNORECASE)
        if not match:
            match = re.search(fallbacks[key], combined, re.IGNORECASE)
        if match:
            counts[key] = match.group(1).upper() if key == "subs" else match.group(1)
    return counts


def load_existing() -> dict:
    if not OUT.exists():
        return {}
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def signature(payload: dict) -> str:
    stable = {
        "videos": payload.get("videos") or [],
        "sessions": payload.get("sessions") or [],
        "channel": payload.get("channel") or {},
        "rumble": payload.get("rumble") or {},
    }
    return json.dumps(stable, ensure_ascii=False, sort_keys=True)


RUMBLE_CHANNEL = "https://rumble.com/user/Bosskronik"
RUMBLE_SHORTS = RUMBLE_CHANNEL + "/shorts"
RUMBLE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def rumble_fetch(url: str) -> tuple[str, str]:
    request = urllib.request.Request(url, headers={
        "User-Agent": RUMBLE_UA,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", "replace"), response.geturl()


def normalize_title(title: str) -> str:
    title = html.unescape(unicodedata.normalize("NFKC", str(title or ""))).casefold()
    title = re.sub(r"\b(?:pov|shorts)\b", " ", title)
    title = title.replace("'", "").replace("’", "")
    return " ".join(re.findall(r"[^\W_]+", title, flags=re.UNICODE))


def is_rumble_watch(url) -> bool:
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://rumble\.com/(?:v[a-z0-9]+(?:-[^/?#\s]*)?\.html|shorts/v[a-z0-9]+)", url
    ))


def is_rumble_embed(url) -> bool:
    return isinstance(url, str) and bool(re.fullmatch(r"https://rumble\.com/embed/[A-Za-z0-9_-]+/?", url))


def parse_rumble(page: str) -> list[dict]:
    decoder = json.JSONDecoder()
    found = []
    seen = set()
    for match in re.finditer(r'\{"object_type"\s*:\s*"video"', page):
        try:
            item, _ = decoder.raw_decode(page, match.start())
        except json.JSONDecodeError:
            continue
        author = item.get("by") or {}
        author_url = str(author.get("url") or "").rstrip("/").casefold()
        if author_url != RUMBLE_CHANNEL.casefold():
            continue
        url = item.get("url")
        title = item.get("title")
        if not is_rumble_watch(url) or not title or url in seen:
            continue
        if item.get("visibility") not in (None, "public") or item.get("is_processing"):
            continue
        published = item.get("upload_date") or ""
        if published:
            try:
                date = datetime.fromisoformat(published.replace("Z", "+00:00"))
                if date.tzinfo and date > datetime.now(timezone.utc):
                    continue
            except ValueError:
                pass
        seen.add(url)
        found.append({
            "title": title,
            "rumble_url": url,
            "rumble_thumbnail": item.get("thumb") or "",
            "duration": item.get("duration"),
            "published": published,
            "format": "short" if item.get("is_short") else "long",
        })
    if not found:
        raise ValueError("Rumble page contained no public BossKronik videos")
    return found


def match_rumble(video: dict, catalog: list[dict]) -> dict | None:
    title = normalize_title(video.get("title", ""))
    if not title:
        return None
    fmt = video.get("format")
    candidates = [r for r in catalog if not fmt or r.get("format") == fmt]
    exact_matches = [r for r in candidates if normalize_title(r.get("title", "")) == title]
    if exact_matches:
        # Duplicate uploads with the same title are ambiguous unless one is unique.
        return exact_matches[0] if len(exact_matches) == 1 else None

    scored = []
    for candidate in candidates:
        other = normalize_title(candidate.get("title", ""))
        if not other:
            continue
        # Never confuse different episode numbers or different games.
        if re.findall(r"\d+", title) != re.findall(r"\d+", other):
            continue
        a, b = set(title.split()), set(other.split())
        if len(a) < 3 or len(b) < 3:
            continue
        ratio = SequenceMatcher(None, title, other).ratio()
        overlap = len(a & b) / len(a | b)
        if ratio >= 0.94 and overlap >= 0.85:
            scored.append((ratio, candidate))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if not scored:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.03:
        return None
    return scored[0][1]


def verify_rumble(video: dict) -> dict:
    url = video["rumble_url"]
    endpoint = "https://rumble.com/api/Media/oembed.json?url=" + urllib.parse.quote(url, safe="")
    body, _ = rumble_fetch(endpoint)
    data = json.loads(body)
    author = str(data.get("author_url") or "").rstrip("/").casefold()
    if author != RUMBLE_CHANNEL.casefold():
        raise ValueError(f"unexpected Rumble author for {url}")
    if normalize_title(data.get("title", "")) != normalize_title(video["title"]):
        raise ValueError(f"Rumble title changed for {url}")
    embed = re.search(r'<iframe\b[^>]*\bsrc=["\']([^"\']+)["\']', data.get("html") or "", re.I)
    embed_url = html.unescape(embed.group(1)) if embed else ""
    if embed_url and not is_rumble_embed(embed_url):
        raise ValueError(f"unexpected Rumble embed for {url}")
    result = dict(video)
    result["rumble_embed_url"] = embed_url or None
    if data.get("thumbnail_url"):
        result["rumble_thumbnail"] = data["thumbnail_url"]
    if data.get("duration") is not None:
        result["duration"] = data["duration"]
    result["verified"] = True
    return result


def add_rumble(payload: dict, existing: dict) -> None:
    previous = existing.get("rumble") or {}
    catalog = {
        r["rumble_url"]: dict(r)
        for r in previous.get("catalog", [])
        if is_rumble_watch(r.get("rumble_url"))
    }
    blocked = False

    def collect(url: str) -> tuple[bool, bool]:
        nonlocal blocked
        if blocked:
            return False, False
        try:
            page, _ = rumble_fetch(url)
            found = parse_rumble(page)
        except Exception as error:
            print(f"Rumble listing unavailable ({url}): {error}", file=sys.stderr)
            if isinstance(error, urllib.error.HTTPError) and error.code in (403, 429):
                blocked = True
            return False, False
        for item in found:
            old = catalog.get(item["rumble_url"])
            if old and normalize_title(old.get("title", "")) == normalize_title(item["title"]):
                merged = dict(old)
                merged.update({k: v for k, v in item.items() if k != "rumble_thumbnail"})
                if not merged.get("rumble_thumbnail"):
                    merged["rumble_thumbnail"] = item["rumble_thumbnail"]
                catalog[item["rumble_url"]] = merged
            else:
                catalog[item["rumble_url"]] = item
        current = 1
        parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if parsed.get("page"):
            current = int(parsed["page"][0])
        has_next = f"/user/Bosskronik?page={current + 1}" in html.unescape(page)
        return True, has_next

    content = {}
    try:
        content = json.loads((ROOT / "content.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    highlights = [dict(h, format=h.get("format") or "long")
                  for h in content.get("highlights", []) if isinstance(h, dict) and h.get("id")]

    main_ok, has_next = collect(RUMBLE_CHANNEL)
    collect(RUMBLE_SHORTS)

    now = datetime.now(timezone.utc)
    archive_checked = previous.get("archive_checked")
    archive_due = True
    if archive_checked:
        try:
            archive_due = (now - datetime.fromisoformat(archive_checked)).total_seconds() >= 86400
        except (ValueError, TypeError):
            pass

    full_targets = list(payload["sessions"]) + highlights
    unmatched_ids = sorted({
        str(v.get("id")) for v in full_targets if not match_rumble(v, list(catalog.values()))
    })
    known_unmatched = set(previous.get("unmatched_full") or [])
    if main_ok and unmatched_ids and (
        archive_due or any(i not in known_unmatched for i in unmatched_ids)
    ):
        number = 2
        while has_next and number <= 10 and not blocked:
            if all(match_rumble(v, list(catalog.values())) for v in full_targets):
                break
            ok, has_next = collect(f"{RUMBLE_CHANNEL}?page={number}")
            if not ok:
                break
            number += 1
        if not blocked and (not has_next or all(match_rumble(v, list(catalog.values())) for v in full_targets)):
            archive_checked = now.isoformat()

    checked: set[str] = set()

    def verified(item: dict | None) -> dict | None:
        nonlocal blocked
        if not item:
            return None
        url = item["rumble_url"]
        item = catalog.get(url, item)
        if item.get("verified") or url in checked or blocked:
            return item if item.get("verified") else None
        checked.add(url)
        try:
            result = verify_rumble(item)
            catalog[url] = result
            return result
        except Exception as error:
            print(f"Rumble verification unavailable ({url}): {error}", file=sys.stderr)
            if isinstance(error, urllib.error.HTTPError) and error.code in (403, 429):
                blocked = True
            return None

    def attach(video: dict) -> dict:
        result = dict(video)
        for key in ("rumble_url", "rumble_embed_url", "rumble_thumbnail", "rumble_duration", "rumble_published"):
            result.pop(key, None)
        match = verified(match_rumble(video, list(catalog.values())))
        result.update({
            "rumble_url": match["rumble_url"] if match else None,
            "rumble_embed_url": match.get("rumble_embed_url") if match else None,
            "rumble_thumbnail": match.get("rumble_thumbnail") if match else None,
        })
        if match:
            result["rumble_duration"] = match.get("duration")
            result["rumble_published"] = match.get("published")
        return result

    payload["videos"] = [attach(v) for v in payload["videos"]]
    payload["sessions"] = [attach(v) for v in payload["sessions"]]
    mapped_highlights = [attach(v) for v in highlights]

    # Provide verified Rumble sessions directly as a fallback when YouTube and
    # Rumble do not yet share enough full-length uploads.
    fallback = []
    full = sorted(
        (r for r in catalog.values() if r.get("format") == "long" and (r.get("duration") or 0) >= 600),
        key=lambda r: r.get("published") or "",
        reverse=True,
    )
    for item in full[:5]:
        match = verified(item)
        if match:
            fallback.append({k: match.get(k) for k in (
                "title", "rumble_url", "rumble_embed_url", "rumble_thumbnail",
                "duration", "published", "format"
            )})

    payload["rumble"] = {
        "channel_url": RUMBLE_CHANNEL,
        "highlights": mapped_highlights,
        "sessions": fallback,
        "catalog": sorted(catalog.values(), key=lambda r: (r.get("published") or "", r["rumble_url"]), reverse=True),
        "archive_checked": archive_checked,
        "unmatched_full": sorted({
            str(v.get("id")) for v in full_targets if not match_rumble(v, list(catalog.values()))
        }),
    }
    matched = sum(1 for v in payload["videos"] if v.get("rumble_url"))
    print(f"Rumble: matched {matched}/{len(payload['videos'])} latest videos; "
          f"{sum(1 for v in payload['sessions'] if v.get('rumble_url'))}/{len(payload['sessions'])} full sessions.")


def main() -> int:
    try:
        return update_all()
    except (RuntimeError, urllib.error.URLError, TimeoutError) as error:
        existing = load_existing()
        if not existing.get("videos"):
            raise
        print(f"YouTube update unavailable ({error}); keeping previous YouTube data.", file=sys.stderr)
        payload = copy.deepcopy(existing)
        add_rumble(payload, existing)
        return save_payload(payload, existing)


def update_all() -> int:
    fetched_via = "rss"
    try:
        rss = fetch(RSS_URL)
        videos = parse_rss(rss)
        if not videos:
            raise ValueError("RSS feed had no entries")
    except Exception as error:
        print(f"RSS unavailable ({error}). Using the public videos tab.", file=sys.stderr)
        fetched_via = "channel-videos-page"
        page = fetch(VIDEOS_PAGE).decode("utf-8", "replace")
        videos = parse_videos_page(page)
        if not videos:
            raise RuntimeError("No public YouTube videos found")
        about = ""
        try:
            about = fetch(ABOUT_PAGE).decode("utf-8", "replace")
        except Exception as about_error:
            print(f"Channel about page skipped ({about_error}).", file=sys.stderr)
        counts = parse_channel_counts(page, about)
    else:
        counts = {}
        try:
            about = fetch(ABOUT_PAGE).decode("utf-8", "replace")
            counts = parse_channel_counts(about)
        except Exception as about_error:
            print(f"Channel counts skipped ({about_error}).", file=sys.stderr)

    existing = load_existing()
    shorts = {v["id"] for v in videos if v.get("format") == "short"}
    sessions = []
    if fetched_via == "channel-videos-page":
        sessions = [dict(v, format="long") for v in videos if v["id"] not in shorts]
    else:
        try:
            page = fetch(VIDEOS_PAGE).decode("utf-8", "replace")
            by_id = {v["id"]: v for v in videos}
            for v in parse_videos_page(page):
                if v["id"] not in shorts:
                    sessions.append(dict(by_id.get(v["id"], v), format="long"))
        except Exception as error:
            print(f"Long-form videos page skipped ({error}).", file=sys.stderr)
    if not sessions:
        # Preserve previously verified sessions; never promote a Short.
        previous = list(existing.get("sessions") or [])
        known = {v["id"] for v in previous}
        candidates = [v for v in videos if v.get("format") == "long" and v["id"] not in known]
        sessions = candidates + previous
        sessions = [v for v in sessions if v.get("id") not in shorts and v.get("format") == "long"]
    sessions = sessions[:5]
    channel = dict(existing.get("channel") or {})
    previous_subs = str(channel.get("subs") or "")
    new_subs = str(counts.get("subs") or "")
    # Keep an exact subscriber count when YouTube only reports a rounded one.
    if re.fullmatch(r"[\d,]+", previous_subs) and re.fullmatch(r"[\d.]+[KMB]", new_subs):
        multiplier = {"K": 1000, "M": 1000000, "B": 1000000000}[new_subs[-1]]
        rounded_subs = float(new_subs[:-1]) * multiplier
        decimals = len(new_subs[:-1].split(".")[1]) if "." in new_subs else 0
        tolerance = multiplier / (10 ** decimals)
        if abs(int(previous_subs.replace(",", "")) - rounded_subs) <= tolerance:
            counts = dict(counts)
            counts["subs"] = previous_subs
    channel.update(counts)
    videos = videos[:15]
    payload = {
        "channel_id": CHANNEL_ID,
        "source": RSS_URL,
        "fetched_via": fetched_via,
        "channel": channel,
        "videos": videos,
        "sessions": sessions,
    }
    add_rumble(payload, existing)
    return save_payload(payload, existing)


def save_payload(payload: dict, existing: dict) -> int:
    videos = payload["videos"]
    fetched_via = payload.get("fetched_via", "rss")
    if existing and signature(existing) == signature(payload):
        print(f"No change ({len(videos)} public videos via {fetched_via}).")
        return 0

    payload["updated"] = datetime.now(timezone.utc).isoformat()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(videos)} public videos via {fetched_via}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
