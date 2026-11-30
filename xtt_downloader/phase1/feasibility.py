"""Phase 1 feasibility test harness.

Runs real network downloads using yt-dlp / gallery-dl, then verifies every
saved file independently (ffprobe for video, full Pillow decode for images),
records size / resolution / sha256, and writes a JSON result per run.

Usage:  python phase1/feasibility.py <run_label> [case ...]
Nothing here fakes a result: a case passes only if files exist on disk and
pass the integrity checks.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
VENV_BIN = Path(sys.executable).parent
YTDLP = str(VENV_BIN / "yt-dlp")
GDL = str(VENV_BIN / "gallery-dl")

VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_video(p):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height",
         "-of", "json", str(p)], capture_output=True, text=True)
    if r.returncode != 0:
        return {"ok": False, "error": r.stderr.strip()[:300]}
    j = json.loads(r.stdout)
    v = [s for s in j.get("streams", []) if s.get("codec_type") == "video"]
    a = [s for s in j.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float(j.get("format", {}).get("duration") or 0)
    # Decode-check the whole file: catches truncated downloads.
    d = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-f", "null", "-"],
                       capture_output=True, text=True)
    decode_errors = d.stderr.strip()
    ok = bool(v) and dur > 0 and d.returncode == 0 and not decode_errors
    return {"ok": ok, "duration": round(dur, 3),
            "video_codec": v[0].get("codec_name") if v else None,
            "width": v[0].get("width") if v else None,
            "height": v[0].get("height") if v else None,
            "has_audio": bool(a),
            "decode_errors": decode_errors[:300] or None}


def verify_image(p):
    try:
        with Image.open(p) as im:
            fmt, size = im.format, im.size
            im.load()  # full decode, fails on truncation
        return {"ok": size[0] > 0 and size[1] > 0, "format": fmt,
                "width": size[0], "height": size[1]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": repr(e)[:300]}


def inventory(dirpath):
    files = []
    for p in sorted(Path(dirpath).rglob("*")):
        if not p.is_file() or p.suffix.lower() in {".json", ".part", ".txt", ".ytdl"}:
            continue
        ext = p.suffix.lower()
        kind = "video" if ext in VIDEO_EXT else "image" if ext in IMAGE_EXT else "other"
        chk = verify_video(p) if kind == "video" else verify_image(p) if kind == "image" else {"ok": False}
        files.append({"path": str(p.relative_to(ROOT)), "kind": kind,
                      "bytes": p.stat().st_size, "sha256": sha256(p), "check": chk})
    return files


def run(cmd, timeout=600):
    t = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return {"cmd": " ".join(cmd), "rc": r.returncode, "secs": round(time.time() - t, 1),
            "stderr_tail": r.stderr.strip().splitlines()[-6:],
            "stdout": r.stdout}


# ---------------------------------------------------------------- cases
def ytdlp_dl(url, out):
    return run([YTDLP, "--no-warnings", "--no-progress", "-f", "bv*+ba/b",
                "--merge-output-format", "mp4", "-o", f"{out}/%(id)s.%(ext)s",
                "--print", "after_move:%(format_id)s|%(width)sx%(height)s|%(filepath)s", url])


def gdl_dl(url, out, extra=()):
    return run([GDL, "--no-part", "-D", out, *extra, url])


def expect(files, n_video=None, n_image=None, min_total=None):
    v = [f for f in files if f["kind"] == "video"]
    i = [f for f in files if f["kind"] == "image"]
    problems = []
    if any(not f["check"]["ok"] for f in files):
        problems.append("integrity check failed: " +
                        ", ".join(f["path"] for f in files if not f["check"]["ok"]))
    if n_video is not None and len(v) != n_video:
        problems.append(f"expected {n_video} video(s), got {len(v)}")
    if n_image is not None and len(i) != n_image:
        problems.append(f"expected {n_image} image(s), got {len(i)}")
    if min_total is not None and len(files) < min_total:
        problems.append(f"expected >= {min_total} files, got {len(files)}")
    if not files:
        problems.append("no files saved")
    return problems


CASES = {}


def case(fn):
    CASES[fn.__name__] = fn
    return fn


@case
def x_video_single(out):
    r = ytdlp_dl("https://x.com/historyinmemes/status/1790637656616943991", out)
    f = inventory(out)
    return r, f, expect(f, n_video=1, n_image=0)


@case
def x_video_single_gdl(out):
    # second tool path for the same capability (cross-check / fallback)
    r = gdl_dl("https://x.com/SpaceX/status/1732824684683784516", out)
    f = inventory(out)
    return r, f, expect(f, n_video=1, n_image=0)


@case
def x_image_single(out):
    r = gdl_dl("https://x.com/TheEllenShow/status/440322224407314432", out)
    f = inventory(out)
    return r, f, expect(f, n_video=0, n_image=1)


@case
def x_multi_image_4(out):
    r = gdl_dl("https://x.com/SpaceX/status/1928826217853235394", out)
    f = inventory(out)
    return r, f, expect(f, n_video=0, n_image=4)


@case
def x_multi_image_3(out):
    r = gdl_dl("https://x.com/SpaceX/status/2053173499984818195", out)
    f = inventory(out)
    return r, f, expect(f, n_video=0, n_image=3)


@case
def x_batch_mixed(out):
    urls = ["https://x.com/SpaceX/status/1737864804956844168",   # 4 images
            "https://x.com/NASA/status/1926003477777457278",     # video
            "https://x.com/NASAMars/status/2036891140109328423", # image
            "https://x.com/BarackObama/status/266031293945503744"]  # image
    r = run([GDL, "--no-part", "-D", out, *urls])
    f = inventory(out)
    return r, f, expect(f, n_video=1, n_image=6)


@case
def x_profile_anonymous(out):
    r = run([GDL, "-s", "--range", "1-5", "https://x.com/NASA/media"], timeout=120)
    ok = "AuthRequired" not in (r["stdout"] + "\n".join(r["stderr_tail"])) and r["rc"] == 0
    return r, [], [] if ok else ["profile timeline requires login (AuthRequired)"]


@case
def x_gif(out):
    # NASA "Hello from Mars" post: media type animated_gif (served as silent MP4)
    r = gdl_dl("https://x.com/NASA/status/1926003477777457278", out)
    f = inventory(out)
    probs = expect(f, n_video=1, n_image=0)
    if f and f[0]["check"].get("has_audio"):
        probs.append("GIF unexpectedly has audio")
    return r, f, probs


@case
def tt_video_single(out):
    r = ytdlp_dl("https://www.tiktok.com/@hankgreen1/video/7047596209028074758", out)
    f = inventory(out)
    return r, f, expect(f, n_video=1, n_image=0)


@case
def tt_video_single_2(out):
    r = ytdlp_dl("https://www.tiktok.com/@nasa/video/7710449624397450509", out)
    f = inventory(out)
    return r, f, expect(f, n_video=1, n_image=0)


@case
def tt_photo_carousel_7(out):
    r = gdl_dl("https://www.tiktok.com/@tiktok/photo/7704774145829063967", out,
               ("-o", "audio=false"))
    f = inventory(out)
    return r, f, expect(f, n_video=0, min_total=2)


@case
def tt_photo_carousel_b(out):
    r = gdl_dl("https://www.tiktok.com/@tiktok/photo/7666214645006421278", out,
               ("-o", "audio=false"))
    f = inventory(out)
    return r, f, expect(f, n_video=0, min_total=2)


@case
def tt_profile_paging(out):
    # flat listing only: does pagination go past the first page, no duplicates?
    # "unlimited" mode: list the whole profile and compare with the post
    # count the profile page itself reports.
    import re
    import requests
    page = requests.get("https://www.tiktok.com/@nasa", timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"}).text
    m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', page, re.S)
    expected = json.loads(m.group(1))["__DEFAULT_SCOPE__"]["webapp.user-detail"]["userInfo"]["stats"]["videoCount"]
    r = run([YTDLP, "--flat-playlist", "--print", "id",
             "--no-warnings", "https://www.tiktok.com/@nasa"], timeout=600)
    ids = [l for l in r["stdout"].split() if l.isdigit()]
    (Path(out) / "ids.txt").write_text("\n".join(ids))
    probs = []
    r["profile_videoCount"] = expected
    if len(set(ids)) != expected:
        probs.append(f"profile reports {expected} posts, listing returned {len(set(ids))} unique")
    if len(set(ids)) != len(ids):
        probs.append(f"duplicates in listing: {len(ids) - len(set(ids))}")
    r["stdout"] = f"{len(ids)} ids, {len(set(ids))} unique"
    return r, [], probs


@case
def tt_batch_profile(out):
    r = run([YTDLP, "--no-warnings", "--no-progress", "-f", "bv*+ba/b",
             "--playlist-end", "5", "-o", f"{out}/%(id)s.%(ext)s",
             "https://www.tiktok.com/@nasa"], timeout=900)
    f = inventory(out)
    return r, f, expect(f, n_video=5)


def main():
    label = sys.argv[1]
    names = sys.argv[2:] or list(CASES)
    results = []
    for name in names:
        out = ROOT / "out" / label / name
        out.mkdir(parents=True, exist_ok=True)
        t = time.time()
        try:
            r, files, problems = CASES[name](str(out))
        except Exception as e:  # noqa: BLE001
            r, files, problems = {"exception": repr(e)}, [], [f"exception: {e!r}"]
        # A non-zero tool exit or a leftover intermediate piece (".f<format>.")
        # means the download did not finish cleanly, whatever files exist.
        if files and r.get("rc", 0) != 0:
            problems.append(f"tool exited with code {r['rc']}: {r.get('stderr_tail', [''])[-1][:200]}")
        leftovers = [f["path"] for f in files if re.search(r"\.f[\w-]+\.\w+$", f["path"])]
        if leftovers:
            problems.append("unmerged intermediate file(s): " + ", ".join(leftovers))
        r.pop("stdout", None) if len(r.get("stdout", "")) > 2000 else None
        res = {"case": name, "run": label, "passed": not problems, "problems": problems,
               "secs": round(time.time() - t, 1), "files": files, "tool": r}
        results.append(res)
        print(f"[{'PASS' if res['passed'] else 'FAIL'}] {name}: {len(files)} files "
              f"{'; '.join(problems)}", flush=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / f"results_{label}.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
