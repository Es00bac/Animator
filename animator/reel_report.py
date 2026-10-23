"""What a run of the quality reel found, and how runs compare (docs/design.md "Quality reel").

`write` measures a data directory's reel with the studio's own checks and writes report.json and report.md:

  per shot   the sequence review's flags by kind and severity (pop, colour flicker, foot slip, size drift, off-model colours, pose off the
             guide, a drawing held while the pose moves on, frames with no drawing), the plan's acceptance criteria as measured, how well each drawing's outline follows its pose
             guide (pose agreement), how far its colours stray from the approved front sheet (design drift), what was drawn and what failed,
             and how long it took
  overall    the same added up, and the wall time

`compare` puts several runs side by side: a table, and one video with a labelled tile for each strategy.

These numbers find faults: drawings that disagree with each other, with their guide or with the approved sheet. They cannot judge acting,
appeal or timing, and a run with fewer flags is not thereby better. The person's eyes decide; the report and the table say so, in plain words.
"""

import contextlib
import json
import math
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import compose, context, faces, rig, sequence, shotplan
from .errors import StudioError

LIMITS = ("These numbers find faults: drawings that disagree with each other, with their pose guide or with the approved model sheet. "
          "They cannot judge acting, appeal or timing, and a run with fewer flags is not therefore better. The person's eyes decide: "
          "watch the reel, and the side-by-side video when there are several.")
SEVERITIES = ("high", "medium", "low")
KINDS = ("silhouette", "palette", "contact", "scale", "design", "pose", "hold", "missing")
KIND_WORDS = {"silhouette": "pop", "palette": "colour flicker", "contact": "foot slip", "scale": "size drift", "design": "off-model colours",
              "pose": "pose off the guide", "hold": "held while the pose moves on", "missing": "no drawing"}
FACE = tuple(rig.FACE_PARTS)
SEQUENCE_MEDIUM = 2     # a sequence criterion passes with no high flag and at most this many medium ones


class ReportError(StudioError):
    """A report or comparison that cannot be made, in a sentence."""


# The sequence criterion -----------------------------------------------------------------------------------------------------------------------
def body_layers(shot: dict, who=None) -> list:
    """The cel layers of a shot the pixel review reads: every character layer but the mouth and eyes, which are cut from the head drawing
    and laid on it (their own report is faces.report)."""
    return [l for l in shot.get("layers") or [] if l.get("kind") == "cel" and l.get("cast_id") and l.get("visible", True)
            and l.get("part") not in FACE and (who is None or l["cast_id"] == who["id"])]


def sequence_check(ctx, check: dict) -> dict:
    """The plan's `sequence` criterion, measured: the sequence review (animator/sequence.py) of the drawn frames of the shot's
    characters passes when it finds no high flag and at most SEQUENCE_MEDIUM medium ones, and cannot say while frames are undrawn."""
    who = None
    if check.get("who"):
        who, why = ctx.find(check["who"])
        if who is None:
            return {"status": "unknown", "why": why}
    layers = body_layers(ctx.shot, who)
    if not layers:
        return {"status": "unknown", "why": "There is no character drawing layer to review yet."}
    a, b = ctx.span(check)
    if a is None:
        return {"status": "unknown", "why": "The frames asked for are outside the shot."}
    states = ctx.states()
    empty = sorted({f for l in layers for f, s in enumerate((states.get(l["id"]) or {}).get("states") or []) if a <= f <= b and s == "empty"})
    if empty:
        return {"status": "unknown", "why": f"{len(empty)} frames have no drawing yet, so the drawn sequence cannot be judged "
                                            f"(first: frame {empty[0]}).", "at": empty[0]}
    flags = []
    for layer in layers:
        flags += [f for f in sequence.review(ctx.store, ctx.shot, layer["id"], a, b)["flags"] if f["kind"] != "missing"]
    counts = {s: sum(1 for f in flags if f["severity"] == s) for s in SEVERITIES}
    worst = sorted(flags, key=lambda f: (SEVERITIES.index(f["severity"]), -f["score"]))
    if counts["high"] or counts["medium"] > SEQUENCE_MEDIUM:
        top = worst[0]
        return {"status": "fail", "at": top["frame"], "why": f"The sequence review found {counts['high']} high and {counts['medium']} medium "
                f"flags in frames {a} to {b}: {top['text']}"}
    return {"status": "pass", "why": f"The sequence review of frames {a} to {b} found no high flag, {counts['medium']} medium and "
                                     f"{counts['low']} low."}


