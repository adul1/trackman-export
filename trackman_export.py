#!/usr/bin/env python3
"""trackman-export: download your own Trackman golf data.

Logs in to your Trackman account and pulls every activity: each shot with every
measurement Trackman stores (club, ball, impact location, trajectories), course-play
scorecards, the web reports behind your report links, and any shot videos attached to
them. `csv` then flattens everything into one spreadsheet-ready file.

  trackman-export login                  # approve the code in your browser, once
  trackman-export activities             # list what's on your account
  trackman-export pull --all             # download everything (skips what you already have)
  trackman-export pull --since 2026-11-01
  trackman-export report URL [URL ...]   # any shared report link; no login needed
  trackman-export csv --imperial         # -> trackman-data/strokes.csv
  trackman-export schema                 # dump the API schema, for exploring
  trackman-export logout

Unofficial: not affiliated with or endorsed by Trackman. The APIs are private and can
change without notice. Use it on your own account only, at low volume.
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

__version__ = "0.1.0"

AUTHORITY = "https://login.trackmangolf.com"
GRAPHQL = "https://api.trackmangolf.com/graphql"
REPORTS = "https://golf-player-activities.trackmangolf.com/api/reports"
CLIENT_ID = "old-golf-app.c686e909-5102-45ac-9860-8d0b789073ae"   # Trackman Golf app, public client
SCOPES = "openid profile offline_access https://auth.trackman.com/dr/cloud"
TOKEN = Path(os.environ.get("TRACKMAN_TOKEN_FILE", Path.home() / ".config/trackman-export/token.json"))
UA = f"trackman-export/{__version__}"
PAUSE = 1.0   # seconds between API calls

# ---------------------------------------------------------------- GraphQL documents
STROKE_TYPES = ("SessionActivity", "VirtualRangeSessionActivity", "PerformancePuttingSessionActivity",
                "SimulatorSessionActivity", "ShotAnalysisSessionActivity", "TracySessionActivity",
                "MapMyBagSessionActivity")
STROKE_FRAGMENTS = " ".join(f"... on {t} {{ sessionId strokeCount }}" for t in STROKE_TYPES)

ACTIVITIES = """query Activities($skip: Int, $take: Int) {
  me { activities(skip: $skip, take: $take, includeHidden: true) {
    pageInfo { hasNextPage }
    items { __typename id kind time isHidden
      %s
      ... on ShotAnalysisSessionActivity { reportLink }
      ... on DynamicReportActivity { reportId reportLink subject type }
      ... on ScreencastActivity { subject message videoUrl thumbnailUrl }
      ... on VideoActivityType { measurementId videoSessionId: sessionId videoId videoUrl thumbnailUrl }
      ... on CoursePlayActivity { grossScore toPar numberOfHolesToPlay course { displayName } } } } } }
""" % STROKE_FRAGMENTS
VIDEO_TYPES = ("ScreencastActivity", "VideoActivityType")

MEASUREMENT_FIELDS = """id time kind playerDexterity detectedClubCategory teePosition targetPosition
  clubSpeed attackAngle clubPath dynamicLoft faceAngle spinLoft faceToPath swingPlane swingDirection
  swingRadius lowPointDistance lowPointHeight lowPointSide dPlaneTilt impactOffset impactHeight
  dynamicLie strokeLength backswingTime forwardswingTime tempo ballSpeed ballSpeedDifference
  smashFactor smashIndex launchAngle launchDirection spinRate spinRateDifference spinIndex spinAxis
  gyroSpinAngle skidDistance curve maxHeight carry total carrySide totalSide landingAngle
  landingHeight hangTime lastData rollSpeed rollPercentage speedDrop side entrySpeedDistance break
  totalBreak rollDeceleration bounces effectiveStimp elevation flatStimp slopePercentageSide
  slopePercentageRise spinAxisActual curveActual carryActual totalActual carrySideActual
  totalSideActual landingAngleActual reducedAccuracy"""
TRAJECTORY = "kind xFit yFit zFit spinRateFit timeInterval validTimeInterval measuredTimeInterval"

SESSION = """query Session($id: ID!) { node(id: $id) {
  __typename
  ... on PlayerActivity { id kind time isHidden }
  %s
  ... on ShotAnalysisSessionActivity { reportLink }
  ... on SessionActivityInterface { strokes {
    time club ball targetDistance
    tags { value group origin }
    clubData { name kind loft lie }
    impactLocation { impactOffset impactHeight dynamicLie }
    measurement { %s ballTrajectory { %s } clubTrajectory { %s } }
    normalizedMeasurement { %s } } } } }
