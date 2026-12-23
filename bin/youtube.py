#!/usr/bin/env python3
"""Muse YouTube Connector helper: manage your own YouTube channels.

Plug-and-play: run `python3 bin/youtube.py setup` once per channel. The
wizard asks for your channel details and writes channels.json for you;
you never edit code and never paste a secret into a file. Run
`python3 bin/youtube.py doctor` any time to check the config, the
credential, and that the token really belongs to the expected channel.

Credential: a registered Muse connection (OAuth2 authorization code, the
Google account that owns the channel), one credential per channel slot.
The token never appears in files, args or logs; inside Muse the
dynamic_credentials surrogate is swapped only on approved egress to
www.googleapis.com, youtubeanalytics.googleapis.com and
youtubereporting.googleapis.com. Outside Muse, set YOUTUBE_ACCESS_TOKEN
in the environment instead (never commit it).

Writes are dry-run by default: they print the planned request (no token)
and do nothing. Pass --execute to perform the write; the helper first
verifies the slot token really is the expected channel, then reads the
result back and prints the verified fields.

Quota (default project, per Google Cloud project, resets midnight
Pacific): 100 videos.insert calls/day in their own bucket (1 unit
each), 100 search.list calls/day, and 10,000 units/day shared by all
other endpoints (list reads ~1, thumbnail/playlist/comment writes ~50).
A 403 quotaExceeded is a hard stop until the reset; never retry around
it. More quota needs Google's YouTube API Services Audit and Quota
Extension Form.

Reporting API (bulk CSV, host youtubereporting.googleapis.com) uses the
same yt-analytics.readonly / yt-analytics-monetary.readonly scopes;
there is no separate reporting scope. Jobs generate daily CSV reports;
the first report can take 24-48h after job creation, data lags 1-2
days. Analytics API is the daily-numbers route; Reporting is bulk.

Endpoints follow the YouTube Data API v3 reference:
  GET  /youtube/v3/channels?mine=true
  GET  /youtube/v3/playlistItems?playlistId=<uploads>
  GET  /youtube/v3/videos?id=...
  POST /upload/youtube/v3/videos?uploadType=resumable (then PUT bytes)
  POST /upload/youtube/v3/thumbnails/set?videoId=...
  GET  /youtube/v3/commentThreads?videoId=...
  POST /youtube/v3/comments (reply)
  GET  /youtube/v3/playlists?mine=true
  POST /youtube/v3/playlistItems
AI disclosure: status.containsSyntheticMedia. Made for Kids:
status.selfDeclaredMadeForKids. Scheduling: privacyStatus=private plus
status.publishAt (RFC 3339 UTC); YouTube flips it public at that time.
"""

import argparse
import csv
import datetime
import io
import json
import mimetypes
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
    from dynamic_credentials import (add_surrogate_to_request,
                                     read_json_response, read_response_body)
except ImportError:  # Running outside Muse: YOUTUBE_ACCESS_TOKEN is used.
    add_surrogate_to_request = None

    def read_response_body(response):
        return response.read()

    def read_json_response(response):
        return json.loads(response.read().decode("utf-8"))

# One connector, many channel slots. Each slot is its own OAuth
# credential because a Google token is bound to one channel/Brand
# Account; all slots live in one registry (channels.json beside
# CONNECTOR.md, i.e. the repo/connector root). Add a channel by running
# the setup wizard again -- no code change, no new folder:
#   python3 bin/youtube.py setup
#   python3 bin/youtube.py --channel <slug> channel-info
# The wizard records the credential name per slot (convention:
# custom.youtube for the first channel, custom.youtube-<slug> after).
# YOUTUBE_CHANNELS_FILE can point at another registry (used by tests).
REGISTRY_PATH = pathlib.Path(
    os.environ.get("YOUTUBE_CHANNELS_FILE")
    or pathlib.Path(__file__).resolve().parent.parent / "channels.json")


def load_channels():
    try:
        data = json.loads(REGISTRY_PATH.read_text())
        return data.get("channels", {})
    except Exception:
        return {}


def credential_for(slug):
    entry = load_channels().get(slug, {})
    if entry.get("credential"):
        return entry["credential"]
    return f"custom.youtube-{slug}"


CHANNEL = None  # resolved in main() from --channel or the registry
CREDENTIAL = None
HOST = "www.googleapis.com"
ANALYTICS_HOST = "youtubeanalytics.googleapis.com"
REPORTING_HOST = "youtubereporting.googleapis.com"
BASE = f"https://{HOST}/youtube/v3"
UPLOAD_BASE = f"https://{HOST}/upload/youtube/v3"
ANALYTICS_BASE = f"https://{ANALYTICS_HOST}/v2/reports"
REPORTING_BASE = f"https://{REPORTING_HOST}/v1"


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
COMMENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
CREDENTIAL_RE = re.compile(r"^custom\.[a-z0-9][a-z0-9.-]{0,63}$")
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")
RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
CATEGORIES = {"1": "Film & Animation", "2": "Autos & Vehicles",
              "10": "Music", "15": "Pets & Animals", "17": "Sports",
              "19": "Travel & Events", "20": "Gaming",
              "22": "People & Blogs", "23": "Comedy", "24": "Entertainment",
              "25": "News & Politics", "26": "Howto & Style",
              "27": "Education", "28": "Science & Technology",
              "29": "Nonprofits & Activism"}


def valid(value, pattern, label, hint):
    if not value or not pattern.match(value):
        raise SystemExit(f"invalid {label}: {value!r}. {hint}")
    return value


def valid_video_id(value):
    return valid(value, VIDEO_ID_RE, "video id",
                 "A video id is 11 characters, e.g. from watch?v=<id>.")


def valid_playlist_id(value):
    return valid(value, PLAYLIST_ID_RE, "playlist id",
                 "Copy it from playlists-list output or the list= URL part.")


SENSITIVE_KEY_PARTS = ("token", "secret", "password", "authorization")