@contextlib.contextmanager
def checks_registered():
    """While active, this process measures the plan's `sequence` criterion; afterwards the check is as it was (a plain studio reads it as
    'not available yet', and nothing a test or a command did here leaks into the next one)."""
    before = shotplan.CHECKS.get("sequence")
    shotplan.register_check("sequence", sequence_check)
    try:
        yield
    finally:
        if before is None:
            shotplan.CHECKS.pop("sequence", None)
        else:
            shotplan.CHECKS["sequence"] = before


# Measuring ------------------------------------------------------------------------------------------------------------------------------------
def _median(xs):
    return round(statistics.median(xs), 3) if xs else None


def _flag_counts(flags: list) -> dict:
    by_kind = {k: {s: 0 for s in SEVERITIES} for k in KINDS}
    for f in flags:
        by_kind.setdefault(f["kind"], {s: 0 for s in SEVERITIES})[f["severity"]] += 1
    total = {s: sum(v[s] for v in by_kind.values()) for s in SEVERITIES}
    return {"by_kind": {k: v for k, v in by_kind.items() if any(v.values())}, "total": total}


def _job_times(job: dict):
    """(first start, decided) timestamps of a job from its events, and the machine's seconds on its last attempt."""
    ev = job.get("events") or []
    started = next((e["ts"] for e in ev if e.get("status") == "running"), None)
    decided = next((e["ts"] for e in reversed(ev) if e.get("status") in ("approved", "failed", "rejected", "cancelled")), None)
    review = next((e["ts"] for e in reversed(ev) if e.get("status") == "review"), None)
    last = next((e["ts"] for e in reversed([e for e in ev if e.get("status") == "running" and (review is None or e["ts"] <= review)])), None)
    return started, decided, (review - last) if review and last else None


def _jobs(studio, shot_id: str) -> dict:
    jobs = [j for j in studio.store.list("jobs", shot_id=shot_id) if j["type"] in ("key", "inbetween")]
    status = {}
    for j in jobs:
        status[j["status"]] = status.get(j["status"], 0) + 1
    starts = [t[0] for t in map(_job_times, jobs) if t[0]]
    ends = [t[1] for t in map(_job_times, jobs) if t[1]]
    machine = [t[2] for t in map(_job_times, jobs) if t[2]]
    images = [len((j.get("frozen") or {}).get("images") or []) for j in jobs if j.get("frozen")]
    strategies = sorted({(j.get("frozen") or {}).get("context") or "?" for j in jobs if j.get("frozen")})
    return {"status": status, "approved": status.get("approved", 0), "failed": status.get("failed", 0),
            "retried": sum(int(j.get("auto_retries") or 0) + max(0, int(j.get("attempt") or 1) - 1) for j in jobs),
            "wall_s": round(max(ends) - min(starts), 1) if starts and ends else 0.0, "machine_s": _median(machine),
            "images": {"mean": round(statistics.mean(images), 1) if images else None, "min": min(images) if images else None,
                       "max": max(images) if images else None}, "context": strategies}


def _design(store, shot: dict, layer: dict) -> list:
    """How far the colours of each approved drawing of a layer are from the approved front sheet (sequence.compare's shift, delta E)."""
    sheet, _blob = sequence._sheet_palette(store, shot, layer)
    if not sheet:
        return []
    out = []
    for blob in sorted({d["blob"] for d in store.list("drawings", shot_id=shot["id"], layer_id=layer["id"]) if d.get("blob")}):
        img = compose._blob_image(store, blob)
        p = sequence.palette(img) if img is not None else None
        if p:
            out.append(sequence.compare(p, sheet)["shift"])
    return out


