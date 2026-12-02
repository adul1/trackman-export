import base64
import json

import trackman_export as tm

GUID = "38dd1bc7-5365-5bf7-8964-770c95c402c1"


def relay(type_name: str, guid: str) -> str:
    return base64.b64encode(f"{type_name}\nd{guid}".encode()).decode()


def test_guid_from_relay_id():
    assert tm.guid_of(relay("SimulatorSessionActivity", GUID)) == GUID


def test_report_links():
    assert tm.report_params(f"https://web-dynamic-reports.trackmangolf.com/?a={GUID}") == {"ActivityId": GUID}
    assert tm.report_params(f"https://mytrackman.com/DynamicReport?ReportId={GUID}") == {"ReportId": GUID}
    assert tm.report_params(f"https://web-dynamic-reports.trackmangolf.com/?r={GUID}") == {"ReportId": GUID}


def test_units():
    row = tm.convert({"clubSpeed": 40.0, "carry": 150.0, "impactOffset": 0.012, "lowPointDistance": 0.05,
                      "spinRate": 6000}, imperial=True)
    assert row["clubSpeed_mph"] == 89.48
    assert row["carry_yd"] == 164.04
    assert row["impactOffset_mm"] == 12.0
    assert row["lowPointDistance_in"] == 1.97
    assert row["spinRate"] == 6000
    si = tm.convert({"clubSpeed": 40.0, "carry": 150.0}, imperial=False)
    assert si == {"clubSpeed_ms": 40.0, "carry_m": 150.0}


def stroke(mid, t, speed):
    return {"time": t, "club": "Driver", "ball": "Premium",
            "impactLocation": {"impactOffset": 0.01, "impactHeight": -0.002, "dynamicLie": 1.0},
            "measurement": {"id": mid, "time": t, "kind": "Real", "clubSpeed": speed, "carry": 200.0,
                            "ballTrajectory": {"xFit": [0, 1]}}}


def test_rows_dedupe_and_course_merge(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "2026-01-01_simulator_aaaa.json").write_text(json.dumps(
        {"strokes": [stroke("m1", "2026-01-01T10:00:00.1234567+00:00", 45.0),
                     stroke("m2", "2026-01-01T10:01:00Z", 46.0)]}))
    (raw / "2026-01-01_simulator_aaaa.report.json").write_text(json.dumps(
        {"StrokeGroups": [{"Strokes": [
            {"Id": "m1", "Time": "2026-01-01T10:00:00Z", "Club": "Driver", "Measurement": {"Id": "m1", "ClubSpeed": 45.0}},
            {"Id": "m3", "Time": "2026-01-01T10:05:00Z", "Club": "7Iron",
             "Measurement": {"Id": "m3", "ClubSpeed": 35.0},
             "Videos": [{"Url": "https://example.invalid/v.mp4"}]}]}]}))
    (raw / "2026-01-01_course_play_bbbb.json").write_text(json.dumps(
        {"scorecard": {"holes": [{"holeNumber": 1, "shots": [
            {"id": "c1", "shotNumber": 1, "club": "Driver", "launchTime": "2026-01-01T10:01:01Z",
             "measurement": {"clubSpeed": 46.0}}]}]}}))

    rows = tm.build_rows(raw, imperial=False)
    assert [r["measurement_id"] for r in rows] == ["m1", "m2", "m3"]       # m1 once, course shot merged
    m2 = rows[1]
    assert (m2["hole"], m2["shot"]) == (1, 1)
    assert rows[0]["impactOffset_mm"] == 10.0
    assert "ballTrajectory" not in rows[0]


def test_swing_video_linked_to_shot(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "2026-01-01_simulator_aaaa.json").write_text(json.dumps(
        {"strokes": [stroke("m1", "2026-01-01T10:00:00Z", 45.0), stroke("m2", "2026-01-01T10:01:00Z", 46.0)]}))
    act = {"__typename": "VideoActivityType", "id": relay("VideoActivityType", GUID), "kind": "VIDEO",
           "time": "2026-01-01T10:00:02Z", "measurementId": "m1", "videoUrl": "https://x/clip.mp4?sig=1"}
    clip = tm.video_path(tmp_path, act)
    assert clip == tmp_path / "videos" / "swings" / "m1.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"")
    rows = tm.build_rows(raw, imperial=True)
    assert rows[0]["video"] == "videos/swings/m1.mp4"
    assert "video" not in rows[1]
    cast = dict(act, __typename="ScreencastActivity", kind="SCREENCAST")
    assert tm.video_path(tmp_path, cast).parent == tmp_path / "videos" / "screencasts"


def test_find_videos():
    report = {"StrokeGroups": [{"Strokes": [{"Id": "abc12345xyz", "Videos": [{"Url": "https://x/1.mp4"}]}]}]}
    card = {"holes": [{"holeNumber": 3, "shots": [{"shotNumber": 2, "videos": [{"videoUrl": "https://x/2.mp4"}]}]}]}
    assert [u for _, u in tm.find_videos(report)] == ["https://x/1.mp4"]
    assert [u for _, u in tm.find_videos(card)] == ["https://x/2.mp4"]
