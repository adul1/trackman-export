# trackman-export

Download your own Trackman golf data: every shot and every measurement, as JSON and CSV.

The Trackman Golf app has no export, and the web portal mostly shows summaries. This
signs in to your account the same way the app does and pulls everything Trackman keeps
for you:

- **Sessions** (practice, simulator, Shot Analysis, Map My Bag, Tracy, Combine): every
  shot with club data (club speed, attack angle, club path, face angle, dynamic loft,
  spin loft, low point, swing plane), ball data, impact location on the face, and the
  fitted ball and club trajectories.
- **Course play** rounds: the scorecard and every shot, hole by hole.
- **Reports**: the full data behind Shot Analysis reports and reports you email yourself
  from a bay.
- **Videos**: swing videos uploaded to your account (saved by shot, so `strokes.csv`
  links each shot to its clip), screencasts a coach or bay sends you, and any video
  attached to a report.

Single file, standard library only, Python 3.9+.

## Install

```sh
pipx install git+https://github.com/adul1/trackman-export
# or: uv tool install git+https://github.com/adul1/trackman-export
```

Or download `trackman_export.py` and run it with `python3 trackman_export.py ...`.

## Use

```sh
trackman-export login            # opens Trackman's sign-in page; approve the code it shows
trackman-export activities       # what's on your account
trackman-export pull --all       # download everything
trackman-export csv --imperial   # one row per shot -> trackman-data/strokes.csv
```

Run `pull --all` (or `pull --since 2026-12-01`) after each session. Anything you already
have is skipped; `--force` downloads it again.

Got a report link from a coach or a range? You don't need to log in for that:

```sh
trackman-export report "https://web-dynamic-reports.trackmangolf.com/?a=..."
```

## Output

```
trackman-data/
  activities.json                      every activity on the account
  raw/<date>_<kind>_<id>.json          the activity as the API returns it
  raw/<date>_<kind>_<id>.report.json   the report data, if the activity has a report
  videos/swings/<measurement id>.mp4   swing videos, matched to shots
  videos/screencasts/                  screencasts sent to you
  videos/<date>_<kind>_<id>/           videos attached to reports or rounds
  strokes.csv                          one row per shot
```

`--out DIR` (or `TRACKMAN_EXPORT_DIR`) puts it somewhere else.

### strokes.csv

One row per shot, sorted by time. A shot that appears both in a session and in its
report is listed once, and simulator rounds get their hole and shot numbers.

Units are SI by default (m/s, metres); `--imperial` switches to mph, yards and inches.
The column name carries the unit (`clubSpeed_mph`, `carry_yd`, `lowPointDistance_in`).
Impact offset and height are always in millimetres (`impactOffset_mm`: + toward the toe;
`impactHeight_mm`: + above centre). Angles are in degrees, spin in rpm. Columns that are
empty for every shot are left out.

## Notes

- **Videos.** Trackman only has video if the bay has cameras and recording was on, and
  only what was sent to your account can be downloaded. Swing videos are the plain
  camera clips. A screencast is a recording of the Performance Studio screen, so it
  keeps whatever was shown: AI Motion Analysis lines, drawings, voice-over. If you want
  the lines, send yourself a screencast from the bay.
- **Login.** You approve a code on Trackman's own sign-in page, so this tool never sees
  your password. The token is saved to `~/.config/trackman-export/token.json`, readable
  only by you, and refreshes itself. `trackman-export logout` deletes it.
  `TRACKMAN_TOKEN_FILE` changes the location.
- **Privacy.** Report data includes your name and email address. Keep `trackman-data/`
  out of public repositories (the included `.gitignore` already does).
- **Be gentle.** It makes about one request per second. Please keep it that way.
- `trackman-export schema` dumps the GraphQL schema if you want to dig further.

## Disclaimer

Unofficial. Not affiliated with or endorsed by Trackman. It uses the private APIs behind
the Trackman Golf app and web reports, which can change or break at any time, and using
them may not be in line with Trackman's terms of use. Use it for your own account only.

## Credits

The API mapping was cross-checked against [apiman](https://github.com/l3wi/apiman) (MIT).

## License

MIT