def redact(obj):
    """Strip any credential values before printing."""
    if isinstance(obj, dict):
        return {k: ("<redacted>" if any(p in k.lower()
                                        for p in SENSITIVE_KEY_PARTS)
                    else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def authorize(req, credential=None):
    """Attach the credential without ever exposing it.

    Inside Muse the surrogate is swapped on approved egress to the
    three registered hosts only. Standalone, the access token comes
    from the YOUTUBE_ACCESS_TOKEN environment variable.
    """
    if add_surrogate_to_request is not None:
        add_surrogate_to_request(
            req, credential or CREDENTIAL,
            allowed_hosts=[HOST, ANALYTICS_HOST, REPORTING_HOST])
    elif os.environ.get("YOUTUBE_ACCESS_TOKEN"):
        req.add_header(
            "Authorization", f"Bearer {os.environ['YOUTUBE_ACCESS_TOKEN']}")
    else:
        raise SystemExit(
            "no credential available. Inside Muse, connect the channel "
            "through the secure connector flow first (see "
            "docs/GOOGLE-CLOUD-SETUP.md). Standalone, set "
            "YOUTUBE_ACCESS_TOKEN in the environment. Never put a token "
            "or client secret in a file or chat.")


def save_channels(channels):
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(
        json.dumps({"channels": channels}, indent=2) + "\n")


def _ask(prompt, default=None, pattern=None, hint="", required=True):
    while True:
        suffix = f" [{default}]" if default else ""
        value = input(f"{prompt}{suffix}: ").strip() or (default or "")
        if not value and not required:
            return ""
        if not value:
            print("  This one is required, please enter a value.")
            continue
        if pattern and not pattern.match(value):
            print(f"  Not valid. {hint}")
            continue
        return value


def _ask_yes_no(prompt, default=False):
    hint = "y/N" if not default else "Y/n"
    while True:
        value = input(f"{prompt} [{hint}]: ").strip().lower()
        if not value:
            return default
        if value in ("y", "yes"):
            return True
        if value in ("n", "no"):
            return False
        print("  Please answer y or n.")


def cmd_setup(args):
    """Interactive wizard: enter your details, get a working registry.

    Asks only for non-secret channel details. The OAuth client secret
    and tokens live in Muse's secure connector flow (or your
    environment standalone) -- the wizard never asks for them and
    never writes them anywhere.
    """
    channels = load_channels()
    flag_mode = any(getattr(args, f, None) is not None for f in
                    ("slug", "title", "channel_id", "handle", "credential",
                     "category", "language")) or args.made_for_kids \
        or args.ai_disclosure
    if flag_mode:
        if not args.slug or not args.title:
            raise SystemExit(
                "setup with flags needs at least --slug and --title. "
                "Or run plain `setup` for the interactive wizard.")
        slug = valid(args.slug, SLUG_RE, "channel slug",
                     "Lowercase letters, digits and hyphens, e.g. my-channel.")
        title = args.title.strip()
        if not title:
            raise SystemExit("invalid channel title: it must not be empty.")
        channel_id = (valid(args.channel_id, CHANNEL_ID_RE, "channel id",
                            "Channel ids look like UC followed by 22 "
                            "characters.") if args.channel_id else "")
        handle = (valid(args.handle, HANDLE_RE, "handle",
                        "Handles look like @yourhandle.")
                  if args.handle else "")
        credential = args.credential or (
            "custom.youtube" if not channels else f"custom.youtube-{slug}")
        valid(credential, CREDENTIAL_RE, "credential name",
              "Use custom.youtube or custom.youtube-<slug>.")
        category = str(args.category or "22")
        if category not in CATEGORIES:
            raise SystemExit(
                f"invalid category id: {category!r}. Known ids: "
                + ", ".join(f"{k}={v}" for k, v in CATEGORIES.items()))
        language = args.language or "en"
        valid(language, LANGUAGE_RE, "language", "Use a code like en or ur.")
        made_for_kids = bool(args.made_for_kids)
        ai_disclosure = bool(args.ai_disclosure)
        if slug in channels and not args.force:
            raise SystemExit(
                f"channel slot {slug!r} already exists in "
                f"{REGISTRY_PATH}. Re-run with --force to overwrite it, "
                "or pick another --slug.")
    else:
        print("Muse YouTube Connector setup")
        print("Answer a few questions about ONE channel. Run setup again "
              "later to add another channel. No secrets are asked for "
              "here; consent happens in Muse's secure page (see "
              "docs/GOOGLE-CLOUD-SETUP.md).\n")
        slug = _ask("Channel slug (short id you will type, e.g. "
                    "my-channel)", pattern=SLUG_RE,
                    hint="Lowercase letters, digits and hyphens only.")
        if slug in channels:
            print(f"\nSlot {slug!r} already exists:")
            print_json({slug: channels[slug]})
            if not _ask_yes_no("Overwrite this slot?", default=False):
                raise SystemExit("setup cancelled; nothing was changed.")
        title = _ask("Exact channel title as shown on YouTube")
        channel_id = _ask("Channel ID (starts with UC; Enter to skip)",
                          pattern=CHANNEL_ID_RE, required=False,
                          hint="Channel ids look like UC followed by 22 "
                               "characters.")
        handle = _ask("Channel handle, e.g. @yourhandle (Enter to skip)",
                      pattern=HANDLE_RE, required=False,
                      hint="Handles look like @yourhandle.")
        default_cred = ("custom.youtube" if not channels
                        else f"custom.youtube-{slug}")
        credential = _ask("Muse credential name for this channel",
                          default=default_cred, pattern=CREDENTIAL_RE,
                          hint="Use custom.youtube or custom.youtube-<slug>.")
        print("\nUpload defaults (used when an upload flag is omitted):")
        print("  Categories: " + ", ".join(
            f"{k}={v}" for k, v in CATEGORIES.items()))
        category = _ask("Default category id", default="22",
                        pattern=re.compile(
                            "^(" + "|".join(CATEGORIES) + ")$"),
                        hint="Pick an id from the list above.")
        language = _ask("Default language code", default="en",
                        pattern=LANGUAGE_RE, hint="Use a code like en or ur.")
        made_for_kids = _ask_yes_no(
            "Is this channel Made for Kids by default?", default=False)
        ai_disclosure = _ask_yes_no(
            "Disclose AI/synthetic media on uploads by default?",
            default=False)
    channels[slug] = {
        "credential": credential,
        "expected_title": title,
        "expected_id": channel_id,
        "expected_handle": handle,
        "verified": False,
        "upload_defaults": {
            "category_id": category,
            "category_name": CATEGORIES[category],
            "language": language,
            "ai_disclosure": ai_disclosure,
            "made_for_kids": made_for_kids,
        },
    }
    save_channels(channels)
    print(f"\nSaved slot {slug!r} to {REGISTRY_PATH}:")
    print_json({slug: channels[slug]})
    print("\nNext steps:")
    print("  1. Connect this channel in Muse's secure connector flow, "
          "choosing this exact channel/Brand Account at consent "
          "(docs/GOOGLE-CLOUD-SETUP.md). One token = one channel.")
    print(f"  2. Verify: python3 bin/youtube.py --channel {slug} doctor")
    print(f"  3. Proof read: python3 bin/youtube.py --channel {slug} "
          "channel-info")
    print("  Add another channel any time by running setup again.")


def _doctor_slot(slug, entry, offline):
    problems = []
    if not SLUG_RE.match(slug):
        problems.append(f"slug {slug!r} is invalid; rename it to lowercase "
                        "letters/digits/hyphens via setup.")
    if not entry.get("expected_title"):
        problems.append("expected_title is missing; re-run setup so the "
                        "write guard knows which channel to expect.")
    exp_id = entry.get("expected_id") or ""
    if exp_id and not CHANNEL_ID_RE.match(exp_id):
        problems.append(f"expected_id {exp_id!r} does not look like a "
                        "channel id (UC + 22 characters).")
    handle = entry.get("expected_handle") or ""
    if handle and not HANDLE_RE.match(handle):
        problems.append(f"expected_handle {handle!r} should look like "
                        "@yourhandle.")
    cred = entry.get("credential") or credential_for(slug)
    if not CREDENTIAL_RE.match(cred):
        problems.append(f"credential name {cred!r} should look like "
                        "custom.youtube or custom.youtube-<slug>.")
    defaults = entry.get("upload_defaults", {})
    if defaults.get("category_id") and \
            str(defaults["category_id"]) not in CATEGORIES:
        problems.append(f"upload_defaults.category_id "
                        f"{defaults['category_id']!r} is not a known "
                        "category id.")
    result = {"slot": slug, "credential": cred,
              "expected_title": entry.get("expected_title"),
              "config_problems": problems, "live": "skipped (offline)"}
    if offline:
        return result, not problems
    url = BASE + "/channels?" + urllib.parse.urlencode(
        {"part": "snippet,status", "mine": "true"})
    code, payload = request_json_soft("GET", url, credential=cred)
    items = payload.get("items", []) if isinstance(payload, dict) else []
    if code == 200 and items:
        got_id = items[0].get("id")
        got_title = items[0].get("snippet", {}).get("title")
        match = (got_id == exp_id) if exp_id else \
            (got_title == entry.get("expected_title"))
        result["live"] = {"connected_id": got_id,
                          "connected_title": got_title,
                          "matches_expected": bool(match)}
        if not match:
            result["next_step"] = (
                "The token belongs to a different channel than this "
                "slot expects. Reconnect this slot and choose the "
                "expected channel/Brand Account in Google's picker "
                "(the consent link needs prompt=consent select_account "
                "or Google silently picks the default channel). Writes "
                "stay refused until this matches.")
            return result, False
        return result, not problems
    error = payload.get("error") if isinstance(payload, dict) else payload
    result["live"] = {"http": code, "error": error}
    if code == 401:
        result["next_step"] = (
            "401: no valid credential reached YouTube. Connect/reconnect "
            "this slot in Muse's secure flow (Testing-mode refresh "
            "tokens expire after 7 days; see docs/GOOGLE-CLOUD-SETUP.md).")
    elif code == 403:
        result["next_step"] = (
            "403: quota or scope problem. Check the error above; "
            "quotaExceeded means stop until midnight Pacific, a scope "
            "error means reconnect with all five scopes.")
    else:
        result["next_step"] = (
            "Could not verify live. Check the credential is connected "
            "for this slot, then run doctor again.")
    return result, False


def cmd_doctor(args):
    """Check config, credential route, and (live) token-channel match."""
    print(f"Registry: {REGISTRY_PATH}")
    if not REGISTRY_PATH.exists():
        raise SystemExit(
            "doctor: no channels.json yet. Run "
            "`python3 bin/youtube.py setup` first -- it creates the "
            "file from your answers.")
    try:
        channels = json.loads(REGISTRY_PATH.read_text()).get("channels", {})
    except Exception as exc:
        raise SystemExit(
            f"doctor: channels.json is not valid JSON ({exc}). Fix it or "
            "re-run setup; setup will ask before overwriting a slot.")
    if not channels:
        raise SystemExit(
            "doctor: channels.json has no channels. Run "
            "`python3 bin/youtube.py setup` to add your first channel.")
    if add_surrogate_to_request is not None:
        print("Credential route: Muse secure connection (surrogate).")
    elif os.environ.get("YOUTUBE_ACCESS_TOKEN"):
        print("Credential route: YOUTUBE_ACCESS_TOKEN environment "
              "variable (value not shown).")
    else:
        print("Credential route: NONE. Inside Muse, connect through the "
              "secure connector flow; standalone, set "
              "YOUTUBE_ACCESS_TOKEN. Live checks will fail until then.")
    slugs = [CHANNEL] if CHANNEL else sorted(channels)
    ok = True
    for slug in slugs:
        if slug not in channels:
            print_json({"slot": slug, "error": "not in channels.json; "
                        "run setup to add it, or check --channel."})
            ok = False
            continue
        result, slot_ok = _doctor_slot(slug, channels[slug], args.offline)
        print_json(result)
        ok = ok and slot_ok
    print("doctor: OK" if ok else
          "doctor: problems found, see next_step above.")
    if not ok:
        raise SystemExit(1)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


OPENER = urllib.request.build_opener(NoRedirect())


def request_json(method, url, body=None, content_type="application/json",
                 extra_headers=None, timeout=120):
    req = urllib.request.Request(url, data=body, method=method)
    if body is not None:
        req.add_header("Content-Type", content_type)
    for name, value in (extra_headers or {}).items():
        req.add_header(name, value)
    authorize(req)
    try:
        with OPENER.open(req, timeout=timeout) as response:
            if response.status == 204:
                return response, {"status": 204, "note": "empty response, success"}
            # Resumable-upload initiation returns 200 with an empty body
            # and the session URI in the Location header.
            body = read_response_body(response)
            if not body.strip():
                return response, {"status": response.status,
                                  "note": "empty response, success"}
            return response, json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        # 403 (quota/scope) and 429 are hard stops: surface, never retry.
        raise SystemExit(f"YouTube API HTTP {exc.code} on {method} {url}: {detail}")


def request_json_soft(method, url, credential=None):
    """Like request_json but returns (status, payload) instead of exiting.
    Used by doctor/channels-list so one bad slot does not hide others."""
    req = urllib.request.Request(url, method=method)
    try:
        authorize(req, credential=credential)
        with OPENER.open(req, timeout=60) as response:
            return response.status, read_json_response(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        try:
            return exc.code, json.loads(detail)
        except Exception:
            return exc.code, {"error": detail}
    except Exception as exc:  # network/credential problem: report
        return None, {"error": f"{type(exc).__name__}: {exc}"}


def api_get(path, params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    _, result = request_json("GET", url)
    return result


def api_post(path, params, payload):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    _, result = request_json(
        "POST", url, body=json.dumps(payload).encode("utf-8"))
    return result


def api_put(path, params, payload):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    _, result = request_json(
        "PUT", url, body=json.dumps(payload).encode("utf-8"))
    return result


def print_json(obj):
    print(json.dumps(redact(obj), indent=2, ensure_ascii=False))


def verify_channel():
    """Refuse writes if the slot's token is not the expected channel."""
    items = channel_info().get("items", [])
    if not items:
        raise SystemExit(f"no channel returned for slot {CHANNEL}")
    got_id = items[0].get("id")
    got_title = items[0].get("snippet", {}).get("title")
    exp = load_channels().get(CHANNEL, {})
    if not exp.get("expected_id") and not exp.get("expected_title"):
        raise SystemExit(
            f"channel guard: slot {CHANNEL} is not registered with an "
            "expected channel; run channel-register first, write refused")
    if exp.get("expected_id") and got_id != exp["expected_id"]:
        raise SystemExit(
            f"channel guard: slot {CHANNEL} expected {exp['expected_title']} "
            f"({exp['expected_id']}) but token is {got_title} ({got_id}); "
            "write refused")
    if not exp.get("expected_id") and got_title != exp.get("expected_title"):
        raise SystemExit(
            f"channel guard: slot {CHANNEL} expected title "
            f"{exp['expected_title']!r} but token is {got_title!r} "
            f"({got_id}); write refused")
    return got_id, got_title


def dry_run(plan):
    print("DRY RUN, nothing sent. Re-run with --execute to perform:")
    print_json(plan)


def channel_info():
    return api_get("/channels", {
        "part": "snippet,statistics,contentDetails,status",
        "mine": "true",
    })


def cmd_channel_info(_args):
    result = channel_info()
    items = result.get("items", [])
    if not items:
        raise SystemExit("no channel returned for this Google account")
    print_json([{
        "id": c.get("id"),
        "title": c.get("snippet", {}).get("title"),
        "customUrl": c.get("snippet", {}).get("customUrl"),
        "statistics": c.get("statistics"),
        "uploadsPlaylist": c.get("contentDetails", {})
                              .get("relatedPlaylists", {}).get("uploads"),
        "madeForKids": c.get("status", {}).get("madeForKids"),
    } for c in items])


def channel_full():
    return api_get("/channels", {
        "part": "snippet,brandingSettings,statistics,status",
        "mine": "true",
    })


def cmd_channel_customize(args):
    """Channel description/keywords/country/language + banner.

    API limits: the profile photo cannot be set through the Data API
    (it is the Google/Brand Account photo); the banner uploads via
    channelBanners.insert and lands in
    brandingSettings.image.bannerExternalUrl. Handle, featured
    sections and Studio upload defaults are also not API-settable;
    this helper applies its own upload defaults on every upload
    (--category/--ai-disclosure or channels.json upload_defaults).
    """
    if args.banner and not os.path.isfile(args.banner):
        raise SystemExit(f"file not found: {args.banner}")
    items = channel_full().get("items", [])
    if not items:
        raise SystemExit("no channel returned for this slot")
    cur = items[0]
    snippet = dict(cur.get("snippet", {}))
    branding = json.loads(json.dumps(cur.get("brandingSettings", {})))
    channel_branding = branding.setdefault("channel", {})
    if args.description is not None:
        snippet["description"] = args.description
        channel_branding["description"] = args.description
    if args.keywords:
        channel_branding["keywords"] = args.keywords
    if args.country:
        snippet["country"] = args.country
        channel_branding["country"] = args.country
    if args.default_language:
        snippet["defaultLanguage"] = args.default_language
        channel_branding["defaultLanguage"] = args.default_language
    # Drop read-only snippet fields or the update is rejected.
    for field in ("customUrl", "publishedAt", "thumbnails", "localized"):
        snippet.pop(field, None)
    payload = {"id": cur["id"], "snippet": snippet,
               "brandingSettings": branding}
    plan = {
        "method": "PUT",
        "url": f"{BASE}/channels?part=snippet,brandingSettings",
        "channel_slot": CHANNEL,
        "channel_id": cur["id"],
        "current": {
            "title": cur.get("snippet", {}).get("title"),
            "customUrl": cur.get("snippet", {}).get("customUrl"),
            "description": cur.get("snippet", {}).get("description"),
            "country": cur.get("snippet", {}).get("country"),
            "defaultLanguage": cur.get("snippet", {}).get("defaultLanguage"),
            "keywords": cur.get("brandingSettings", {}).get("channel", {})
                           .get("keywords"),
            "bannerExternalUrl": cur.get("brandingSettings", {})
                                     .get("image", {})
                                     .get("bannerExternalUrl"),
        },
        "payload": payload,
        "banner_upload": ({"method": "POST",
                           "url": f"{UPLOAD_BASE}/channelBanners/insert",
                           "file": args.banner,
                           "size_bytes": os.path.getsize(args.banner)}
                          if args.banner else None),
        "quota_units_approx": 50,
        "note": "profile photo/handle/featured sections/Studio "
                "upload defaults are not settable via the API",
    }
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    if args.banner:
        mime = mimetypes.guess_type(args.banner)[0] or "image/png"
        with open(args.banner, "rb") as fh:
            data = fh.read()
        _, banner_result = request_json(
            "POST", f"{UPLOAD_BASE}/channelBanners/insert",
            body=data, content_type=mime)
        banner_url = banner_result.get("url")
        if not banner_url:
            raise SystemExit(f"banner insert returned no url: {banner_result}")
        branding.setdefault("image", {})["bannerExternalUrl"] = banner_url
        print_json({"banner_insert": banner_result})
    # brandingSettings cannot be combined with other parts (400
    # invalidPart): it goes in its own PUT.
    branding_result = api_put(
        "/channels", {"part": "brandingSettings"},
        {"id": cur["id"], "brandingSettings": branding})
    # The snippet part is not writable via channels.update (400
    # ERROR_PART_UNEXPECTED); description/country/language are set
    # through brandingSettings.channel instead.
    print_json({"write_result": {"brandingSettings": branding_result}})
    print("Readback:")
    rb = channel_full().get("items", [{}])[0]
    print_json({
        "id": rb.get("id"),
        "title": rb.get("snippet", {}).get("title"),
        "customUrl": rb.get("snippet", {}).get("customUrl"),
        "description": rb.get("snippet", {}).get("description"),
        "country": rb.get("snippet", {}).get("country"),
        "defaultLanguage": rb.get("snippet", {}).get("defaultLanguage"),
        "keywords": rb.get("brandingSettings", {}).get("channel", {})
                      .get("keywords"),
        "bannerExternalUrl": rb.get("brandingSettings", {}).get("image", {})
                                .get("bannerExternalUrl"),
        "thumbnails": rb.get("snippet", {}).get("thumbnails"),
    })


def cmd_videos_list(args):
    playlist = valid_playlist_id(args.playlist_id) if args.playlist_id else None
    if not playlist:
        items = channel_info().get("items", [])
        if not items:
            raise SystemExit("no channel returned for this Google account")
        playlist = (items[0].get("contentDetails", {})
                    .get("relatedPlaylists", {}).get("uploads"))
    result = api_get("/playlistItems", {
        "part": "snippet,contentDetails",
        "playlistId": playlist,
        "maxResults": args.limit,
    })
    print_json([{
        "videoId": i.get("contentDetails", {}).get("videoId"),
        "title": i.get("snippet", {}).get("title"),
        "publishedAt": i.get("snippet", {}).get("publishedAt"),
    } for i in result.get("items", [])])


def video_readback(video_id):
    result = api_get("/videos", {
        "part": "snippet,status,statistics",
        "id": video_id,
    })
    items = result.get("items", [])
    return items[0] if items else {"error": "video not found in readback"}


def cmd_video_stats(args):
    print_json(video_readback(valid_video_id(args.video_id)))


def cmd_upload(args):
    if not os.path.isfile(args.file):
        raise SystemExit(f"file not found: {args.file}")
    defaults = load_channels().get(CHANNEL, {}).get("upload_defaults", {})
    status = {
        "privacyStatus": "private" if args.publish_at else args.privacy,
        "selfDeclaredMadeForKids": bool(
            args.made_for_kids or defaults.get("made_for_kids")),
        "containsSyntheticMedia": bool(
            args.ai_disclosure or defaults.get("ai_disclosure")),
    }
    if args.publish_at:
        valid(args.publish_at, RFC3339_RE, "publish-at",
              "Use RFC 3339 UTC, e.g. 2026-12-23T00:00:00Z.")
        status["publishAt"] = args.publish_at
    metadata = {
        "snippet": {
            "title": args.title,
            "description": args.description or "",
            "tags": [t.strip() for t in (args.tags or "").split(",") if t.strip()],
            "categoryId": str(args.category or defaults
                              .get("category_id") or "22"),
            "defaultLanguage": defaults.get("language") or "en",
            "defaultAudioLanguage": defaults.get("language") or "en",
        },
        "status": status,
    }
    plan = {
        "method": "POST resumable",
        "url": f"{UPLOAD_BASE}/videos?uploadType=resumable&part=snippet,status",
        "file": args.file,
        "size_bytes": os.path.getsize(args.file),
        "metadata": metadata,
        "quota": "1 unit in the dedicated Video Uploads bucket "
                 "(100 uploads/day default)",
    }
    plan["channel_slot"] = CHANNEL
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    mime = mimetypes.guess_type(args.file)[0] or "video/mp4"
    response, _ = request_json(
        "POST",
        f"{UPLOAD_BASE}/videos?uploadType=resumable&part=snippet,status",
        body=json.dumps(metadata).encode("utf-8"),
        extra_headers={
            "X-Upload-Content-Type": mime,
            "X-Upload-Content-Length": str(os.path.getsize(args.file)),
        },
    )
    session_uri = response.headers.get("Location")
    if not session_uri:
        raise SystemExit("resumable upload returned no session URI")
    session_host = urllib.parse.urlparse(session_uri).hostname or ""
    if not session_host.endswith(".googleapis.com"):
        raise SystemExit(
            f"refusing upload session URI on unexpected host "
            f"{session_host!r}")
    with open(args.file, "rb") as fh:
        data = fh.read()
    _, result = request_json(
        "PUT", session_uri, body=data, content_type=mime, timeout=1800)
    print_json({"write_result": result})
    video_id = result.get("id")
    if video_id:
        print("Readback:")
        print_json(video_readback(video_id))
        print(f"URL: https://www.youtube.com/watch?v={video_id}")


def cmd_video_delete(args):
    valid_video_id(args.video_id)
    # Replace a wrong upload. Dry-run default; readback must show it
    # gone after --execute.
    plan = {"method": "DELETE", "url": f"{BASE}/videos?id={args.video_id}",
            "channel_slot": CHANNEL}
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    _, result = request_json("DELETE", f"{BASE}/videos?id={args.video_id}")
    print_json({"write_result": result})
    print("Readback:")
    print_json(video_readback(args.video_id))


def cmd_thumbnail_set(args):
    valid_video_id(args.video_id)
    if not os.path.isfile(args.file):
        raise SystemExit(f"file not found: {args.file}")
    plan = {
        "method": "POST",
        "url": f"{UPLOAD_BASE}/thumbnails/set?videoId={args.video_id}",
        "file": args.file,
        "quota_units_approx": 50,
        "note": "channel must be phone-verified for custom thumbnails",
    }
    plan["channel_slot"] = CHANNEL
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    mime = mimetypes.guess_type(args.file)[0] or "image/png"
    with open(args.file, "rb") as fh:
        data = fh.read()
    _, result = request_json(
        "POST", f"{UPLOAD_BASE}/thumbnails/set?videoId={args.video_id}",
        body=data, content_type=mime)
    print_json({"write_result": result})
    print("Readback:")
    print_json(video_readback(args.video_id).get("snippet", {})
               .get("thumbnails"))


def cmd_comments_list(args):
    valid_video_id(args.video_id)
    result = api_get("/commentThreads", {
        "part": "snippet",
        "videoId": args.video_id,
        "maxResults": args.limit,
        "order": "time",
    })
    print_json([{
        "threadId": i.get("id"),
        "topCommentId": i.get("snippet", {}).get("topLevelComment", {})
                         .get("id"),
        "author": i.get("snippet", {}).get("topLevelComment", {})
                   .get("snippet", {}).get("authorDisplayName"),
        "text": i.get("snippet", {}).get("topLevelComment", {})
                 .get("snippet", {}).get("textDisplay"),
        "likeCount": i.get("snippet", {}).get("topLevelComment", {})
                      .get("snippet", {}).get("likeCount"),
        "replyCount": i.get("snippet", {}).get("totalReplyCount"),
    } for i in result.get("items", [])])


def cmd_comment_reply(args):
    valid(args.parent_id, COMMENT_ID_RE, "comment id",
          "Copy topCommentId from comments-list output.")
    payload = {"snippet": {"parentId": args.parent_id,
                           "textOriginal": args.text}}
    plan = {"method": "POST", "url": f"{BASE}/comments?part=snippet",
            "payload": payload, "quota_units_approx": 50}
    plan["channel_slot"] = CHANNEL
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    print_json({"write_result": api_post("/comments",
                                         {"part": "snippet"}, payload)})


def cmd_playlists_list(_args):
    result = api_get("/playlists", {"part": "snippet,contentDetails",
                                    "mine": "true", "maxResults": 50})
    print_json([{
        "id": i.get("id"),
        "title": i.get("snippet", {}).get("title"),
        "itemCount": i.get("contentDetails", {}).get("itemCount"),
    } for i in result.get("items", [])])


def cmd_playlist_add(args):
    valid_playlist_id(args.playlist_id)
    valid_video_id(args.video_id)
    payload = {"snippet": {
        "playlistId": args.playlist_id,
        "resourceId": {"kind": "youtube#video", "videoId": args.video_id},
    }}
    plan = {"method": "POST",
            "url": f"{BASE}/playlistItems?part=snippet",
            "payload": payload, "quota_units_approx": 50}
    plan["channel_slot"] = CHANNEL
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    print_json({"write_result": api_post("/playlistItems",
                                         {"part": "snippet"}, payload)})


def cmd_playlist_create(args):
    payload = {"snippet": {"title": args.title,
                           "description": args.description or "",
                           "defaultLanguage": args.language or "en"},
               "status": {"privacyStatus": args.privacy}}
    plan = {"method": "POST", "url": f"{BASE}/playlists?part=snippet,status",
            "channel_slot": CHANNEL, "payload": payload,
            "quota_units_approx": 50}
    if not args.execute:
        dry_run(plan); return
    verify_channel()
    result = api_post("/playlists", {"part": "snippet,status"}, payload)
    print_json({"write_result": result})
    print("Readback (playlists-list):")
    cmd_playlists_list(argparse.Namespace())


def cmd_channel_sections_list(_args):
    result = api_get("/channelSections", {
        "part": "snippet,contentDetails", "mine": "true"})
    print_json([{
        "id": i.get("id"),
        "type": i.get("snippet", {}).get("type"),
        "title": i.get("snippet", {}).get("title"),
        "position": i.get("snippet", {}).get("position"),
        "playlists": i.get("contentDetails", {}).get("playlists"),
    } for i in result.get("items", [])])


def cmd_channel_section_create(args):
    snippet = {"type": args.type, "position": args.position}
    if args.title:
        snippet["title"] = args.title
    payload = {"snippet": snippet}
    if args.playlist_id:
        payload["contentDetails"] = {
            "playlists": [valid_playlist_id(args.playlist_id)]}
    plan = {"method": "POST",
            "url": f"{BASE}/channelSections?part=snippet,contentDetails",
            "channel_slot": CHANNEL, "payload": payload,
            "quota_units_approx": 50,
            "note": "singlePlaylist section needs a playlist; "
                    "recentUploads needs uploads"}
    if not args.execute:
        dry_run(plan); return
    verify_channel()
    result = api_post("/channelSections",
                      {"part": "snippet,contentDetails"}, payload)
    print_json({"write_result": result})
    print("Readback (channel-sections-list):")
    cmd_channel_sections_list(argparse.Namespace())


def cmd_watermark_set(args):
    if not os.path.isfile(args.file):
        raise SystemExit(f"file not found: {args.file}")
    # watermarks.set: POST /upload/youtube/v3/watermarks/set?channelId=
    # multipart/related: JSON timing part + PNG image part.
    items = channel_info().get("items", [])
    if not items:
        raise SystemExit("no channel returned for this slot")
    channel_id = items[0]["id"]
    timing = {"type": "offsetFromStart", "offsetMs": args.offset_ms,
              "durationMs": args.duration_ms}
    plan = {"method": "POST multipart/related",
            "url": f"{UPLOAD_BASE}/watermarks/set?channelId={channel_id}",
            "channel_slot": CHANNEL, "file": args.file,
            "size_bytes": os.path.getsize(args.file),
            "timing": timing, "position": args.position,
            "quota_units_approx": 50}
    if not args.execute:
        dry_run(plan); return
    verify_channel()
    with open(args.file, "rb") as fh:
        img = fh.read()
    boundary = "youtube-watermark-boundary"
    meta = json.dumps({"timing": timing,
                       "position": {"type": "corner",
                                    "cornerPosition": args.position}}).encode()
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
            + meta
            + f"\r\n--{boundary}\r\nContent-Type: image/png\r\n\r\n".encode()
            + img
            + f"\r\n--{boundary}--\r\n".encode())
    _, result = request_json(
        "POST", f"{UPLOAD_BASE}/watermarks/set?channelId={channel_id}",
        body=body,
        content_type=f"multipart/related; boundary={boundary}")
    print_json({"write_result": result})
    print("Readback: watermarks.set returns empty/204 on success; "
          "no GET endpoint exists to verify the image.")



def analytics_query(params, dry_run_flag=False):
    """YouTube Analytics API v2 reports query (read-only).

    Needs yt-analytics.readonly scope (monetary metrics also need
    yt-analytics-monetary.readonly and a YPP channel). Analytics data
    lags ~2 days; very recent dates return partial/no rows.
    """
    params = {"ids": "channel==MINE", **params}
    url = ANALYTICS_BASE + "?" + urllib.parse.urlencode(params)
    if dry_run_flag:
        dry_run({"method": "GET", "url": url,
                 "note": "read-only analytics, no quota units from "
                         "Data API pool"})
        return None
    _, result = request_json("GET", url)
    return result


def date_range(args):
    end = args.end or (datetime.date.today()
                       - datetime.timedelta(days=2)).isoformat()
    start = args.start or (datetime.date.fromisoformat(end)
                           - datetime.timedelta(days=27)).isoformat()
    return start, end


def cmd_analytics_channel(args):
    start, end = date_range(args)
    metrics = ("views,estimatedMinutesWatched,averageViewDuration,"
               "subscribersGained,subscribersLost,likes,comments,shares")
    if args.monetary:
        metrics += ",estimatedRevenue"
    params = {"startDate": start, "endDate": end, "metrics": metrics}
    if args.dimensions:
        params["dimensions"] = args.dimensions
        params["sort"] = args.dimensions
    result = analytics_query(params, args.dry_run)
    if result is not None:
        print_json({"startDate": start, "endDate": end, "report": result})


def cmd_analytics_video(args):
    valid_video_id(args.video_id)
    start, end = date_range(args)
    base = {"startDate": start, "endDate": end,
            "filters": f"video=={args.video_id}"}
    metrics = ("views,estimatedMinutesWatched,averageViewDuration,"
               "averageViewPercentage,likes,comments,shares,"
               "subscribersGained")
    if args.monetary:
        metrics += ",estimatedRevenue"
    result = analytics_query({**base, "metrics": metrics}, args.dry_run)
    if result is None:
        analytics_query({**base,
                         "metrics": "views,estimatedMinutesWatched",
                         "dimensions": "insightTrafficSourceType",
                         "sort": "-views"}, dry_run_flag=True)
        return
    traffic = analytics_query({**base,
                               "metrics": "views,estimatedMinutesWatched",
                               "dimensions": "insightTrafficSourceType",
                               "sort": "-views"})
    print_json({"videoId": args.video_id, "startDate": start,
                "endDate": end, "report": result,
                "trafficSources": traffic})


def reporting_get(path, params=None):
    url = REPORTING_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    _, result = request_json("GET", url)
    return result


def cmd_reporting_types(args):
    params = {}
    if args.include_system_managed:
        params["includeSystemManaged"] = "true"
    if args.dry_run:
        dry_run({"method": "GET",
                 "url": REPORTING_BASE + "/reportTypes",
                 "params": params,
                 "note": "channel report types available to schedule"})
        return
    result = reporting_get("/reportTypes", params)
    print_json([{
        "id": t.get("id"), "name": t.get("name"),
        "systemManaged": t.get("systemManaged"),
        "deprecateTime": t.get("deprecateTime"),
    } for t in result.get("reportTypes", [])])


def cmd_reporting_jobs(args):
    params = {"includeSystemManaged":
              "true" if args.include_system_managed else "false"}
    if args.dry_run:
        dry_run({"method": "GET", "url": REPORTING_BASE + "/jobs",
                 "params": params})
        return
    result = reporting_get("/jobs", params)
    print_json([{
        "id": j.get("id"), "reportTypeId": j.get("reportTypeId"),
        "name": j.get("name"), "createTime": j.get("createTime"),
        "expireTime": j.get("expireTime"),
        "systemManaged": j.get("systemManaged"),
    } for j in result.get("jobs", [])])


def cmd_reporting_job_create(args):
    payload = {"reportTypeId": args.report_type_id,
               "name": args.name or args.report_type_id}
    plan = {"method": "POST", "url": REPORTING_BASE + "/jobs",
            "payload": payload,
            "note": "daily bulk CSV job; first report can take "
                    "24-48h, data lags 1-2 days"}
    plan["channel_slot"] = CHANNEL
    if not args.execute:
        dry_run(plan)
        return
    verify_channel()
    _, result = request_json("POST", REPORTING_BASE + "/jobs",
                             body=json.dumps(payload).encode("utf-8"))
    print_json({"write_result": result})
    print("Readback (jobs list):")
    cmd_reporting_jobs(argparse.Namespace(
        include_system_managed=False, dry_run=False))


def cmd_reporting_reports(args):
    valid(args.job_id, COMMENT_ID_RE, "reporting job id",
          "Copy it from reporting-jobs output.")
    params = {"pageSize": args.limit}
    if args.dry_run:
        dry_run({"method": "GET",
                 "url": f"{REPORTING_BASE}/jobs/{args.job_id}/reports",
                 "params": params})
        return
    result = reporting_get(f"/jobs/{args.job_id}/reports", params)
    print_json([{
        "id": r.get("id"), "jobId": r.get("jobId"),
        "startTime": r.get("startTime"), "endTime": r.get("endTime"),
        "createTime": r.get("createTime"),
        "downloadUrl": r.get("downloadUrl"),
    } for r in result.get("reports", [])])


def cmd_reporting_download(args):
    if args.dry_run:
        dry_run({"method": "GET", "url": args.download_url,
                 "note": "authorized CSV download; summary only, "
                         "use --out to save the CSV"})
        return
    parsed = urllib.parse.urlparse(args.download_url)
    host = parsed.hostname
    if parsed.scheme != "https" or host != REPORTING_HOST:
        raise SystemExit(
            f"downloadUrl host {host} is not {REPORTING_HOST}; "
            "refusing (credential egress is host-registered)")
    req = urllib.request.Request(args.download_url, method="GET")
    authorize(req)
    try:
        with OPENER.open(req, timeout=300) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        raise SystemExit(
            f"YouTube Reporting download HTTP {exc.code}: {detail}")
    if args.out:
        with open(args.out, "wb") as fh:
            fh.write(raw)
    text = raw.decode("utf-8", "replace")
    rows = list(csv.reader(io.StringIO(text)))
    print_json({
        "bytes": len(raw),
        "savedTo": args.out,
        "header": rows[0] if rows else [],
        "dataRows": max(len(rows) - 1, 0),
        "firstRows": rows[1:4],
    })


def cmd_channels_list(args):
    """Registry slots + live verification of each slot token.

    Google limit: one OAuth token binds to one channel/Brand Account.
    channels.list?mine=true returns only that token's channel; there
    is no API route listing every Brand Account channel on an email
    (managedByMe/contentOwners are YouTube content-partner/CMS only,
    which --probe-managed demonstrates). The full channel list appears
    only in Google's consent picker, and only when the authorization
    URL carries prompt=consent select_account; without it Google
    silently chooses the default/personal channel.
    """
    channels = load_channels()
    out = {"slots": {}, "google_limit": (
        "One token = one channel. The API cannot list every Brand "
        "Account channel on an email; the list appears only in "
        "Google's consent picker (prompt=consent select_account).")}
    for slug, entry in channels.items():
        cred = entry.get("credential") or credential_for(slug)
        slot = {
            "credential": cred,
            "expected_title": entry.get("expected_title"),
            "expected_id": entry.get("expected_id"),
            "expected_handle": entry.get("expected_handle"),
            "registry_verified": entry.get("verified"),
            "connected": None,
            "verified": False,
            "status": "not checked" if args.no_verify else "checking",
        }
        if not args.no_verify:
            url = BASE + "/channels?" + urllib.parse.urlencode({
                "part": "snippet,statistics,status", "mine": "true"})
            code, result = request_json_soft("GET", url, credential=cred)
            items = result.get("items", []) if isinstance(result, dict) else []
            if code == 200 and items:
                c = items[0]
                slot["connected"] = {
                    "id": c.get("id"),
                    "title": c.get("snippet", {}).get("title"),
                    "customUrl": c.get("snippet", {}).get("customUrl"),
                }
                exp_id, exp_title = entry.get("expected_id"), entry.get("expected_title")
                slot["verified"] = bool(
                    (exp_id and c.get("id") == exp_id) or
                    (not exp_id and exp_title and
                     c.get("snippet", {}).get("title") == exp_title))
                slot["status"] = ("verified" if slot["verified"] else
                                  "token is bound to a different channel")
            else:
                slot["status"] = f"could not verify (HTTP {code})"
                slot["error"] = result.get("error") if isinstance(result, dict) else result
        out["slots"][slug] = slot
    if args.probe_managed:
        cred = credential_for(CHANNEL or next(iter(channels), ""))
        probes = {}
        for name, url in [
            ("channels_managedByMe", BASE + "/channels?" + urllib.parse.urlencode(
                {"part": "snippet", "managedByMe": "true"})),
            ("contentOwners_list", BASE + "/contentOwners?" + urllib.parse.urlencode(
                {"fetchMine": "true"})),
        ]:
            code, result = request_json_soft("GET", url, credential=cred)
            probes[name] = {"http": code, "result": result}
        out["managed_probe"] = probes
        out["managed_probe_note"] = (
            "managedByMe/contentOwners are for YouTube content "
            "partners (CMS) only; on a normal channel-owner token "
            "they do not list the email's channels.")
    print_json(out)


def cmd_channel_register(args):
    valid(CHANNEL, SLUG_RE, "channel slug",
          "Lowercase letters, digits and hyphens, e.g. my-channel.")
    if args.expected_id:
        valid(args.expected_id, CHANNEL_ID_RE, "channel id",
              "Channel ids look like UC followed by 22 characters.")
    if getattr(args, "expected_handle", None):
        valid(args.expected_handle, HANDLE_RE, "handle",
              "Handles look like @yourhandle.")
    channels = load_channels()
    data = {"channels": channels}
    entry = data["channels"].get(CHANNEL, {})
    entry["credential"] = credential_for(CHANNEL)
    if args.expected_title:
        entry["expected_title"] = args.expected_title
    if args.expected_id:
        entry["expected_id"] = args.expected_id
    if getattr(args, "expected_handle", None):
        entry["expected_handle"] = args.expected_handle
    if getattr(args, "verified", None) is not None:
        entry["verified"] = args.verified == "true"
    if getattr(args, "note", None):
        entry["note"] = args.note
    data["channels"][CHANNEL] = entry
    save_channels(data["channels"])
    print_json({CHANNEL: entry})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", default=None,
                        help="channel slot slug from channels.json; "
                             "omitted = the only configured channel. "
                             "Usage: youtube.py --channel my-channel "
                             "channel-info")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup",
                       help="interactive wizard: enter your channel "
                            "details, channels.json is written for you "
                            "(run again to add another channel)")
    p.add_argument("--slug", help="non-interactive: channel slot slug")
    p.add_argument("--title", help="non-interactive: exact channel title")
    p.add_argument("--channel-id", help="optional UC... channel id")
    p.add_argument("--handle", help="optional @handle")
    p.add_argument("--credential",
                   help="Muse credential name (default custom.youtube "
                        "for the first channel, custom.youtube-<slug> "
                        "after)")
    p.add_argument("--category", help="default category id, e.g. 24")
    p.add_argument("--language", help="default language code, e.g. en")
    p.add_argument("--made-for-kids", action="store_true",
                   help="default uploads to Made for Kids")
    p.add_argument("--ai-disclosure", action="store_true",
                   help="default uploads to AI/synthetic disclosure on")
    p.add_argument("--force", action="store_true",
                   help="overwrite an existing slot without asking")
    p = sub.add_parser("doctor",
                       help="check config, credential route, and that "
                            "the token matches the expected channel")
    p.add_argument("--offline", action="store_true",
                   help="config checks only, no API call")
    p = sub.add_parser("channels-list",
                       help="registry slots + live verify of each slot "
                            "token; the API cannot list an email's "
                            "channels")
    p.add_argument("--no-verify", action="store_true",
                   help="registry only, no API call")
    p.add_argument("--probe-managed", action="store_true",
                   help="test the partner-only managedByMe/contentOwners "
                        "routes")
    p = sub.add_parser("channel-register",
                       help="register/rename a channel slot locally "
                            "(expected title/id for the write guard)")
    p.add_argument("--expected-title")
    p.add_argument("--expected-id")
    p.add_argument("--expected-handle")
    p.add_argument("--verified", choices=["true", "false"])
    p.add_argument("--note")
    sub.add_parser("channel-info",
                   help="own channel info/stats (harmless proof read)")

    p = sub.add_parser("channel-customize",
                       help="description/keywords/country/language/banner "
                            "(dry-run default; profile photo is not "
                            "API-settable)")
    p.add_argument("--description")
    p.add_argument("--keywords",
                   help="space-separated, multi-word phrases in quotes")
    p.add_argument("--country", help="ISO code, e.g. PK")
    p.add_argument("--default-language", help="e.g. en")
    p.add_argument("--banner", help="2560x1440 image, safe area center")
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("videos-list", help="latest uploads on own channel")
    p.add_argument("--playlist-id", help="default: own uploads playlist")
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("video-stats", help="one video snippet/status/stats")
    p.add_argument("--video-id", required=True)

    p = sub.add_parser("upload",
                       help="upload/schedule a video (dry-run default)")
    p.add_argument("--file", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--tags", default="", help="comma-separated")
    p.add_argument("--category", default=None,
                   help="categoryId; default: the slot's "
                        "upload_defaults in channels.json, else "
                        "22=People & Blogs; 24=Entertainment, "
                        "27=Education, 28=Science & Technology")
    p.add_argument("--privacy", default="private",
                   choices=["private", "unlisted", "public"])
    p.add_argument("--publish-at",
                   help="RFC 3339 UTC, e.g. 2026-12-23T00:00:00Z; "
                        "forces private until then")
    p.add_argument("--made-for-kids", action="store_true")
    p.add_argument("--ai-disclosure", action="store_true",
                   help="sets containsSyntheticMedia (altered/synthetic "
                        "content disclosure)")
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("video-delete",
                       help="delete own video (dry-run default)")
    p.add_argument("--video-id", required=True)
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("thumbnail-set",
                       help="set custom thumbnail (dry-run default)")
    p.add_argument("--video-id", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("comments-list", help="comment threads on a video")
    p.add_argument("--video-id", required=True)
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("comment-reply",
                       help="reply to a comment (dry-run default)")
    p.add_argument("--parent-id", required=True,
                   help="topCommentId from comments-list")
    p.add_argument("--text", required=True)
    p.add_argument("--execute", action="store_true")

    sub.add_parser("playlists-list", help="own playlists")

    p = sub.add_parser("playlist-create",
                       help="create playlist (dry-run default)")
    p.add_argument("--title", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--privacy", default="public",
                   choices=["private", "unlisted", "public"])
    p.add_argument("--language", default="en")
    p.add_argument("--execute", action="store_true")

    sub.add_parser("channel-sections-list",
                   help="own channel sections/layout")

    p = sub.add_parser("channel-section-create",
                       help="create channel section (dry-run default)")
    p.add_argument("--type", required=True,
                   help="recentUploads|singlePlaylist|multiplePlaylists|"
                        "popularUploads|subscriptions|channels|likes")
    p.add_argument("--title")
    p.add_argument("--playlist-id")
    p.add_argument("--position", type=int, default=0)
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("watermark-set",
                       help="set branding watermark (dry-run default)")
    p.add_argument("--file", required=True, help="transparent PNG, 150x150")
    p.add_argument("--position", default="bottomRight",
                   choices=["topLeft", "topRight", "bottomLeft",
                            "bottomRight"])
    p.add_argument("--offset-ms", type=int, default=0)
    p.add_argument("--duration-ms", type=int, default=15000)
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("playlist-add",
                       help="add video to playlist (dry-run default)")
    p.add_argument("--playlist-id", required=True)
    p.add_argument("--video-id", required=True)
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("analytics-channel",
                       help="channel analytics report (read-only)")
    p.add_argument("--start", help="YYYY-MM-DD, default 28 days before end")
    p.add_argument("--end", help="YYYY-MM-DD, default 2 days ago "
                                  "(analytics lag)")
    p.add_argument("--dimensions", help="e.g. day")
    p.add_argument("--monetary", action="store_true",
                   help="add estimatedRevenue (YPP channels only)")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("analytics-video",
                       help="per-video analytics + traffic sources "
                            "(read-only)")
    p.add_argument("--video-id", required=True)
    p.add_argument("--start", help="YYYY-MM-DD, default 28 days before end")
    p.add_argument("--end", help="YYYY-MM-DD, default 2 days ago "
                                  "(analytics lag)")
    p.add_argument("--monetary", action="store_true",
                   help="add estimatedRevenue (YPP channels only)")
    p.add_argument("--dry-run", action="store_true")


    p = sub.add_parser("reporting-types",
                       help="list bulk report types (read-only)")
    p.add_argument("--include-system-managed", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("reporting-jobs",
                       help="list reporting jobs (read-only)")
    p.add_argument("--include-system-managed", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("reporting-job-create",
                       help="create a daily bulk CSV job "
                            "(dry-run default)")
    p.add_argument("--report-type-id", required=True,
                   help="from reporting-types, e.g. "
                        "channel_basic_a2")
    p.add_argument("--name", help="default: report type id")
    p.add_argument("--execute", action="store_true")

    p = sub.add_parser("reporting-reports",
                       help="list generated reports for a job "
                            "(read-only)")
    p.add_argument("--job-id", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("reporting-download",
                       help="download a report CSV and summarise it")
    p.add_argument("--download-url", required=True,
                   help="downloadUrl from reporting-reports")
    p.add_argument("--out", help="optional path to save the CSV")
    p.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    global CHANNEL, CREDENTIAL
    CHANNEL = args.channel
    if CHANNEL:
        valid(CHANNEL, SLUG_RE, "channel slug",
              "Lowercase letters, digits and hyphens, e.g. my-channel.")
    elif args.command not in ("setup", "doctor", "channels-list"):
        configured = sorted(load_channels())
        if len(configured) == 1:
            CHANNEL = configured[0]
        elif not configured:
            raise SystemExit(
                "no channels configured yet. Run "
                "`python3 bin/youtube.py setup` to add your channel.")
        else:
            raise SystemExit(
                "several channels configured (" + ", ".join(configured) +
                "); pick one with --channel <slug>.")
    CREDENTIAL = credential_for(CHANNEL) if CHANNEL else None
    {
        "setup": cmd_setup,
        "doctor": cmd_doctor,
        "channels-list": cmd_channels_list,
        "channel-register": cmd_channel_register,
        "channel-info": cmd_channel_info,
        "channel-customize": cmd_channel_customize,
        "videos-list": cmd_videos_list,
        "video-stats": cmd_video_stats,
        "upload": cmd_upload,
        "video-delete": cmd_video_delete,
        "thumbnail-set": cmd_thumbnail_set,
        "comments-list": cmd_comments_list,
        "comment-reply": cmd_comment_reply,
        "playlists-list": cmd_playlists_list,
        "playlist-create": cmd_playlist_create,
        "channel-sections-list": cmd_channel_sections_list,
        "channel-section-create": cmd_channel_section_create,
        "watermark-set": cmd_watermark_set,
        "playlist-add": cmd_playlist_add,
        "analytics-channel": cmd_analytics_channel,
        "analytics-video": cmd_analytics_video,
        "reporting-types": cmd_reporting_types,
        "reporting-jobs": cmd_reporting_jobs,
        "reporting-job-create": cmd_reporting_job_create,
        "reporting-reports": cmd_reporting_reports,
        "reporting-download": cmd_reporting_download,
    }[args.command](args)


if __name__ == "__main__":
    main()