def measure_shot(studio, shot_id: str, meta: dict) -> dict:
    shot = studio.shot(shot_id)
    docs = studio.drawings(shot_id)
    drawn = [d for d in docs if d.get("blob")]
    layers = body_layers(shot)
    flags, overlaps, drifts = [], [], []
    for layer in layers:
        res = sequence.review(studio.store, shot, layer["id"], 0, int(shot["duration"]) - 1)
        flags += [{**f, "layer_name": layer["name"]} for f in res["flags"]]
        for info in (res["layers"][0].get("drawings") or {}).values():
            if info.get("overlap") is not None:
                overlaps.append(info["overlap"])
        drifts += _design(studio.store, shot, layer)
    face = {}
    for layer in shot.get("layers") or []:
        if layer.get("kind") == "cel" and layer.get("part") in FACE:
            member = next(m for m in shot["cast"] if m["id"] == layer["cast_id"])
            face[layer["part"]] = faces.report(studio.store, shot, layer, member)
    acceptance = studio.acceptance(shot_id)
    counts = _flag_counts(flags)
    items = sorted(flags, key=lambda f: (SEVERITIES.index(f["severity"]), -f["score"]))
    return {
        "key": meta["key"], "number": meta["number"], "name": shot["name"], "hard": meta["hard"], "frames": int(shot["duration"]),
        "drawings": {"approved": len([d for d in drawn if d.get("origin") != "reuse"]), "reused": len([d for d in drawn if d.get("origin") == "reuse"]),
                     "planned": len(docs), "undrawn": len(docs) - len(drawn)},
        "jobs": _jobs(studio, shot_id),
        "sequence": {"flags": counts["total"], "by_kind": counts["by_kind"], "layers": [l["name"] for l in layers],
                     "items": [{"kind": f["kind"], "severity": f["severity"], "frames": f["frames"], "layer": f["layer_name"], "text": f["text"]}
                               for f in items[:12]]},
        "acceptance": {"done": acceptance["done"], "summary": acceptance["summary"], "counts": acceptance["counts"],
                       "criteria": [{k: c.get(k) for k in ("text", "kind", "status", "why")} for c in acceptance["criteria"]]},
        "pose": {"drawings": len(overlaps), "median": _median(overlaps), "lowest": round(min(overlaps), 3) if overlaps else None,
                 "flagged": sum(1 for f in flags if f["kind"] == "pose")},
        "design": {"drawings": len(drifts), "mean": round(statistics.mean(drifts), 1) if drifts else None,
                   "max": round(max(drifts), 1) if drifts else None, "flagged": sum(1 for f in flags if f["kind"] == "design")},
        "faces": face,
    }


def _library(studio, project: dict) -> dict:
    out = {}
    for role, aid in (project["reel"].get("roles") or {}).items():
        a = studio.store.get("assets", aid)
        if a:
            views = a.get("views") or {}
            out[role] = {"name": a["name"], "approved": sum(1 for v in views.values() if v.get("approved")), "of": len(views)}
    return out


def _all_jobs(studio, project: dict) -> dict:
    """Every job the reel made (reference sheets, backgrounds, cut-outs, takes and drawings): {type: {status: n}}, and how many failed and
    were asked for again."""
    shots, assets = set(project["reel"]["shots"].values()), set(project["reel"]["roles"].values())
    by_type, failed, again = {}, 0, 0
    for j in studio.store.rows("jobs", ["type", "status", "shot_id", "asset_id", "auto_retries", "attempt"]):
        if j["shot_id"] not in shots and j["asset_id"] not in assets:
            continue
        slot = by_type.setdefault(j["type"], {})
        slot[j["status"]] = slot.get(j["status"], 0) + 1
        failed += j["status"] == "failed"
        again += int(j.get("auto_retries") or 0) + max(0, int(j.get("attempt") or 1) - 1)
    return {"by_type": by_type, "failed": failed, "retried": again}


