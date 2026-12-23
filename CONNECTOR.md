# YouTube (own channels, multi-channel)

- `custom.youtube` connects Muse to the YouTube Data API v3, YouTube
  Analytics API and YouTube Reporting API for the user's own channels.
  It authenticates with registered `oauth2_code` credentials (the
  Google account that owns each channel) and calls only
  www.googleapis.com, youtubeanalytics.googleapis.com and
  youtubereporting.googleapis.com.
- The helper is `bin/youtube.py` in this connector folder. It reads
  channel info/stats, lists uploads, uploads/schedules videos, sets
  thumbnails, lists/replies to comments, manages playlists and channel
  sections, customizes channel branding, reads channel/video analytics
  (views, watch time, average view duration/percentage, subscribers,
  traffic sources; revenue only on Partner Program channels), and
  schedules/downloads bulk Reporting API CSV reports.

## Setup (plug-and-play)

1. The user creates their own Google Cloud OAuth client following
   `docs/GOOGLE-CLOUD-SETUP.md` (three APIs enabled, five scopes, Web
   application client, redirect URI
   `https://agent.meta.ai/api/hatch/oauth/callback`). Client ID/secret
   go only into Muse's secure page — never chat, files or this repo.
2. Register the connection (details below) and give the user the
   secure consent link. The authorization URL must include
   `prompt=consent select_account` and `access_type=offline`, or
   Google silently binds the token to the default channel and no
   picker appears.
3. Run the wizard: `python3 bin/youtube.py setup` — it asks for the
   channel slug/title/optional ID/handle and upload defaults, and
   writes `channels.json` beside this doc. No code editing, no
   secrets asked or stored.
4. Verify: `python3 bin/youtube.py doctor`, then a harmless proof read
   `python3 bin/youtube.py channel-info`. Report success only from
   that readback.

## Multi-channel slots

- One connector, one helper, one doc, one registry (`channels.json`).
  Each slot is its own OAuth credential because a Google token binds
  to one channel/Brand Account. Convention: first channel
  `custom.youtube`, further slugs `custom.youtube-<slug>`; the wizard
  records the credential name per slot. No cap on channel count.
- Usage: `youtube.py [--channel <slug>] <command> ...` — `--channel`
  goes before the command; omitted means the only configured channel.
- Add a channel: run `setup` again, register provider
  `youtube-<slug>` with the same scopes/hosts, consent reusing the
  same Google Cloud OAuth client and choosing that channel in the
  picker, then `doctor`. No folder, no helper edit.
- Quota is per Google Cloud project, shared by all slots on the same
  client (see Quota).
- `channels-list` prints every slot and live-verifies each token
  (`--no-verify` registry only; `--probe-managed` tests the
  partner-only routes). Google limit: `channels.list?mine=true`
  returns only the token's channel; there is no API route listing
  every Brand Account channel on an email (`managedByMe` and
  `contentOwners` are content-partner/CMS only). The list appears
  only in Google's consent picker. Studio Manager/Editor access is
  not visible to the API; the consenting account must own the channel.

## Connect

Registration details for the first channel (for slot `<slug>`, use
provider `youtube-<slug>`, everything else identical):

```json
{
  "provider": "youtube",
  "auth_scheme": "oauth2_code",
  "issuer_domain": "google.com",
  "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth",
  "token_url": "https://accounts.google.com/o/oauth2/token",
  "token_endpoint_auth_method": "client_secret_post",
  "scopes": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.force-ssl https://www.googleapis.com/auth/yt-analytics.readonly https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
  "api_hosts": ["www.googleapis.com", "youtubeanalytics.googleapis.com", "youtubereporting.googleapis.com"]
}
```

- Note: Google's current documented token endpoint is
  oauth2.googleapis.com, which the secure setup may reject because it
  spans domains (accounts.google.com vs googleapis.com); the legacy
  accounts.google.com/o/oauth2/token endpoint above is the registered
  one. If consent succeeds but the first call 401s, this endpoint is
  the first suspect; report it plainly rather than retrying.
- Redirect URI the user registers in the OAuth client:
  `https://agent.meta.ai/api/hatch/oauth/callback`
- Standalone (outside Muse): the helper also accepts a
  `YOUTUBE_ACCESS_TOKEN` environment variable with the same scopes.

## Scopes (why each)

- `youtube.upload`: upload videos. Nothing else.
- `youtube`: manage the own channel — playlists, thumbnails, video
  metadata/status edits.
- `youtube.force-ssl`: view/edit/delete comments and captions on own
  videos (comment replies need this).
- `yt-analytics.readonly`: read YouTube Analytics reports — views,
  watch time, average view duration/percentage, subscribers
  gained/lost, traffic sources.
- `yt-analytics-monetary.readonly`: revenue metrics
  (`estimatedRevenue`); data only for Partner Program channels.
- Reporting API uses the same two analytics scopes; there is no
  separate reporting scope.
- Not requested: `youtube.readonly` (covered by the above).

## Quota

- Default per project, resets midnight Pacific: 100 `videos.insert`
  calls/day (own bucket, 1 unit each), 100 `search.list` calls/day,
  10,000 units/day shared by all other endpoints (list reads ~1,
  thumbnail/comment/playlist writes ~50). Every request counts,
  including invalid ones.
- Analytics and Reporting calls do not consume Data API quota.
- A 403 `quotaExceeded` is a hard stop until the reset: report and
  wait, never retry around it. More quota needs Google's YouTube API
  Services Audit and Quota Extension Form.

## Commands

