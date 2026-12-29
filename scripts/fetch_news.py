import datetime
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

RULES_PATH = "config/page_rules.json"
NEWS_PATH = "data/news.json"
LEDGER_PATH = "data/state_ledger.json"
PENDING_RENDER_PATH = "out/pending_render.json"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; ReelPulseNewsBot/1.0; +https://github.com/97vkverma/News)"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def clean_text(raw):
    if not raw:
        return ""
    txt = html.unescape(str(raw))
    txt = TAG_RE.sub(" ", txt)
    txt = WS_RE.sub(" ", txt).strip()
    return txt


def local_tag(tag):
    return tag.split("}")[-1].lower() if "}" in tag else tag.lower()


def domain_of(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host.removeprefix("www.")
    except Exception:
        return ""


def is_allowed_domain(url, allowed_domains):
    if not url or not url.startswith(("https://", "http://")):
        return False
    host = domain_of(url)
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in allowed_domains)


def parse_pub_date(date_str):
    if not date_str:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_str.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.datetime.fromisoformat(date_str.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def fetch_url_bytes(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed_items(xml_bytes, source):
    root = ET.fromstring(xml_bytes)
    items = []
    root_name = local_tag(root.tag)

    nodes = []
    if root_name == "feed":
        nodes = [el for el in root if local_tag(el.tag) == "entry"]
    else:
        for ch in root:
            if local_tag(ch.tag) == "channel":
                nodes = [el for el in ch if local_tag(el.tag) == "item"]
                break
        if not nodes:
            nodes = [el for el in root.iter() if local_tag(el.tag) == "item"]

    for node in nodes:
        title = ""
        link = ""
        summary = ""
        content = ""
        pub_raw = ""
        image_url = ""

        for child in node:
            t = local_tag(child.tag)
            txt = (child.text or "").strip()
            if t == "title" and not title:
                title = clean_text(txt)
            elif t == "link" and not link:
                href = child.attrib.get("href", "").strip()
                link = href or txt
            elif t in ("description", "summary") and not summary:
                summary = clean_text(txt)
            elif t in ("encoded", "content") and not content:
                content = clean_text(txt)
            elif t in ("pubdate", "published", "updated", "date") and not pub_raw:
                pub_raw = txt
            elif t in ("thumbnail", "content") and not image_url:
                u = child.attrib.get("url", "").strip()
                if u.startswith(("https://", "http://")):
                    image_url = u
            elif t == "enclosure" and not image_url:
                ctype = child.attrib.get("type", "")
                u = child.attrib.get("url", "").strip()
                if ctype.startswith("image/") and u.startswith(("https://", "http://")):
                    image_url = u

        if not title or not link:
            continue

        body_text = content if len(content) > len(summary) else summary
        items.append({
            "title": title,
            "url": link,
            "summary": body_text or summary,
            "published_at": parse_pub_date(pub_raw),
            "image_url": image_url,
            "source_id": source.get("id", "official"),
            "source_name": source.get("name", "Official Source"),
            "region": source.get("region", "GLOBAL"),
            "category": source.get("category", "General"),
        })
    return items


def extract_key_points_deterministic(title, summary, source_name, category):
    points = []
    if summary:
        parts = [p.strip() for p in SENTENCE_SPLIT_RE.split(summary) if len(p.strip()) >= 24]
        for p in parts[:5]:
            if len(p) > 170:
                p = p[:167].rstrip() + "..."
            points.append(p)
    if not points:
        points.append(title)
    if len(points) < 3:
        points.append(f"Reported under {category} by {source_name}.")
    if len(points) < 4:
        points.append("Check official source link in caption for full details and updates.")
    return points[:6]


def enrich_with_gemini(article):
    if not GEMINI_API_KEY:
        return None
    prompt = (
        "Summarize this verified official news item into strict JSON with keys:\n"
        '{"headline": "concise 6-12 word headline", "key_points": ["point 1", ... 4 to 5 crisp factual points max 130 chars each], '
        '"headline_hi": "Hindi translation of headline", "key_points_hi": ["Hindi translation of each point"]}\n'
        "Use ONLY facts present in the source text. Do not invent numbers, dates, or quotes.\n\n"
        f"Source: {article['source_name']}\n"
        f"Title: {article['title']}\n"
        f"Details: {article['summary'][:1800]}"
    )
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={urllib.parse.quote(GEMINI_API_KEY)}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        kps = [clean_text(x) for x in parsed.get("key_points", []) if clean_text(x)]
        if len(kps) >= 2:
            return {
                "headline": clean_text(parsed.get("headline")) or article["title"],
                "key_points": kps[:6],
                "headline_hi": clean_text(parsed.get("headline_hi")),
                "key_points_hi": [clean_text(x) for x in parsed.get("key_points_hi", []) if clean_text(x)][:6],
            }
    except Exception as exc:
        print(f"WARN: Gemini enrichment skipped for '{article['title'][:40]}': {exc}", file=sys.stderr)
    return None


def is_devanagari(text):
    return bool(re.search(r"[\u0900-\u097F]", str(text or "")))


def translate_to_hindi_free(text, timeout=6):
    clean = clean_text(text)
    if not clean:
        return ""
    if is_devanagari(clean):
        return clean
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single?"
            + urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "hi", "dt": "t", "q": clean})
        )
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list) and data and isinstance(data[0], list):
            joined = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
            if joined and is_devanagari(joined):
                return joined
    except Exception:
        pass
    return ""


