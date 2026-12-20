#!/usr/bin/env python3
"""Post The Division 2 Escalation missions and daily drops to Discord.

Runs from GitHub Actions a few times a day. One run is enough: it
  1. stops at once if today's post is done, else waits until START_HOUR (Berlin time),
  2. reads the ProtoTrack Target Loot page,
  3. compares missions / drops / caches with the last posted data,
  4. posts to the Discord webhook if they changed and saves the new state,
     otherwise checks again every 15 minutes until GIVE_UP_HOUR ends.

Only the Python standard library is used, so the workflow needs no installs.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

SOURCE_URL = "https://prototrack.gg/target-loot/target-loot.php"
TZ = ZoneInfo("Europe/Berlin")
START_HOUR = 10   # first check, Berlin time (your request)
GIVE_UP_HOUR = 16  # last check before giving up for the day (a guess, adjust freely)
STATE_FILE = Path(__file__).parent / "state" / "last_posted.json"
EXPECTED_MISSIONS = 5
CHECK_EVERY = 15 * 60       # seconds between checks inside one run
MAX_RUNTIME = 5 * 3600 + 40 * 60  # stay under GitHub's 6 h job limit


# ---------------------------------------------------------------- scraping

class _TextLines(HTMLParser):
    """Turn HTML into a list of visible text lines (one per text node)."""

    SKIP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._skip:
            return
        text = re.sub(r"\s+", " ", html.unescape(data)).strip()
        if text:
            self.lines.append(text)


def page_lines(raw_html: str) -> list[str]:
    parser = _TextLines()
    parser.feed(raw_html)
    return parser.lines


def _section(lines: list[str], start: str, stops: list[str]) -> list[str]:
    """Lines after the heading containing `start` up to the first `stops` heading."""
    begin = next((i for i, l in enumerate(lines) if start.lower() in l.lower()), None)
    if begin is None:
        return []
    out = []
    for line in lines[begin + 1:]:
        if any(s.lower() in line.lower() for s in stops):
            break
        out.append(line)
    return out


# A row ends with its "last seen" cell, e.g. "7 days ago", "yesterday", "today", "never".
_ROW_END = re.compile(r"(\bago\b|^yesterday$|^today$|^never$|^new$)", re.I)
# Header / filler lines inside the table that are not data.
_NOISE = re.compile(
    r"^(missions?|target loot|loot history|appearances?|last seen|\d+ missions?|"
    r"\d+ selected|daily cache rotation|cache|item|contents)$",
    re.I,
)
_SET_TYPE = re.compile(r"^\(?\s*(brand set|gear set|exotic|named item|weapon|gear)\s*\)?$", re.I)


def _rows(block: list[str]) -> list[list[str]]:
    """Split a section into rows.

    Each row ends with its "Last seen" value: the line after a "Last seen"
    label (e.g. "7 days ago" or "No earlier record"), or, if the page has no
    labels, a line that looks like a last-seen value. That value is dropped.
    """
    rows, current, after_label = [], [], False
    for line in block:
        if after_label:
            rows.append(current)
            current, after_label = [], False
            continue
        if re.fullmatch(r"last seen:?", line, re.I):
            # With no cells yet it is the table's column header, not a row label.
            after_label = bool(current)
            continue
        if _NOISE.match(line):
            continue
        if _ROW_END.search(line):
            rows.append(current)
            current = []
            continue
        current.append(line)
    if current and any(re.search(r"[A-Za-z]", c) for c in current):
        rows.append(current)
    return rows


def _clean_row(row: list[str]) -> tuple[str, str, str]:
    """(name, item, kind) from one table row; counts and 'last seen' are dropped."""
    cells = [
        c for c in row
        if not re.fullmatch(r"[\d\s×x]+(times?)?", c, re.I)
        and re.search(r"[A-Za-z]", c)  # drop badges like "!" or "·"
    ]
    name = cells[0] if cells else ""
    rest = cells[1:]
    kind = ""
    for c in list(rest):
        m = re.fullmatch(r",?\s*show (gear set|brand set) details", c, re.I)
        if m:
            kind = m.group(1).title()
            rest.remove(c)
    for c in list(rest):
        m = _SET_TYPE.match(c)
        if m:
            kind = m.group(1).title()
            rest.remove(c)
    item = rest[0] if rest else ""
    # "Gila Guard (brand set)" written in one cell
    m = re.match(r"^(.*?)\s*\((brand set|gear set|exotic|named item)\)$", item, re.I)
    if m:
        item, kind = m.group(1), m.group(2).title()
    return name, item, kind


def parse(raw_html: str) -> dict:
    lines = page_lines(raw_html)
    full = "\n".join(lines)

    # Until 2026-12-18 the table had an "Escalation Missions" heading. Since
    # 2026-12-19 it starts with a bare "Missions" column header instead.
    missions_block = _section(lines, "Escalation Missions", ["Requisition Vendor"])
    if not missions_block:
        begin = next((i for i, l in enumerate(lines) if l.lower() == "missions"), None)
        if begin is not None:
            missions_block = _section(lines[begin:], "Missions", ["Requisition Vendor"])
    # The hidden set-detail panels and the "History since ..." note follow the
    # vendor table since 2026-12-19, so stop there too.
    vendor_block = _section(lines, "Requisition Vendor",
                            ["History since", "Core attribute", "Free from day one", "Help with the daily"])

    # Since 2026-12-16 the page carries hidden set-detail panels after the
    # table ("Gear Set", "Rigger", "Core attribute: ...", ...). Cut them off.
    cut = next((i for i, l in enumerate(missions_block) if l.lower().startswith("core attribute")), None)
    if cut is not None:
        missions_block = missions_block[:max(cut - 2, 0)]

    missions = [
        {"mission": n, "drop": i, "type": k}
        for n, i, k in (_clean_row(r) for r in _rows(missions_block))
        if n and i
    ]
    caches = [
        {"cache": n, "item": i}
        for n, i, _ in (_clean_row(r) for r in _rows(vendor_block))
        if n and i
    ]

    # "Rotation week" may be followed by "24 Nov", "–", "30 Nov 2026" as separate nodes.
    # Since 2026-12-19: "Weekly Escalation Rotation", "15", "–", "21 Dec 2026"
    # and "Updated", "08:01 UTC" as separate lines.
    week = re.search(r"(?:Rotation week|Weekly Escalation Rotation)\s*(.+?\d{4})", " ".join(lines))
    updated = re.search(r"(?:Last updated|^Updated$)\s*(.+)", full, re.M)
    if os.environ.get("DRY_RUN", "").lower() == "true":
        print("Page text, missions section:", missions_block)
        print("Page text, vendor section:", vendor_block)
    return {
        "missions": missions,
        "caches": caches,
        "week": week.group(1).strip() if week else "",
        "updated": updated.group(1).strip() if updated else "",
    }


def signature(data: dict) -> dict:
    """The part that is compared with the previous post."""
    return {"missions": data["missions"], "caches": data["caches"]}


def fetch() -> str:
    req = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "div2-escalation-discord-bot (GitHub Actions)"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ---------------------------------------------------------------- discord

def discord_payload(data: dict, today: str) -> dict:
    mission_lines = [
        f"**{m['mission']}**\n└ {m['drop']}" + (f" *({m['type']})*" if m["type"] else "")
        for m in data["missions"]
    ]
    fields = [{"name": "Missions & daily drops", "value": "\n".join(mission_lines)[:1024], "inline": False}]
    if data["caches"]:
        fields.append({
            "name": "Requisition vendor caches",
            "value": "\n".join(f"**{c['cache']}**: {c['item']}" for c in data["caches"])[:1024],
            "inline": False,
        })
    footer = "Data: ProtoTrack.gg Target Loot"
    if data["updated"]:
        footer += f" · last updated {data['updated']}"
    return {
        "username": "Escalation",
        "embeds": [{
            "title": f"Escalation · {today}",
            "url": SOURCE_URL,
            "description": f"Rotation week {data['week']}" if data["week"] else None,
            "color": 0xF26722,
            "fields": fields,
            "footer": {"text": footer},
        }],
    }


def post(webhook: str, payload: dict) -> None:
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "div2-escalation-discord-bot"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Discord returned HTTP {resp.status}")


# ---------------------------------------------------------------- main

def set_output(key: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as fh:
            fh.write(f"{key}={value}\n")


def check_once(now: datetime, state: dict, force: bool, dry_run: bool) -> str:
    """One look at ProtoTrack. Returns "done", "retry" or "error"."""
    data = parse(fetch())
    print(json.dumps(data, indent=2, ensure_ascii=False))

    if len(data["missions"]) != EXPECTED_MISSIONS:
        print(f"::error::Expected {EXPECTED_MISSIONS} missions, parsed {len(data['missions'])}. "
              "The page layout may have changed.")
        return "error"

    if not force and signature(data) == state.get("signature"):
        print(f"{now:%H:%M} Berlin: data is the same as the last post.")
        return "retry"

    payload = discord_payload(data, now.strftime("%a %d %b %Y"))
    if dry_run:
        print("DRY RUN, would post:\n" + json.dumps(payload, indent=2, ensure_ascii=False))
        return "done"

    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    if not webhook:
        print("::error::The DISCORD_WEBHOOK_URL secret is not set.")
        return "error"
    post(webhook, payload)
    print("Posted to Discord.")

    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(
        {"posted_on": now.strftime("%Y-%m-%d"), "posted_at": now.isoformat(timespec="minutes"),
         "signature": signature(data)},
        indent=2, ensure_ascii=False) + "\n")
    set_output("state_changed", "true")
    return "done"


def main() -> int:
    """Keep checking inside this one run until today's post is done.

    GitHub drops many scheduled runs (on 2026-12-18 only one of 32 started), so a
    run that starts must not rely on later runs to retry: it waits for START_HOUR,
    then checks every CHECK_EVERY seconds until it posts, the day's window ends,
    or the run nears GitHub's job time limit (a later scheduled run takes over).
    """
    force = os.environ.get("FORCE", "").lower() == "true"
    dry_run = os.environ.get("DRY_RUN", "").lower() == "true"
    # Set by the outside scheduler (cron-job.org), which calls every 15 minutes itself:
    # look once and stop instead of waiting inside the run.
    single = os.environ.get("SINGLE_CHECK", "").lower() == "true"
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    started = time.monotonic()

    if force or dry_run:  # manual runs: one look, no waiting
        try:
            return 0 if check_once(datetime.now(TZ), state, force, dry_run) != "error" else 1
        except Exception as exc:  # noqa: BLE001
            print(f"::error::{exc}")
            return 1

    last_error = None
    while True:
        now = datetime.now(TZ)
        today = now.strftime("%Y-%m-%d")
        if state.get("posted_on") == today:
            print(f"Already posted today ({today}). Nothing to do.")
            return 0
        if now.hour > GIVE_UP_HOUR:
            if last_error:
                print(f"::error::Giving up for today. Last error: {last_error}")
                return 1
            if time.monotonic() - started < 60:
                print(f"::warning::{now:%H:%M} Berlin: GitHub started this run after the "
                      f"{GIVE_UP_HOUR + 1}:00 cutoff, so nothing was checked today.")
            else:
                print(f"::warning::{now:%H:%M} Berlin: giving up for today, the data never changed.")
            return 0

        start = now.replace(hour=START_HOUR, minute=0, second=0, microsecond=0)
        if now < start:
            wait = (start - now).total_seconds()
            print(f"{now:%H:%M} Berlin: waiting until {START_HOUR}:00 to start checking.")
        else:
            try:
                result = check_once(now, state, force, dry_run)
            except Exception as exc:  # noqa: BLE001  (network trouble: try again later)
                result, last_error = "retry", exc
                print(f"::warning::{exc}")
            if result == "done":
                return 0
            if result == "error":
                return 1
            wait = CHECK_EVERY

        if single:
            print("Single check: stopping now; the outside scheduler calls again in 15 minutes.")
            return 0
        if time.monotonic() - started + wait > MAX_RUNTIME:
            print("Near the job time limit; the next scheduled run will continue.")
            return 0
        print(f"Checking again in {wait / 60:.0f} minutes.")
        sys.stdout.flush()
        time.sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
