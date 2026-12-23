# Google Cloud Setup Guide

This guide creates your own Google Cloud project and OAuth client so
the Muse YouTube Connector can manage your channel through the
official YouTube APIs. You do this once; the same OAuth client is
reused for every channel you add later.

**Golden rule:** your Client Secret goes only into Muse's secure
connection page. Never paste it into chat, a file, or this repo, and
never share a screenshot that shows it.

You need: the Google account that **owns** the channel (for a Brand
Account channel, the primary owner account — Studio Manager/Editor
access is not visible to the API).

## 1. Create a Google Cloud project

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
   and sign in with the Google account that owns your channel.
2. Click the project selector at the top, then **New Project**.
3. Name it something you will recognise, e.g. `Muse YouTube Connector`,
   and click **Create**.
4. Make sure the new project is selected in the project selector
   before continuing.

Expected result: the console header shows your new project name.

## 2. Enable the three YouTube APIs

For each API below: open the left menu **APIs & Services → Library**,
search the exact name, open it, and click **Enable**.

| Exact name in the Library | What it is for |
|---|---|
| **YouTube Data API v3** | Channel info, uploads, thumbnails, comments, playlists |
| **YouTube Analytics API** | Views, watch time, retention, traffic sources, revenue |
| **YouTube Reporting API** | Bulk daily CSV reports |

Enable all three **before** consenting. If you consent first and
enable later, you will have to consent again.

Expected result: each API page shows **Manage** instead of Enable, and
all three appear under **APIs & Services → Enabled APIs & services**.

## 3. Configure the OAuth consent screen

Open the left menu **Google Auth Platform**. If you see "Google Auth
platform not configured yet", click **Get Started** and walk through:

1. **App Information** — App name (e.g. `Muse YouTube Connector`; this
   is what Google shows you at consent) and a **User support email**
   you monitor. Click **Next**.
2. **Audience** — choose the user type:
   - If Google offers **Personal** mode and the project was created by
     the same account that owns the channel, Personal is the simplest:
     only that account can authorise, with no verification, no
     "unverified app" warning and no 7-day token expiry. It is a
     one-time choice; a channel under a different Google account would
     need its own project.
   - Otherwise choose **External** (Internal is only for Google
     Workspace organisations). See step 6 for Testing vs Publish.
   Click **Next**.
3. **Contact Information** — an email Google can notify about project
   changes. Click **Next**, agree to the Google API Services User
   Data Policy, and finish.

Then add the scopes: **Google Auth Platform → Data Access → Add or
remove scopes**, and select exactly these five:

| Scope | What it allows |
|---|---|
| `https://www.googleapis.com/auth/youtube.upload` | Upload videos. Nothing else. |
| `https://www.googleapis.com/auth/youtube` | Manage your own channel: playlists, thumbnails, video metadata/status. |
| `https://www.googleapis.com/auth/youtube.force-ssl` | View, reply to and delete comments on your own videos. |
| `https://www.googleapis.com/auth/yt-analytics.readonly` | Read analytics reports: views, watch time, subscribers, traffic sources. |
| `https://www.googleapis.com/auth/yt-analytics-monetary.readonly` | Read revenue metrics (returns data only for Partner Program channels). |

The Reporting API uses the two analytics scopes; there is no separate
reporting scope. Click **Update**, then **Save**.

Expected result: Data Access lists the five scopes above.

## 4. Create the OAuth client

1. **Google Auth Platform → Clients → Create Client**.
2. **Application type:** `Web application`.
3. **Name:** anything, e.g. `Muse YouTube`.
4. Under **Authorized redirect URIs**, click **Add URI** and enter
   exactly:

   ```text
   https://agent.meta.ai/api/hatch/oauth/callback
   ```

   Character for character — no trailing slash, no extra path. A
   mismatch here is the `redirect_uri_mismatch` error later.
5. Click **Create**.

Expected result: Google shows your **Client ID** and **Client
Secret**.

## 5. Hand the credentials to Muse — securely

- The Client ID and Client Secret appear in the dialog after creation,
  and the client is listed under **Google Auth Platform → Clients**.
  The secret itself is shown **only once**; Google will not display it
  again later.
- Paste them **only** into Muse's secure connection page when Muse
  asks. Never into chat, a file, an environment file you commit, or a
  screenshot.
- If you lose the secret: open the client, use **Add secret** to
  create a new one, reconnect in Muse with the new secret, and only
  then delete the old one. Deleting/rotating a secret **before**
  reconnecting breaks the existing connection immediately.

Expected result: Muse confirms the connection and Google shows the
consent screen during the flow (next step).