def measure(studio, info: dict | None = None) -> dict:
    """The report of the reel a studio holds, as a dict (what report.json says)."""
    from . import reel

    project = reel.find(studio)
    if project is None:
        raise ReportError("this data directory holds no reel: build one first (reel build --data DIR)")
    info = dict(info or {})
    strat = context.of(project)
    with checks_registered():
        shots = [measure_shot(studio, doc["id"], meta) for doc, meta in reel.shots_of(studio, project)]
    jobs = _all_jobs(studio, project)
    flags = {s: sum(sh["sequence"]["flags"][s] for sh in shots) for s in SEVERITIES}
    by_kind = {}
    for sh in shots:
        for kind, c in sh["sequence"]["by_kind"].items():
            slot = by_kind.setdefault(kind, {s: 0 for s in SEVERITIES})
            for s in SEVERITIES:
                slot[s] += c[s]
    crit = {k: sum(sh["acceptance"]["counts"][k] for sh in shots) for k in ("pass", "fail", "unknown", "open")}
    overlaps = [sh["pose"]["median"] for sh in shots if sh["pose"]["median"] is not None]
    drifts = [sh["design"]["mean"] for sh in shots if sh["design"]["mean"] is not None]
    imgs = [sh["jobs"]["images"]["mean"] for sh in shots if sh["jobs"]["images"]["mean"] is not None]
    wall = (info.get("finished", 0) - info.get("started", 0)) if info.get("started") else None
    starts = [j["wall_s"] for sh in shots for j in [sh["jobs"]] if j["wall_s"]]
    return {
        "reel": 1, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "limits": LIMITS,
        "strategy": strat.describe(),
        "build": {"fingerprint": project["reel"].get("fingerprint"), "bundle": project["reel"].get("bundle"), "shots": list(project["reel"]["shots"])},
        "run": {k: info.get(k) for k in ("started", "finished", "workers", "remote", "why", "retries", "video", "shots")} | {
            "wall_s": round(wall, 1) if wall else (round(sum(starts), 1) if starts else None)},
        "library": _library(studio, project),
        "totals": {
            "drawings": {"approved": sum(s["drawings"]["approved"] for s in shots), "reused": sum(s["drawings"]["reused"] for s in shots),
                         "planned": sum(s["drawings"]["planned"] for s in shots), "undrawn": sum(s["drawings"]["undrawn"] for s in shots)},
            "failed": jobs["failed"], "retried": jobs["retried"], "jobs": jobs["by_type"],
            "flags": flags, "by_kind": by_kind, "criteria": crit, "shots_done": sum(1 for s in shots if s["acceptance"]["done"]),
            "pose_median": _median(overlaps), "design_mean": round(statistics.mean(drifts), 1) if drifts else None,
            "images_per_drawing": round(statistics.mean(imgs), 1) if imgs else None},
        "shots": shots,
    }


