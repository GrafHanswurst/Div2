# Division 2 Escalation → Discord

Posts the weekly Escalation missions, each mission's daily drop and the
Requisition vendor caches to a Discord channel once a day.

Data comes from [ProtoTrack.gg Target Loot](https://prototrack.gg/target-loot/target-loot.php),
which volunteers fill in a few minutes after the 08:00 UTC reset.

## How it works

- GitHub Actions starts `escalation.py` twice an hour (cron `7,37 7-14 * * *`, UTC). GitHub
  silently drops many scheduled runs, so **one run that starts is enough**: it waits until
  **10:00 Berlin time**, then checks every 15 minutes inside the same run.
- Each check reads the page and compares missions, drops and caches with the last post
  (`state/last_posted.json`). If they changed, it posts and commits the new state.
- The other scheduled runs are backups. While one run is working they wait in the queue
  (GitHub cancels the extra queued ones, which is harmless) and stop at once if today's
  post is done.
- After one post per day it stops. If nothing changed by **16:59 Berlin** it gives up
  for the day (change `GIVE_UP_HOUR` in `escalation.py`).
- If the page layout changes and the script can't find 5 missions, the run fails and
  GitHub emails you.

## Setup

1. **Discord webhook**: in Discord, open the channel's settings → *Integrations* →
   *Webhooks* → *New Webhook*, name it and click *Copy Webhook URL*.
2. **Repository secret**: on GitHub open the repo → *Settings* → *Secrets and variables*
   → *Actions* → *New repository secret*. Name: `DISCORD_WEBHOOK_URL`, value: the URL.
3. **Workflow permissions**: *Settings* → *Actions* → *General* → *Workflow permissions*
   → *Read and write permissions* → *Save* (needed to commit the state file).
4. **Test**: *Actions* tab → *Escalation daily post* → *Run workflow*. With *dry run*
   ticked it only prints what it would post. Untick *dry run* and tick *force* to post now.

## On-time trigger (cron-job.org)

GitHub's own schedule often starts hours late, so an outside scheduler calls the
workflow every 15 minutes from 10:00 to 16:45 Berlin time. Each call checks once
(`single_check`) and stops; once today's post is done the rest exit at once. The GitHub
cron above stays as a fallback. Runs share one queue and read the latest state file, so
nothing is posted twice.

1. **Token**: GitHub → your avatar → *Settings* → *Developer settings* → *Personal access
   tokens* → *Fine-grained tokens* → *Generate new token*. Repository access: *Only select
   repositories* → `div2`. Permissions → Repository → **Actions: Read and write**. Copy it.
2. **cron-job.org**: sign up (free) → *Create cronjob*.
   - URL: `https://api.github.com/repos/GrafHanswurst/div2/actions/workflows/escalation.yml/dispatches`
   - Schedule: *Custom* → minutes `0,15,30,45`, hours `10–16`, every day; time zone
     `Europe/Berlin`.
   - *Advanced* → Request method `POST`; headers:
     - `Authorization: Bearer <your token>`
     - `Accept: application/vnd.github+json`
     - `X-GitHub-Api-Version: 2022-11-28`
     - `Content-Type: application/json`
   - Request body:
     `{"ref":"main","inputs":{"dry_run":"false","force":"false","single_check":"true"}}`
   - Save, then *Test run*: GitHub answers `204` (or `200`), and a run shows in the Actions tab.
3. When the token expires, generate a new one and paste it into the `Authorization` header.

## Notes

- GitHub starts scheduled runs late at busy times (often 5–20 minutes, especially on the hour).
- GitHub pauses scheduled workflows in public repos after 60 days without repository activity.
  The daily state commit counts as activity, so this should not happen while it posts.