""" % (STROKE_FRAGMENTS, MEASUREMENT_FIELDS, TRAJECTORY, TRAJECTORY, MEASUREMENT_FIELDS)

SHOT_MEASUREMENT = """attackAngle backswingTime ballSpeed bounces break carry carryActual carrySide
  carrySideActual clubPath clubSpeed curve curveActual distanceFromPin distanceFromPinTotal dPlaneTilt
  dynamicLie dynamicLoft effectiveStimp elevation entrySpeedDistance faceAngle faceToPath flatStimp
  forwardswingTime gyroSpinAngle hangTime impactHeight impactOffset landingAngle landingAngleActual
  landingHeight lastData launchAngle launchDirection lowPointDistance lowPointHeight lowPointSide
  maxHeight rollDeceleration rollPercentage rollSpeed side skidDistance slopePercentageRise
  slopePercentageSide smashFactor speedDrop spinAxis spinAxisActual spinLoft spinRate strokeLength
  swingDirection swingPlane swingRadius targetDistance tempo total totalActual totalBreak totalSide
  totalSideActual"""

COURSE = """query Course($id: ID!) { node(id: $id) { __typename
  ... on CoursePlayActivity { id kind time isHidden gameType grossScore netScore toPar
    numberOfHolesToPlay state course { displayName courseLocation }
    scorecard { hasVideos teeName par
      holes { holeNumber par distance grossScore putts hasVideos
        shots { id shotNumber club launchTime finalTime launchLie finalLie shotResult total
          measurement { %s }
          videos { videoKind videoUrl launchTimeInSeconds finalTimeInSeconds isHidden } } } } } } }
""" % SHOT_MEASUREMENT

GENERIC = "query Node($id: ID!) { node(id: $id) { __typename ... on PlayerActivity { id kind time isHidden } } }"

INTROSPECTION = """query { __schema { queryType { name } mutationType { name } types { name kind description
  enumValues { name }
  fields(includeDeprecated: true) { name description args { name }
    type { name kind ofType { name kind ofType { name kind ofType { name kind } } } } } } } }"""


# ---------------------------------------------------------------- HTTP + auth
def _request(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def post(url: str, *, form: dict | None = None, body: dict | None = None,
         bearer: str | None = None) -> dict:
    headers = {"Accept": "application/json"}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        return json.loads(_request(url, data, headers))
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        try:
            return {"_status": e.code, **json.loads(text)}
        except (json.JSONDecodeError, TypeError):
            raise SystemExit(f"{url} -> HTTP {e.code}: {text[:300]}")


def _save_token(resp: dict, old: dict | None = None) -> dict:
    tok = {"access_token": resp["access_token"],
           "refresh_token": resp.get("refresh_token") or (old or {}).get("refresh_token"),
           "expires_at": time.time() + int(resp.get("expires_in", 3600))}
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(tok))
    os.chmod(tmp, 0o600)
    tmp.replace(TOKEN)
    return tok


def login() -> None:
    auth = post(f"{AUTHORITY}/connect/deviceauthorization", form={"client_id": CLIENT_ID, "scope": SCOPES})
    if "device_code" not in auth:
        raise SystemExit(f"device authorization failed: {auth}")
    url = auth.get("verification_uri_complete") or auth["verification_uri"]
    if urllib.parse.urlparse(url).hostname != "login.trackmangolf.com":
        raise SystemExit(f"refusing unexpected verification URL: {url}")
    print(f"Open {url}\nand check it shows code {auth['user_code']}. Waiting...", file=sys.stderr)
    opener = {"darwin": ["open"], "win32": ["cmd", "/c", "start", ""]}.get(sys.platform, ["xdg-open"])
    try:
        subprocess.run([*opener, url], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    interval, deadline = int(auth.get("interval", 5)), time.time() + int(auth["expires_in"])
    while time.time() < deadline:
        time.sleep(interval)
        r = post(f"{AUTHORITY}/connect/token", form={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": CLIENT_ID, "device_code": auth["device_code"]})
        if "access_token" in r:
            _save_token(r)
            print(f"Logged in. Token saved to {TOKEN}", file=sys.stderr)
            return
        if r.get("error") == "slow_down":
            interval += 5
        elif r.get("error") != "authorization_pending":
            raise SystemExit(f"login failed: {r.get('error')}: {r.get('error_description')}")
    raise SystemExit("the code expired before it was approved; run login again")


def access_token() -> str:
    if os.environ.get("TRACKMAN_TOKEN"):
        return os.environ["TRACKMAN_TOKEN"].strip()
    if not TOKEN.exists():
        raise SystemExit("not logged in: run `trackman-export login`")
    tok = json.loads(TOKEN.read_text())
    if tok["expires_at"] - 60 > time.time():
        return tok["access_token"]
    if not tok.get("refresh_token"):
        raise SystemExit("login expired: run `trackman-export login`")
    r = post(f"{AUTHORITY}/connect/token", form={
        "grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": tok["refresh_token"]})
    if "access_token" not in r:
        raise SystemExit(f"could not refresh the login ({r.get('error')}): run `trackman-export login`")
    return _save_token(r, tok)["access_token"]


def gql(query: str, variables: dict | None = None) -> dict:
    r = post(GRAPHQL, body={"query": query, "variables": variables or {}}, bearer=access_token())
    if r.get("errors"):
        raise SystemExit("GraphQL: " + "; ".join(e.get("message", "?") for e in r["errors"]))
    return r["data"]


# ---------------------------------------------------------------- helpers
def guid_of(relay_id: str) -> str:
    """Relay node IDs are base64 'TypeName\\n<prefix><guid>'; return the GUID."""
    try:
        text = base64.b64decode(relay_id + "=" * (-len(relay_id) % 4)).decode(errors="replace")
    except ValueError:
        text = relay_id
    m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text, re.I)
    return m.group(0).lower() if m else re.sub(r"[^A-Za-z0-9]", "", relay_id)[-12:]


def stem(activity: dict) -> str:
    return f"{activity['time'][:10]}_{activity['kind'].lower()}_{guid_of(activity['id'])[:8]}"


def report_params(link: str) -> dict:
    """Map a shared report URL to the report API's request body."""
    q = {k.lower(): v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(link).query).items()}
    if "a" in q or "activityid" in q:
        return {"ActivityId": q.get("a") or q["activityid"]}
    for k in ("reportid", "r"):
        if k in q:
            return {"ReportId": q[k]}
    raise SystemExit(f"not a Trackman report link I recognise: {link}")