All writes dry-run by default; add `--execute` only after the user
approves the exact values. Every executed write first passes the
channel guard (token must match the slot's expected channel), then
reads back and prints verified fields. Report success only from
readback.

```text
python3 bin/youtube.py setup
python3 bin/youtube.py doctor [--offline]
python3 bin/youtube.py channels-list [--no-verify] [--probe-managed]
python3 bin/youtube.py channel-info
python3 bin/youtube.py channel-customize [--description "..."] [--keywords 'a "b c"'] [--country PK] [--default-language en] [--banner <2560x1440.png>] [--execute]
python3 bin/youtube.py videos-list [--limit 10]
python3 bin/youtube.py video-stats --video-id <id>
python3 bin/youtube.py upload --file <mp4> --title "..." [--description "..."] [--tags "a,b"] [--category <id>] [--privacy private|unlisted|public] [--publish-at 2026-12-24T00:00:00Z] [--made-for-kids] [--ai-disclosure] [--execute]
python3 bin/youtube.py thumbnail-set --video-id <id> --file <png> [--execute]
python3 bin/youtube.py comments-list --video-id <id> [--limit 20]
python3 bin/youtube.py comment-reply --parent-id <topCommentId> --text "..." [--execute]
python3 bin/youtube.py playlists-list
python3 bin/youtube.py playlist-create --title "..." [--description "..."] [--privacy public] [--execute]
python3 bin/youtube.py playlist-add --playlist-id <id> --video-id <id> [--execute]
python3 bin/youtube.py channel-sections-list
python3 bin/youtube.py channel-section-create --type singlePlaylist|recentUploads [--title "..."] [--playlist-id <id>] [--position 0] [--execute]
python3 bin/youtube.py watermark-set --file <150x150.png> [--position bottomRight] [--offset-ms 0] [--duration-ms 15000] [--execute]
python3 bin/youtube.py video-delete --video-id <id> [--execute]
python3 bin/youtube.py analytics-channel [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--dimensions day] [--monetary] [--dry-run]
python3 bin/youtube.py analytics-video --video-id <id> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--monetary] [--dry-run]
python3 bin/youtube.py reporting-types [--include-system-managed] [--dry-run]
python3 bin/youtube.py reporting-jobs [--include-system-managed] [--dry-run]
python3 bin/youtube.py reporting-job-create --report-type-id <id> [--name "..."] [--execute]
python3 bin/youtube.py reporting-reports --job-id <id> [--limit 10] [--dry-run]
python3 bin/youtube.py reporting-download --download-url <url> [--out <csv path>] [--dry-run]
```

- `channel-register --expected-title "..." [--expected-id <id>]`
  records/updates a slot's expected channel for the write guard
  (the wizard normally does this).
- Analytics (read-only): channel report = views,
  estimatedMinutesWatched, averageViewDuration, subscribers
  gained/lost, likes, comments, shares (default last 28 days ending
  2 days ago; data lags ~2 days). `--dimensions day` breaks it down
  per day. Video report adds averageViewPercentage plus traffic
  sources. `--monetary` adds estimatedRevenue (Partner Program only).
- Reporting (bulk CSV): create a job per report type; first report
  can take 24–48 hours, data lags 1–2 days, reports stay downloadable
  30–60 days. Download URLs must be on youtubereporting.googleapis.com.
- Scheduling: `--publish-at` (RFC 3339 UTC) forces privacy private
  until that moment; YouTube flips it public automatically.
- AI disclosure (`--ai-disclosure` → `containsSyntheticMedia`) and
  Made for Kids (`--made-for-kids` → `selfDeclaredMadeForKids`) can be
  per-channel defaults from the wizard; comments are disabled by
  YouTube on Made for Kids videos.
- Channel customization limits: profile photo, handle, featured
  sections and Studio upload defaults are not Data API settable;
  banner/description/keywords/country/language are. Custom thumbnails
  need a phone-verified channel.
- Categories: 22 People & Blogs, 24 Entertainment, 27 Education, 28
  Science & Technology (full list in the wizard).

## Credentials

- Registered connections hold the credentials. The helper imports
  `/opt/muse/skills/custom-connector-setup/bin/dynamic_credentials.py`
  inside Muse; the surrogate is swapped only on approved egress to
  the three registered hosts. Standalone, `YOUTUBE_ACCESS_TOKEN` is
  used instead.
- Never put a client secret, token or password in this doc, the
  helper, a command argument, `channels.json`, an environment file
  that gets committed, or a log. Never ask the user to paste one in
  chat; the secure page is the only place.
- Keep redirects disabled on authenticated requests.
- On 401: check the credential is connected for that slot; an External
  app in Testing mode issues refresh tokens that expire after 7 days
  (publish the app or use Personal mode — see
  `docs/GOOGLE-CLOUD-SETUP.md`). On 403 quota/scope: hard stop, report
  the exact error.

## Safety rules

- Upload only a video the user named, to the channel the slot expects.
  `doctor`/`channel-info` first in any session that will write; stop
  if the channel is not the one the user named.
- After a failed or timed-out upload, check `videos-list` before
  retrying; the first attempt may have completed.
- This connector does not remove YouTube policy: AI disclosure, Made
  for Kids, reused-content and monetisation rules apply exactly as in
  Studio. Never use it to evade labelling.

## Limits

- One consent = one channel; a channel under another Google account
  needs its own consent (and, in Personal mode, its own project).
- Analytics retention curve (audienceWatchRatio per elapsed
  percentage) is not implemented; averageViewDuration/Percentage and
  traffic sources are.
- Live streaming, community posts and captions upload are not
  implemented.