## 6. Testing mode vs Publish app

This applies to **External** apps (Personal/Internal apps skip it).

- **Testing** (the default): only accounts you list under **Google
  Auth Platform → Audience → Test users** can consent — add the
  channel-owning account there, or consent fails. Authorisations and
  refresh tokens **expire 7 days after consent**, so the connector
  stops working every week until you reconnect.
- **Publish app** (Audience page → **Publish app**, status becomes
  **In production**): removes the test-user list and the 7-day expiry.
  Until Google verifies your app for these scopes, consent shows an
  **"unverified app"** warning — for your own project connecting your
  own channel, that warning is expected; continue through
  **Advanced** if Google asks. A token issued while in Testing still
  expires on its original date, so reconnect once after publishing.

For a connector you rely on daily, publish the app (or use Personal
mode from step 3) so tokens do not expire weekly.

## 7. Consent: choose the right channel

One token manages exactly **one** channel/Brand Account. At consent:

1. Sign in with the channel-owning Google account.
2. If Google shows **"Choose your account or a brand account"**, pick
   the exact channel this connection is for — not the personal/default
   entry.
3. Approve the five permissions.

The picker only appears when the consent link requests it
(`prompt=consent select_account`); without it Google silently binds
the token to the default channel. If that happened, `doctor` will say
the token belongs to a different channel and writes stay refused —
reconnect and choose correctly. Nothing is uploaded to the wrong
channel in the meantime; that is what the channel guard is for.

**Second channel?** Reuse the same OAuth client and secret: run the
setup wizard again for the new channel, then connect it in Muse's
secure flow choosing that channel in the picker. No new project, no
new client, no secret rotation.

Expected result: `python3 bin/youtube.py doctor` reports the token
matches your expected channel, and `channel-info` shows your channel.

## 8. Quota basics

Quota is per Google Cloud project (shared by all channels on the same
client) and resets at **midnight Pacific Time**:

- **100 `videos.insert` (upload) calls/day**, 1 unit each, in their
  own bucket.
- **100 `search.list` calls/day** in their own bucket (this connector
  does not use search).
- **10,000 units/day** shared by everything else: list reads ~1 unit,
  thumbnail/playlist/comment writes ~50 units.
- Analytics and Reporting calls do not consume Data API quota.
- Every request counts, including invalid ones.

When a bucket runs out the API returns **403 `quotaExceeded`**. Stop
and wait for the reset — retrying only makes it worse, and the
connector treats it as a hard stop. (A channel can also hit YouTube's
own per-channel upload limit, `uploadLimitExceeded`; that is separate
from API quota and more quota does not fix it.)

To get more than the default, submit Google's **YouTube API Services
Audit and Quota Extension Form** (linked from the YouTube Data API
quota documentation). It is free, requires a compliance audit, and
can take weeks — apply before you need it, not after.

## 9. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| **401** invalid credentials | No valid token reached the API: the connection was never completed, the secret was rotated/deleted, or a Testing-mode refresh token passed 7 days. Reconnect in Muse's secure flow; publish the app or use Personal mode to stop weekly expiry (step 6). |
| **403** `quotaExceeded` | A quota bucket is empty. Stop until midnight Pacific; do not retry in a loop. See step 8 for more quota. |
| **403** scope/insufficient permissions | An API was not enabled (step 2) or a scope is missing (step 3). Enable/add, then reconnect so consent covers it. |
| `redirect_uri_mismatch` | The redirect URI in your OAuth client differs from `https://agent.meta.ai/api/hatch/oauth/callback`. Fix it under **Google Auth Platform → Clients** — exact match, no trailing slash. |
| No channel picker at consent | The consent link lacked `prompt=consent select_account`, or you are signed in with an account that does not own the channel (Studio Manager/Editor is not enough). Reconnect with a picker link as the owner account. |
| Token bound to the wrong channel | `doctor` reports the mismatch and writes are refused. Reconnect that slot and choose the correct channel/Brand Account in the picker (step 7). |
| Consent blocked: app in Testing / access denied | Your account is not on the test-user list. Add it under **Audience → Test users**, or publish the app (step 6). |
| "Unverified app" warning | Expected for an External app Google has not verified. For your own project and channel, continue via **Advanced**. Personal mode avoids it entirely. |
| Analytics returns nothing | Data lags about 2 days; very recent ranges are partial. Revenue metrics need a Partner Program channel. |
| Reporting job has no reports yet | The first report can take 24–48 hours after job creation; data lags 1–2 days. |

Still stuck? Run `python3 bin/youtube.py doctor` — it checks the
config, the credential route and the token's channel, and prints the
next step in plain words.
