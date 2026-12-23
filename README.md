# Muse YouTube Connector

A plug-and-play connector for managing **your own YouTube channels**
through the official YouTube Data API v3, YouTube Analytics API and
YouTube Reporting API — built for use with [Muse](https://muse.ai),
and usable as a standalone Python CLI.

**You only enter your own details.** Run the setup wizard, answer a few
questions about your channel, connect through Muse's secure page, and
the connector works. No code editing. Adding a second, third or tenth
channel is just running the wizard again.

It covers channel info/stats, uploads and scheduling, thumbnails,
comments, playlists, channel sections, branding watermark, channel
customization, analytics reports (views, watch time, retention,
traffic sources, revenue on Partner Program channels) and bulk
Reporting API CSV jobs — with every write **dry-run by default** so
nothing changes until you explicitly pass `--execute`.

## Quick Start

### 1. Download the repo

```bash
git clone https://github.com/amir-usman/muse-youtube-connector.git
cd muse-youtube-connector
```

Expected result: you have `bin/youtube.py`, `CONNECTOR.md`,
`connector.yaml` and this README. Python 3.9+ is the only requirement —
no packages to install.

### 2. Create your Google Cloud OAuth client

Follow the step-by-step guide: **[docs/GOOGLE-CLOUD-SETUP.md](docs/GOOGLE-CLOUD-SETUP.md)**.
In short: create a Google Cloud project with the Google account that
owns your channel, enable **YouTube Data API v3**, **YouTube Analytics
API** and **YouTube Reporting API**, configure the OAuth consent
screen with the five scopes listed there, and create a **Web
application** OAuth client with this exact redirect URI:

```text
https://agent.meta.ai/api/hatch/oauth/callback
```

Expected result: you have a Client ID and Client Secret. The secret is
shown only once — keep the page open until step 3 is done.

### 3. Connect through Muse's secure flow

Ask Muse to connect the YouTube connector (the registration details
are in [CONNECTOR.md](CONNECTOR.md)). Muse gives you a secure page;
paste the Client ID and Client Secret **only there** — never in chat,
never in a file, never in this repo. On Google's consent screen,
choose the exact channel / Brand Account you want this connection to
manage.

Expected result: Muse confirms the connection. One token manages
exactly one channel — that is a Google rule, and this connector is
built around it (see Multi-channel below).

> Standalone use (outside Muse): obtain an OAuth access token with
> the same five scopes yourself and set it in the environment:
> `export YOUTUBE_ACCESS_TOKEN=...` — the helper then talks to the API
> directly. Never commit the token.

### 4. Run the setup wizard

```bash
python3 bin/youtube.py setup
```

The wizard asks for your channel slug (a short id you will type, e.g.
`my-channel`), the exact channel title, optional channel ID and
handle, and your upload defaults (category, language, Made for Kids,
AI disclosure). It writes `channels.json` for you and refuses to
overwrite an existing channel without asking. It never asks for a
secret or token.

Prefer flags? The same thing non-interactively:

```bash
python3 bin/youtube.py setup --slug my-channel --title "My Channel" \
  --handle @mychannel --category 24 --language en --ai-disclosure
```

Expected result: `channels.json` exists with your channel slot, and
the wizard prints the exact verify commands for step 5. (No wizard?
Copy `channels.example.json` to `channels.json` and fill in the
placeholders instead.)

### 5. Verify it works

```bash
python3 bin/youtube.py doctor
python3 bin/youtube.py channel-info
```

Expected result: `doctor` reports your config is valid, a credential
is available, and the token matches your expected channel;
`channel-info` prints your channel title, handle and statistics. If
anything is off, `doctor` says what and what to do next in plain
words. (With several channels, add `--channel <slug>` before the
command.)

You are done. Try a harmless dry run:

```bash
python3 bin/youtube.py upload --file video.mp4 --title "My video"
# prints the planned upload, sends nothing. Add --execute to upload.
```

## Multi-channel

One connector, many channels. Each channel is a slot in
`channels.json` with its own OAuth credential, because a Google token
is bound to one channel/Brand Account. To add a channel:

1. `python3 bin/youtube.py setup` — answer for the new channel.
2. Connect it in Muse's secure flow reusing the **same** Google Cloud
   OAuth client, choosing the new channel in Google's picker.
3. `python3 bin/youtube.py --channel <slug> doctor` to verify.

Then use `--channel <slug>` before any command. There is no fixed cap
on channels.

## Safety design

- **Dry-run first.** Every write prints the planned request and does
  nothing. Add `--execute` only after reviewing the exact values.
- **Channel guard.** Before any executed write, the helper verifies
  the slot's token really belongs to the expected channel (by ID, or
  title until an ID is recorded) and refuses otherwise. A token bound
  to the wrong channel can never upload to it by accident.
