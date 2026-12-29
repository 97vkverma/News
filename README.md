# NewsPulse — Automated Official News Channel (`97vkverma/News`)

Companion repository for **ReelPulse Studio** (Google AI Studio). Fetches verified news from official RSS/Atom feeds (PIB India, DD News, BBC World/India, UN News, WHO, The Hindu, NASA), extracts structured key points, and automates Facebook **Feed photos**, **Stories**, and **Reels** (30–50 seconds).

## Required GitHub Secrets
Add these under **Settings → Secrets and variables → Actions**:
- `FB_PAGE_ID` — Numeric Facebook Page ID for your News channel.
- `FB_PAGE_ACCESS_TOKEN` — Long-lived Page Access Token with `pages_manage_posts` and `pages_read_engagement`.
- `GEMINI_API_KEY` *(optional)* — If set, `scripts/fetch_news.py` uses Gemini to summarize 4–5 crisp key points and Hindi translations. Without it, deterministic bullet extraction runs automatically.

## Fine-Grained GitHub PAT (for ReelPulse Studio)
Create a token named `ReelPulse-News` scoped to `97vkverma/News`:
- **Actions**: Read and write
- **Contents**: Read and write
- **Metadata**: Read-only

## Rules & Controls (`config/page_rules.json`)
- `publish_batch_size`: Number of posts published per run (`null` = all queued).
- `max_posts_per_day`: Daily cap enforced by `scripts/publish_facebook_post.py`.
- `posting_times_ist`: Target posting slots in IST (configurable in ReelPulse Command Center).
- `auto_publish_stories`: Automatically cross-posts Feed photos to Facebook Page Stories via `/{PAGE_ID}/photo_stories`.
- `reel_duration_seconds`: Default `40` (allowed `30`–`50` seconds).
- All 20 visual template presets & region-to-template mappings are synced with ReelPulse Studio.