def fetch_report(link: str) -> dict:
    params = report_params(link)
    path = "getactivityreport" if "ActivityId" in params else "getreport"
    r = post(f"{REPORTS}/{path}", body=params)
    if r.get("_status"):
        raise SystemExit(f"report API -> HTTP {r['_status']} for {link}")
    return r


def find_videos(obj, where: str = "") -> list[tuple[str, str]]:
    """(label, url) for every video URL anywhere in a report or scorecard."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in ("videos",) and isinstance(v, list):
                for i, vid in enumerate(v):
                    if isinstance(vid, dict):
                        url = vid.get("url") or vid.get("Url") or vid.get("videoUrl") or vid.get("VideoUrl")
                        if url:
                            out.append((f"{where}{i}", url))
            else:
                label = where
                for key in ("Id", "id", "holeNumber", "shotNumber"):
                    if key in obj and isinstance(obj[key], (str, int)):
                        label = f"{where}{key[0]}{str(obj[key])[:8]}-"
                        break
                out += find_videos(v, label)
    elif isinstance(obj, list):
        for v in obj:
            out += find_videos(v, where)
    return out


def download_videos(doc: dict, folder: Path) -> int:
    n = 0
    for label, url in find_videos(doc):
        ext = Path(urllib.parse.urlparse(url).path).suffix or ".mp4"
        dest = folder / f"{re.sub(r'[^A-Za-z0-9_-]', '', label)}{ext}"
        if dest.exists():
            continue
        folder.mkdir(parents=True, exist_ok=True)
        try:
            dest.write_bytes(_request(url))
            n += 1
        except urllib.error.URLError as e:
            print(f"  video failed ({e}): {url[:80]}", file=sys.stderr)
        time.sleep(PAUSE / 2)
    return n


# ---------------------------------------------------------------- commands
def list_activities() -> list[dict]:
    items, skip = [], 0
    while True:
        page = gql(ACTIVITIES, {"skip": skip, "take": 100})["me"]["activities"]
        items += page["items"]
        skip += len(page["items"])
        if not page["pageInfo"]["hasNextPage"] or not page["items"]:
            break
        time.sleep(PAUSE)
    return sorted(items, key=lambda a: a["time"])


def describe(a: dict) -> str:
    if a.get("strokeCount") is not None:
        return f"{a['strokeCount']} shots"
    if a["__typename"] == "CoursePlayActivity":
        course = (a.get("course") or {}).get("displayName") or "course"
        return f"{course}, {a.get('grossScore')} ({a.get('toPar'):+d})" if a.get("toPar") is not None else course
    if a["__typename"] == "VideoActivityType":
        return "swing video"
    return a.get("subject") or ""


def video_path(out: Path, a: dict) -> Path:
    """Swing videos are named by measurement ID so they line up with strokes.csv."""
    ext = Path(urllib.parse.urlparse(a["videoUrl"]).path).suffix or ".mp4"
    if a["__typename"] == "VideoActivityType":
        return out / "videos" / "swings" / f"{a.get('measurementId') or a.get('videoId') or guid_of(a['id'])}{ext}"
    return out / "videos" / "screencasts" / f"{stem(a)}{ext}"


def cmd_activities(out: Path, as_json: bool) -> None:
    acts = list_activities()
    out.mkdir(parents=True, exist_ok=True)
    (out / "activities.json").write_text(json.dumps(acts, indent=1))
    if as_json:
        print(json.dumps(acts, indent=1))
        return
    for a in acts:
        print(f"{a['time'][:16].replace('T', ' ')}  {a['kind']:<20} {describe(a):<36} {a['id']}")
    print(f"\n{len(acts)} activities (saved to {out / 'activities.json'})", file=sys.stderr)


def pull_one(a: dict, out: Path, videos: bool, force: bool) -> None:
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    name = stem(a)
    target = raw / f"{name}.json"
    if target.exists() and not force:
        print(f"  {name}: already downloaded")
        return
    tn = a["__typename"]
    if tn in VIDEO_TYPES:
        target.write_text(json.dumps(a, indent=1))
        if not a.get("videoUrl"):
            print(f"  {name}: no video link")
        elif not videos:
            print(f"  {name}: video skipped (--no-videos)")
        else:
            dest = video_path(out, a)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_request(a["videoUrl"]))
            print(f"  {name}: {describe(a) or 'screencast'} -> {dest}")
        time.sleep(PAUSE / 2)
        return
    if tn in STROKE_TYPES:
        node = gql(SESSION, {"id": a["id"]})["node"]
        what = f"{len(node.get('strokes') or [])} shots"
    elif tn == "CoursePlayActivity":
        node = gql(COURSE, {"id": a["id"]})["node"]
        holes = ((node.get("scorecard") or {}).get("holes")) or []
        what = f"{sum(len(h.get('shots') or []) for h in holes)} shots on {len(holes)} holes"
    else:
        node = gql(GENERIC, {"id": a["id"]})["node"]
        node.update({k: a[k] for k in ("reportId", "reportLink", "subject", "type") if a.get(k)})
        what = node.get("subject") or tn
    target.write_text(json.dumps(node, indent=1))
    time.sleep(PAUSE)

    extra = ""
    link = node.get("reportLink") or a.get("reportLink")
    if link:
        report = fetch_report(link)
        (raw / f"{name}.report.json").write_text(json.dumps(report, indent=1))
        n_rep = sum(len(g.get("Strokes") or []) for g in report.get("StrokeGroups") or [])
        extra += f", report with {n_rep} shots"
        if videos:
            n = download_videos(report, out / "videos" / name)
            extra += f", {n} videos" if n else ""
        time.sleep(PAUSE)
    if videos and tn == "CoursePlayActivity":
        n = download_videos(node, out / "videos" / name)
        extra += f", {n} videos" if n else ""
    print(f"  {name}: {what}{extra}")


def cmd_pull(out: Path, ids: list[str], all_: bool, since: str | None, videos: bool, force: bool) -> None:
    acts = list_activities()
    if ids:
        wanted = set(ids)
        acts = [a for a in acts if a["id"] in wanted or guid_of(a["id"]) in wanted]
    elif since:
        acts = [a for a in acts if a["time"][:10] >= since]
    elif not all_:
        raise SystemExit("say what to pull: activity IDs, --since YYYY-MM-DD, or --all")
    print(f"pulling {len(acts)} activities into {out}/")
    for a in acts:
        pull_one(a, out, videos, force)


def cmd_report(out: Path, links: list[str], videos: bool) -> None:
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for link in links:
        report = fetch_report(link)
        rid = str(report.get("Id") or next(iter(report_params(link).values())))
        name = f"{str(report.get('Time', ''))[:10]}_report_{rid[:8]}"
        (raw / f"{name}.report.json").write_text(json.dumps(report, indent=1))
        n_rep = sum(len(g.get("Strokes") or []) for g in report.get("StrokeGroups") or [])
        n_vid = download_videos(report, out / "videos" / name) if videos else 0
        print(f"  {name}: {n_rep} shots" + (f", {n_vid} videos" if n_vid else ""))
        time.sleep(PAUSE)


# ---------------------------------------------------------------- CSV
MS_TO_MPH, M_TO_YD, M_TO_IN = 2.2369363, 1.0936133, 39.370079
SPEED = {"clubSpeed", "ballSpeed", "rollSpeed"}
DISTANCE = {"carry", "total", "carrySide", "totalSide", "curve", "side", "maxHeight", "landingHeight",
            "skidDistance", "targetDistance", "distanceFromPin", "distanceFromPinTotal", "carryActual",
            "totalActual", "carrySideActual", "totalSideActual", "curveActual"}
SMALL = {"lowPointDistance", "lowPointHeight", "lowPointSide"}
IMPACT = {"impactOffset", "impactHeight"}
LEAD = ["source", "activity", "time", "club", "ball", "hole", "shot", "measurement_id", "video"]


def camel(key: str) -> str:
    return key[:1].lower() + key[1:]


def scalars(m: dict | None) -> dict:
    return {camel(k): v for k, v in (m or {}).items()
            if not isinstance(v, (dict, list)) and camel(k) not in ("id", "time", "kind")}


def convert(row: dict, imperial: bool) -> dict:
    out = {}
    for k, v in row.items():
        num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if k in SPEED:
            out[f"{k}_mph" if imperial else f"{k}_ms"] = round(v * MS_TO_MPH, 2) if num and imperial else v
        elif k in DISTANCE:
            out[f"{k}_yd" if imperial else f"{k}_m"] = round(v * M_TO_YD, 2) if num and imperial else v
        elif k in SMALL:
            out[f"{k}_in" if imperial else f"{k}_m"] = round(v * M_TO_IN, 2) if num and imperial else v
        elif k in IMPACT:
            out[f"{k}_mm"] = round(v * 1000, 1) if num else v
        else:
            out[k] = v
    return out


def rows_from(path: Path) -> list[dict]:
    doc = json.loads(path.read_text())
    act = path.name.split(".")[0]
    rows = []
    if path.name.endswith(".report.json"):
        for g in doc.get("StrokeGroups") or []:
            for s in g.get("Strokes") or []:
                m = s.get("Measurement") or {}
                row = {"source": "report", "activity": act, "time": s.get("Time"), "club": s.get("Club"),
                       "ball": s.get("Ball"), "measurement_id": s.get("Id") or m.get("Id")}
                row.update(scalars(m))
                row.update(scalars(s.get("ImpactLocation")))
                rows.append(row)
    elif "strokes" in doc:
        for s in doc.get("strokes") or []:
            m = s.get("measurement") or {}
            row = {"source": "session", "activity": act, "time": s.get("time"), "club": s.get("club"),
                   "ball": s.get("ball"), "measurement_id": m.get("id")}
            row.update(scalars(m))
            row.update({k: v for k, v in scalars(s.get("impactLocation")).items() if v is not None})
            rows.append(row)
    elif "scorecard" in doc:
        for h in ((doc.get("scorecard") or {}).get("holes")) or []:
            for s in h.get("shots") or []:
                row = {"source": "course", "activity": act, "time": s.get("launchTime"), "club": s.get("club"),
                       "hole": h.get("holeNumber"), "shot": s.get("shotNumber"), "measurement_id": s.get("id")}
                row.update(scalars(s.get("measurement")))
                rows.append(row)
    return rows


def parse_time(value) -> dt.datetime | None:
    if not value:
        return None
    s = str(value).replace("Z", "+00:00")
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)   # Trackman sends 7-digit fractions
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def build_rows(raw: Path, imperial: bool) -> list[dict]:
    files = sorted(raw.glob("*.json"))
    order = sorted(files, key=lambda p: p.name.endswith(".report.json"))   # sessions before reports
    seen, rows = set(), []
    for p in order:
        for r in rows_from(p):
            mid = r.get("measurement_id")
            if mid and mid in seen:
                continue
            seen.add(mid)
            rows.append(r)
    # A simulator round is stored twice: as a session and as a course scorecard.
    # Keep the session row (full data) and give it the hole and shot number.
    by_time = sorted((t, r) for r in rows if r["source"] == "session" and (t := parse_time(r["time"])))
    keep = []
    for r in rows:
        t = parse_time(r["time"]) if r["source"] == "course" else None
        twin = next((s for ts, s in by_time if t and abs((ts - t).total_seconds()) <= 2), None)
        if twin is not None and twin.get("hole") is None:
            twin["hole"], twin["shot"] = r.get("hole"), r.get("shot")
            continue
        keep.append(r)
    swings = raw.parent / "videos" / "swings"
    clips = {p.stem: p for p in swings.glob("*")} if swings.is_dir() else {}
    for r in keep:
        clip = clips.get(str(r.get("measurement_id") or ""))
        if clip is not None:
            r["video"] = str(clip.relative_to(raw.parent))
    return [convert(r, imperial) for r in sorted(keep, key=lambda r: str(r.get("time") or ""))]


def cmd_csv(out: Path, imperial: bool, dest: Path | None) -> None:
    rows = build_rows(out / "raw", imperial)
    if not rows:
        raise SystemExit(f"nothing to export: run `pull` first (looked in {out / 'raw'})")
    cols = LEAD + sorted({k for r in rows for k in r} - set(LEAD))
    cols = [c for c in cols if any(r.get(c) not in (None, "") for r in rows)]   # drop all-empty columns
    dest = dest or out / "strokes.csv"
    with dest.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} shots, {len(cols)} columns -> {dest}")


def cmd_schema(out: Path) -> None:
    schema = gql(INTROSPECTION)["__schema"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "schema.json").write_text(json.dumps(schema, indent=1))
    print(f"{len(schema['types'])} types -> {out / 'schema.json'}")


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="trackman-export", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("TRACKMAN_EXPORT_DIR", "trackman-data")),
                    help="output folder (default: ./trackman-data)")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="sign in with a code you approve in the browser")
    sub.add_parser("logout", help="delete the saved login")
    sub.add_parser("whoami", help="show the signed-in player")
    p = sub.add_parser("activities", help="list every activity on your account")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("pull", help="download activities, their reports and videos")
    p.add_argument("ids", nargs="*", help="activity IDs (from `activities`)")
    p.add_argument("--all", action="store_true", help="everything on the account")
    p.add_argument("--since", help="activities on or after this date (YYYY-MM-DD)")
    p.add_argument("--no-videos", action="store_true", help="skip video downloads")
    p.add_argument("--force", action="store_true", help="re-download activities you already have")
    p = sub.add_parser("report", help="download a shared report link (no login needed)")
    p.add_argument("links", nargs="+")
    p.add_argument("--no-videos", action="store_true")
    p = sub.add_parser("csv", help="flatten everything downloaded into one CSV")
    p.add_argument("--imperial", action="store_true", help="mph, yards and inches instead of SI")
    p.add_argument("-o", "--output", type=Path)
    sub.add_parser("schema", help="dump the GraphQL schema")
    a = ap.parse_args(argv)

    if a.cmd == "login":
        login()
    elif a.cmd == "logout":
        TOKEN.unlink(missing_ok=True)
        print("signed out (token deleted)")
    elif a.cmd == "whoami":
        p = gql("query { me { profile { nickName fullName } } }")["me"]["profile"]
        print(p.get("fullName") or p.get("nickName"))
    elif a.cmd == "activities":
        cmd_activities(a.out, a.json)
    elif a.cmd == "pull":
        cmd_pull(a.out, a.ids, a.all, a.since, not a.no_videos, a.force)
    elif a.cmd == "report":
        cmd_report(a.out, a.links, not a.no_videos)
    elif a.cmd == "csv":
        cmd_csv(a.out, a.imperial, a.output)
    elif a.cmd == "schema":
        cmd_schema(a.out)


if __name__ == "__main__":
    main()