- **Readback after writes.** The helper reads the result back and
  prints the verified fields.
- **Secrets never leak.** Tokens live in Muse's secure connection (or
  your environment standalone), are attached only on requests to the
  three Google API hosts, and are redacted from every output. The
  wizard writes no secrets; `channels.json` is git-ignored so your
  details are never committed by accident.
- **Input validation.** Slugs, channel/video/playlist/comment IDs,
  handles, dates and download hosts are validated before any request,
  so a crafted ID cannot alter a request path.
- **Hard stops.** HTTP 403 `quotaExceeded` and 429 are surfaced
  immediately, never retried around.

## What it can do

| Area | Commands |
|---|---|
| Setup | `setup`, `doctor`, `channels-list`, `channel-register` |
| Channel | `channel-info`, `channel-customize`, `watermark-set`, `channel-sections-list`, `channel-section-create` |
| Videos | `videos-list`, `video-stats`, `upload`, `video-delete`, `thumbnail-set` |
| Comments | `comments-list`, `comment-reply` |
| Playlists | `playlists-list`, `playlist-create`, `playlist-add` |
| Analytics | `analytics-channel`, `analytics-video` |
| Reporting | `reporting-types`, `reporting-jobs`, `reporting-job-create`, `reporting-reports`, `reporting-download` |

Run `python3 bin/youtube.py --help` for the full list and
`python3 bin/youtube.py <command> --help` for each command's options.

Scheduling: `--publish-at 2026-12-24T00:00:00Z` (RFC 3339 UTC) uploads
private and YouTube flips it public at that time. `--ai-disclosure`
sets the synthetic-media disclosure; `--made-for-kids` sets Made for
Kids. Both can be defaults per channel from the wizard.

## Quota

Per Google Cloud project, resetting midnight Pacific: **100
`videos.insert` calls/day** in their own bucket (1 unit each), 100
`search.list` calls/day, and **10,000 units/day** shared by all other
endpoints (list reads ~1 unit; thumbnail, playlist and comment writes
~50). Analytics and Reporting calls do not consume Data API quota. A
403 `quotaExceeded` means stop until the reset. More quota requires
Google's YouTube API Services Audit and Quota Extension Form — see
[docs/GOOGLE-CLOUD-SETUP.md](docs/GOOGLE-CLOUD-SETUP.md).

## Limits

- One consent = one channel. The API cannot list every Brand Account
  channel on an email; that list appears only in Google's consent
  picker (the consent link needs `prompt=consent select_account`, or
  Google silently picks the default channel).
- Profile photo, handle, featured sections and Studio upload defaults
  are not settable through the Data API; the helper applies its own
  upload defaults per channel instead.
- Custom thumbnails need a phone-verified channel. Revenue metrics
  need a YouTube Partner Program channel.
- This connector does not remove YouTube policy: AI disclosure, Made
  for Kids, reused-content and monetisation rules apply exactly as in
  Studio.

## License

MIT — see [LICENSE](LICENSE).