# Writing ------------------------------------------------------------------------------------------------------------------------------------
def _dur(seconds) -> str:
    if not seconds:
        return "-"
    seconds = int(round(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def _fl(c: dict) -> str:
    return f"{c['high']} / {c['medium']} / {c['low']}"


def markdown(r: dict) -> str:
    """report.md: what was run, the totals, a row per shot, then each shot in words."""
    s, t = r["strategy"], r["totals"]
    lines = [f"# Quality reel: {s['name']}", "", f"**Strategy {s['name']}.** {s['summary']}", ""]
    run = r["run"]
    when = f"{run['workers']} local workers" + (f" and remote {run['remote']}" if run.get("remote") else "") if run.get("workers") is not None else ""
    lines += [f"Run: {when + ', ' if when else ''}wall time {_dur(run.get('wall_s'))}, {run.get('why') or 'report'}. "
              f"Build {r['build']['fingerprint']}" + (f", bundle {r['build']['bundle']}" if r["build"].get("bundle") else ", no bundle (designs drawn in this run)") + ".", "",
              f"> **Read this first.** {r['limits']}", ""]
    lines += ["## Totals", "",
              "| drawings made | never drawn | shown again | failed pictures | asked again | flags high / medium / low | acceptance pass / fail / cannot tell / yours | shots done | pose agreement | design drift | pictures given per drawing |",
              "|---|---|---|---|---|---|---|---|---|---|---|",
              f"| {t['drawings']['approved']} | {t['drawings']['undrawn']} | {t['drawings']['reused']} | {t['failed']} | {t['retried']} | {_fl(t['flags'])} | "
              f"{t['criteria']['pass']} / {t['criteria']['fail']} / {t['criteria']['unknown']} / {t['criteria']['open']} | "
              f"{t['shots_done']} of {len(r['shots'])} | {t['pose_median'] if t['pose_median'] is not None else '-'} | "
              f"{t['design_mean'] if t['design_mean'] is not None else '-'} | {t['images_per_drawing'] if t['images_per_drawing'] is not None else '-'} |", ""]
    lines += ["Pose agreement is how much a drawing's outline overlaps its pose guide's (1 is perfect; the median drawing of a shot, and here "
              "the median of the shots). Design drift is how far the colours of a drawing are from the approved front sheet (delta E, averaged "
              "over a shot's drawings, and here over the shots: 2 is a just noticeable difference, 12 is plainly another colour).", ""]
    lines += ["## By shot", "",
              "| shot | the hard case | drawings | failed | wall time | flags H / M / L | acceptance P / F / ? / yours | pose | drift |", "|---|---|---|---|---|---|---|---|---|"]
    for sh in r["shots"]:
        c = sh["acceptance"]["counts"]
        d = sh["drawings"]
        lines.append(f"| {sh['number']} {sh['name']} | {sh['hard']} | {d['approved']}" + (f" (+{d['reused']} shown again)" if d["reused"] else "")
                     + (f", {d['undrawn']} never drawn" if d["undrawn"] else "") + " | "
                     f"{sh['jobs']['failed']} | {_dur(sh['jobs']['wall_s'])} | {_fl(sh['sequence']['flags'])} | "
                     f"{c['pass']} / {c['fail']} / {c['unknown']} / {c['open']} | {sh['pose']['median'] if sh['pose']['median'] is not None else '-'} | "
                     f"{sh['design']['mean'] if sh['design']['mean'] is not None else '-'} |")
    lines += ["", "## Flags by kind, all shots", ""]
    if t["by_kind"]:
        lines += ["| kind | high | medium | low |", "|---|---|---|---|"]
        lines += [f"| {KIND_WORDS.get(k, k)} | {c['high']} | {c['medium']} | {c['low']} |" for k, c in t["by_kind"].items()]
    else:
        lines.append("Nothing was flagged. That means only that these checks found nothing: look at the reel.")
    for sh in r["shots"]:
        lines += ["", f"## {sh['number']} · {sh['name']}", "", f"The hard case: {sh['hard']}. {sh['acceptance']['summary']}", ""]
        for c in sh["acceptance"]["criteria"]:
            mark = {"pass": "pass", "fail": "FAIL", "unknown": "cannot tell", "open": "yours to judge"}.get(c["status"], c["status"])
            lines.append(f"- {c['text']}: **{mark}**. {c['why']}")
        if sh["sequence"]["items"]:
            lines += ["", "What the sequence review flagged:", ""]
            lines += [f"- {f['severity']} · {KIND_WORDS.get(f['kind'], f['kind'])} · frames {f['frames'][0]}-{f['frames'][1]} · {f['text']}"
                      for f in sh["sequence"]["items"]]
        if sh["faces"]:
            lines += ["", "Face cels: " + "; ".join(f"{p}: {v['drawings']} drawings ({v['pictures']} pictures) for {v['frames']} frames, "
                                                      f"{v['missing_frames']} with none, {v['wrong_frames']} showing the wrong shape" for p, v in sh["faces"].items())]
    lines += ["", "---", "", r["limits"], ""]
    return "\n".join(lines)


def write(studio, data, info: dict, log=print) -> dict:
    """Measure the reel in `data` and write report.json and report.md beside it; returns the report."""
    data = Path(data)
    r = measure(studio, info)
    (data / "report.json").write_text(json.dumps(r, indent=1, sort_keys=False), encoding="utf-8")
    (data / "report.md").write_text(markdown(r), encoding="utf-8")
    t = r["totals"]
    log(f"Report: {t['drawings']['approved']} drawings made, {t['failed']} failed, flags {_fl(t['flags'])} (high / medium / low), "
        f"{t['shots_done']} of {len(r['shots'])} shots done; {data / 'report.md'}")
    log("  " + r["limits"])
    return r


# Comparing ------------------------------------------------------------------------------------------------------------------------------------
def load(path) -> dict:
    path = Path(path).expanduser()
    try:
        r = json.loads((path / "report.json").read_text(encoding="utf-8"))
    except OSError:
        raise ReportError(f"{path} has no report.json: run the reel there first (reel run) or write it (reel report --data {path})") from None
    except ValueError as e:
        raise ReportError(f"{path}/report.json is not readable ({e})") from None
    r["_dir"] = str(path)
    return r


def table(reports: list) -> dict:
    """The comparison as data: a row per run with its totals and a per-shot grid of flags. Warns when the runs did not start alike."""
    rows, warnings = [], []
    first = reports[0]
    for r in reports:
        t = r["totals"]
        rows.append({"strategy": r["strategy"]["name"], "dir": r["_dir"], "drawings": t["drawings"]["approved"],
                     "undrawn": t["drawings"].get("undrawn", 0), "failed": t["failed"],
                     "retried": t["retried"], "wall_s": r["run"].get("wall_s"), "flags": t["flags"], "criteria": t["criteria"],
                     "shots_done": t["shots_done"], "pose_median": t["pose_median"], "design_mean": t["design_mean"],
                     "images_per_drawing": t["images_per_drawing"],
                     "shots": {sh["key"]: {"flags": sh["sequence"]["flags"], "pass": sh["acceptance"]["counts"]["pass"],
                                           "of": sum(sh["acceptance"]["counts"].values()), "pose": sh["pose"]["median"], "drift": sh["design"]["mean"],
                                           "drawings": sh["drawings"]["approved"], "failed": sh["jobs"]["failed"]} for sh in r["shots"]}})
        if r["build"]["fingerprint"] != first["build"]["fingerprint"] or r["build"].get("bundle") != first["build"].get("bundle"):
            warnings.append(f"{r['strategy']['name']} ({r['_dir']}) did not start from the same build or bundle as {first['strategy']['name']}: "
                            "what differs may not be the strategy.")
        if [s["key"] for s in r["shots"]] != [s["key"] for s in first["shots"]]:
            warnings.append(f"{r['strategy']['name']} has other shots than {first['strategy']['name']}: compare like with like.")
    names = [r["strategy"]["name"] for r in reports]
    for name in {n for n in names if names.count(n) > 1}:
        warnings.append(f"the strategy {name} appears more than once: the tiles are labelled with the folder as well.")
    return {"limits": LIMITS, "warnings": warnings, "rows": rows, "shots": [(s["key"], s["number"], s["name"]) for s in first["shots"]]}


def table_markdown(tb: dict) -> str:
    lines = ["# Quality reel: strategies side by side", "", f"> **Read this first.** {tb['limits']}", ""]
    if tb["warnings"]:
        lines += [f"- Warning: {w}" for w in tb["warnings"]] + [""]
    lines += ["| strategy | drawings | never drawn | failed pictures | wall time | flags H / M / L | acceptance P / F / ? / yours | shots done | pose agreement | design drift | pictures per drawing |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in tb["rows"]:
        c = r["criteria"]
        lines.append(f"| {r['strategy']} | {r['drawings']} | {r['undrawn']} | {r['failed']} | {_dur(r['wall_s'])} | {_fl(r['flags'])} | "
                     f"{c['pass']} / {c['fail']} / {c['unknown']} / {c['open']} | {r['shots_done']} | "
                     f"{r['pose_median'] if r['pose_median'] is not None else '-'} | {r['design_mean'] if r['design_mean'] is not None else '-'} | "
                     f"{r['images_per_drawing'] if r['images_per_drawing'] is not None else '-'} |")
    lines += ["", "## Flags by shot (high / medium / low), and criteria passing", ""]
    head = "| shot | " + " | ".join(r["strategy"] for r in tb["rows"]) + " |"
    lines += [head, "|---|" + "---|" * len(tb["rows"])]
    for key, number, name in tb["shots"]:
        cells = []
        for r in tb["rows"]:
            s = r["shots"].get(key)
            cells.append("-" if s is None else f"{_fl(s['flags'])} · {s['pass']} of {s['of']} pass")
        lines.append(f"| {number} {name} | " + " | ".join(cells) + " |")
    lines += ["", "## Pose agreement and design drift by shot", "", head, "|---|" + "---|" * len(tb["rows"])]
    for key, number, name in tb["shots"]:
        cells = []
        for r in tb["rows"]:
            s = r["shots"].get(key)
            cells.append("-" if s is None else f"pose {s['pose'] if s['pose'] is not None else '-'} · drift {s['drift'] if s['drift'] is not None else '-'}")
        lines.append(f"| {number} {name} | " + " | ".join(cells) + " |")
    lines += ["", "---", "", tb["limits"], ""]
    return "\n".join(lines)


def _font(size: int):
    try:
        return ImageFont.load_default(size)
    except TypeError:   # Pillow without FreeType
        return ImageFont.load_default()


def _caption(text: str, width: int, height: int, fg=(255, 255, 255), bg=(24, 24, 28)) -> Image.Image:
    img = Image.new("RGB", (width, height), bg)
    d = ImageDraw.Draw(img)
    font = _font(max(12, int(height * 0.55)))
    w = d.textlength(text, font=font)
    while w > width - 16 and font.size > 9:
        font = _font(font.size - 1)
        w = d.textlength(text, font=font)
    d.text(((width - w) / 2, (height - font.size) / 2 - 1), text, fill=fg, font=font)
    return img


def grid(n: int) -> tuple:
    """(columns, rows) of the tiles for n runs."""
    cols = 1 if n == 1 else 2 if n in (2, 4) else 3
    return cols, math.ceil(n / cols)


def video(reports: list, out: Path, log=print) -> Path | None:
    """One mp4 with a tile for each run, labelled with its strategy, and a caption that names the shot on screen. The runs' own reel.mp4
    play together (they are the same length when they have the same shots); the first run's sound is kept."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ReportError("ffmpeg was not found; install it to make the side-by-side video")
    clips = []
    for r in reports:
        clip = Path(r["_dir"]) / (r["run"].get("video") or "reel.mp4")
        if not clip.exists():
            log(f"  no video for {r['strategy']['name']} ({clip}): left out of the side-by-side")
            continue
        clips.append((r, clip))
    if not clips:
        return None
    n = len(clips)
    cols, rows = grid(n)
    tw = 640 if n <= 2 else 512 if n <= 4 else 426
    th = round(tw * 9 / 16 / 2) * 2
    bar = 34
    names = [r["strategy"]["name"] for r, _ in clips]
    work = Path(tempfile.mkdtemp(prefix="reel-compare-"))
    try:
        inputs, chains = [], []
        for _r, clip in clips:
            inputs += ["-i", str(clip)]
        for i, (r, _clip) in enumerate(clips):   # a labelled bar above each tile
            label = names[i] if names.count(names[i]) == 1 else f"{names[i]} · {Path(r['_dir']).name}"
            _caption(label, tw, bar).save(work / f"label{i}.png")
            inputs += ["-i", str(work / f"label{i}.png")]
        for i in range(n):
            chains.append(f"[{i}:v]fps=24,scale={tw}:{th}:force_original_aspect_ratio=decrease,"
                          f"pad={tw}:{th + bar}:(ow-iw)/2:{bar}+(oh-{bar}-ih)/2:color=0x181a1c,setsar=1[v{i}]")
            chains.append(f"[v{i}][{n + i}:v]overlay=0:0[t{i}]")
        positions = "|".join(f"{(i % cols) * tw}_{(i // cols) * (th + bar)}" for i in range(n))
        total_w, total_h = cols * tw, rows * (th + bar)
        chains.append("".join(f"[t{i}]" for i in range(n)) + (f"xstack=inputs={n}:layout={positions}:fill=0x101214[grid]" if n > 1 else "null[grid]"))
        chains.append(f"[grid]pad={total_w}:{total_h + bar}:0:0:color=0x181a1c[base]")
        # a caption under the grid that names the shot on screen (the reels have the same shots in the same order, so the same times)
        last, at = "base", 0.0
        for k, sh in enumerate(reports[0]["shots"]):
            _caption(f"{sh['number']}  {sh['name']}  ·  {sh['hard']}", total_w, bar).save(work / f"shot{k}.png")
            inputs += ["-loop", "1", "-i", str(work / f"shot{k}.png")]
            seconds = sh["frames"] / 24.0
            chains.append(f"[{2 * n + k}:v]format=rgb24,setsar=1[c{k}]")
            chains.append(f"[{last}][c{k}]overlay=0:{total_h}:shortest=1:enable='between(t,{at:.3f},{at + seconds - 0.001:.3f})'[o{k}]")
            last, at = f"o{k}", at + seconds
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".part")
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(chains), "-map", f"[{last}]", "-map", "0:a?",
               "-t", f"{at:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
               "-shortest", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise ReportError(f"ffmpeg could not make the side-by-side video: {(done.stderr or '').strip()[-400:]}")
        tmp.replace(out)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def compare(dirs: list, out=None, log=print) -> dict:
    """Write compare.mp4, compare.md and compare.json for the runs in `dirs` (each with a report.json), in `out`."""
    if not dirs:
        raise ReportError("name at least one run directory to compare")
    reports = [load(d) for d in dirs]
    out = Path(out).expanduser() if out else Path(dirs[0]).expanduser().resolve().parent / "compare"
    out.mkdir(parents=True, exist_ok=True)
    tb = table(reports)
    (out / "compare.json").write_text(json.dumps(tb, indent=1), encoding="utf-8")
    (out / "compare.md").write_text(table_markdown(tb), encoding="utf-8")
    for w in tb["warnings"]:
        log(f"warning: {w}")
    made = video(reports, out / "compare.mp4", log)
    log(f"Compared {len(reports)} runs: {out / 'compare.md'}" + (f" and {made}" if made else " (no video: none of them has a reel.mp4)"))
    log("  " + LIMITS)
    return {"out": str(out), "video": str(made) if made else None, "table": tb}