def build_caption(record, presented_by):
    is_hi = is_devanagari(record.get("title", "")) or (
        record.get("source_id") == "bbc_hindi"
    )
    bullets = "\n".join(f"• {p}" for p in record["key_points"][:5])
    if is_hi:
        return "\n".join([
            f"ब्रेकिंग न्यूज़ | {record['title']}",
            "",
            bullets,
            "",
            f"क्षेत्र: {record['region']} | विषय: {record['category']}",
            f"स्रोत: {record['source_name']} ({record['official_source_domain']})",
            f"आधिकारिक लिंक: {record['official_source_url']}",
            f"प्रस्तुतकर्ता: {presented_by}",
            "",
            "#NewsUpdate #HindiNews #OfficialSource #Headlines",
        ])
    lines = [
        f"BREAKING | {record['title']}",
        "",
        bullets,
        "",
        f"Region: {record['region']} | Category: {record['category']}",
        f"Source: {record['source_name']} ({record['official_source_domain']})",
        f"Official Link: {record['official_source_url']}",
        f"Presented by: {presented_by}",
        "",
        "#NewsUpdate #VerifiedNews #OfficialSource #Headlines",
    ]
    return "\n".join(lines)


def main():
    rules = load_json(RULES_PATH, {})
    ledger = load_json(LEDGER_PATH, {"entries": {}, "posted_files": {}})
    seen_entries = ledger.setdefault("entries", {})

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_str = now_utc.date().isoformat()
    max_age_hours = int(rules.get("max_article_age_hours", 72))
    max_fetch_items = int(rules.get("max_fetch_items", 80))
    max_per_source = max(1, int(rules.get("max_items_per_source", 4)))
    presented_by = rules.get("presented_by", "NewsPulse Official")
    allowed_domains = [d.lower().lstrip(".") for d in rules.get("allowed_domains", [])]
    region_templates = rules.get("region_templates", {})
    default_template = region_templates.get("default", "swiss_navy")
    sources = [s for s in rules.get("official_sources", []) if s.get("enabled", True)]

    existing_news = load_json(NEWS_PATH, {"updated_at": today_str, "articles": []})
    existing_pending = load_json(PENDING_RENDER_PATH, {"updated_at": today_str, "jobs": []})

    # Reuse previously translated Hindi strings so we avoid redundant calls across runs
    prev_hi_map = {}
    for prev_art in existing_news.get("articles", []):
        if prev_art.get("id") and prev_art.get("title_hi"):
            prev_hi_map[prev_art["id"]] = (
                prev_art.get("title_hi", ""),
                prev_art.get("key_points_hi", []),
            )

    by_source = {}
    for src in sources:
        url = src.get("url", "").strip()
        if not url:
            continue
        try:
            xml_bytes = fetch_url_bytes(url, timeout=15)
            parsed = parse_feed_items(xml_bytes, src)
            valid = []
            for art in parsed:
                if not is_allowed_domain(art["url"], allowed_domains):
                    continue
                pub_dt = art["published_at"]
                if pub_dt and (now_utc - pub_dt).total_seconds() > max_age_hours * 3600:
                    continue
                valid.append(art)
            valid.sort(
                key=lambda x: x["published_at"] or datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc),
                reverse=True,
            )
            by_source[src["id"]] = valid[:max_per_source]
            print(f"Fetched {len(parsed)} ({len(by_source[src['id']])} kept) from {src.get('name')} ({url})")
        except Exception as exc:
            print(f"WARN: Failed fetching {src.get('name')} ({url}): {exc}", file=sys.stderr)

    # Interleave sources round-robin so no single fast feed starves other sources
    all_raw = []
    for slot in range(max_per_source):
        for src in sources:
            bucket = by_source.get(src["id"], [])
            if slot < len(bucket):
                all_raw.append(bucket[slot])

    news_out = []
    pending_jobs = []
    seen_titles_run = set()

    for art in all_raw:
        if len(news_out) >= max_fetch_items:
            break

        norm_title = re.sub(r"[^a-z0-9\u0900-\u097f]+", " ", art["title"].lower()).strip()
        if not norm_title or norm_title in seen_titles_run:
            continue
        seen_titles_run.add(norm_title)

        dedupe_hash = hashlib.sha256(f"{norm_title}|{art['source_id']}".encode("utf-8")).hexdigest()[:12]
        news_id = f"news_{dedupe_hash}"
        dom = domain_of(art["url"])

        enriched = enrich_with_gemini(art) if (news_id not in seen_entries) else None
        if enriched:
            headline = enriched["headline"]
            key_points = enriched["key_points"]
            headline_hi = enriched.get("headline_hi", "")
            key_points_hi = enriched.get("key_points_hi", [])
        else:
            headline = art["title"]
            key_points = extract_key_points_deterministic(
                art["title"], art["summary"], art["source_name"], art["category"]
            )
            if is_devanagari(headline):
                headline_hi = headline
                key_points_hi = key_points
            elif news_id in prev_hi_map:
                headline_hi, key_points_hi = prev_hi_map[news_id]
            else:
                headline_hi = translate_to_hindi_free(headline)
                key_points_hi = [
                    translate_to_hindi_free(kp) or kp for kp in key_points[:4]
                ] if headline_hi else []

        record = {
            "id": news_id,
            "title": headline,
            "title_hi": headline_hi,
            "summary": art["summary"],
            "key_points": key_points,
            "key_points_hi": key_points_hi,
            "source_id": art["source_id"],
            "source_name": art["source_name"],
            "official_source_url": art["url"],
            "official_source_domain": dom,
            "region": art["region"],
            "category": art["category"],
            "published_at": (art["published_at"] or now_utc).isoformat(),
            "image_url": art["image_url"],
            "presented_by": presented_by,
        }
        news_out.append(record)

        if news_id not in seen_entries:
            template_id = region_templates.get(art["region"], default_template)
            job_id = f"{news_id}_{art['region']}_NEWS"
            caption = build_caption(record, presented_by)
            pending_jobs.append({
                "job_id": job_id,
                "dedupe_hash": dedupe_hash,
                "news_id": news_id,
                "movie_id": news_id,
                "region": art["region"],
                "category": art["category"],
                "window_type": "NEWS",
                "milestone": "BREAKING",
                "template_id": template_id,
                "target_image_path": f"out/queue/{job_id}.png",
                "target_story_path": f"out/queue/{job_id}_story.png",
                "target_meta_path": f"out/queue/{job_id}.json",
                "fields": {
                    "headline": headline,
                    "headline_hi": headline_hi,
                    "key_points": key_points,
                    "key_points_hi": key_points_hi,
                    "source_name": art["source_name"],
                    "official_source_url": art["url"],
                    "official_source_domain": dom,
                    "category": art["category"],
                    "region": art["region"],
                    "published_at": record["published_at"],
                    "presented_by": presented_by,
                    "image_url": art["image_url"],
                },
                "caption": caption,
            })
            seen_entries[news_id] = {
                "fetched_at": now_utc.isoformat(),
                "source_id": art["source_id"],
                "title": headline,
                "sent_milestones": ["QUEUED"],
            }

    # If all feeds temporarily failed, preserve previously fetched data rather than wiping it
    if not news_out and existing_news.get("articles"):
        print("WARN: Zero new items fetched from feeds; preserving existing data/news.json.", file=sys.stderr)
        return

    # Append any newly queued jobs to existing unpushed pending jobs
    existing_ids = {j.get("job_id") for j in existing_pending.get("jobs", [])}
    merged_jobs = list(existing_pending.get("jobs", []))
    for j in pending_jobs:
        if j["job_id"] not in existing_ids:
            merged_jobs.append(j)

    save_json(NEWS_PATH, {"updated_at": today_str, "fetched_at": now_utc.isoformat(), "articles": news_out})
    save_json(LEDGER_PATH, ledger)
    save_json(PENDING_RENDER_PATH, {"updated_at": today_str, "jobs": merged_jobs})
    print(f"Fetched {len(news_out)} verified items across {len([k for k, v in by_source.items() if v])} sources; added {len(pending_jobs)} new jobs (total pending: {len(merged_jobs)}).")


if __name__ == "__main__":
    main()
