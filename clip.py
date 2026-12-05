#!/usr/bin/env python3
"""Render one vertical 1080x1920 30fps clip from a JSON spec.

Usage: python3 clip.py spec.json

Spec (all times are SOURCE seconds):
{
  "url": "https://clips.twitch.tv/XXXX",      # or "src": "local.mp4"
  "out": "out.mp4",
  "credit": "@streamer (Twitch)",
  "layout": "stack" | "single",
  "facecam": [x, y, w, h],   # fractions 0-1 of the source frame, or pixels
  "game":    [x, y, w, h],   # same
  "keep": [[start, end]],    # optional. default: the first 17 s
  "teaser": {"start": 20.0, "end": 22.5},   # optional. default: last 2.5 s of keep
  "teaser_text": "GTA 6 COPS DONT DO ROLEPLAY",
  "punchlines": [{"start": 10.0, "end": 12.5, "text": "INSURANCE: DENIED"}],
  "caption": "text sent with the video (optional)"
}
"""
import json
import os
import subprocess
import sys
import textwrap
import tempfile

W, H, FPS = 1080, 1920, 30
TOP_H = 760
BOT_H = H - TOP_H
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FADE = 0.25
DEFAULT_KEEP = 17.0
DEFAULT_TEASER = 2.5


def run(cmd, capture=False):
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write("STDERR:" + res.stderr[-3000:] + "\nSTDOUT:" + res.stdout[-500:] + "\n")
        sys.exit("command failed: " + cmd[0])
    return res.stdout.strip() if capture else None


def probe_number(path, entry, stream=None):
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream]
    cmd += ["-show_entries", entry, "-of", "csv=p=0", path]
    out = run(cmd, capture=True).split("\n")[0].split(",")[0]
    return float(out) if out else 0.0


def has_audio(path):
    out = run(["ffprobe", "-v", "error", "-select_streams", "a",
               "-show_entries", "stream=index", "-of", "csv=p=0", path], capture=True)
    return bool(out.strip())


def rect(r, sw, sh):
    """Accept fractions (0-1) or pixels. Return even int x, y, w, h inside the frame."""
    x, y, w, h = [float(v) for v in r]
    if max(x, y, w, h) <= 1.0:
        x, y, w, h = x * sw, y * sh, w * sw, h * sh
    x, y = max(0, int(x)) // 2 * 2, max(0, int(y)) // 2 * 2
    w = max(16, min(int(w), sw - x)) // 2 * 2
    h = max(16, min(int(h), sh - y)) // 2 * 2
    return x, y, w, h


def write_text(tmpdir, name, text, width):
    path = os.path.join(tmpdir, name + ".txt")
    wrapped = "\n".join(textwrap.wrap(text.upper(), width=width)) or " "
    with open(path, "w", encoding="utf-8") as f:
        f.write(wrapped)
    return path


def drawtext(textfile, size, y, start=None, end=None, border=6):
    enable = ""
    if start is not None:
        enable = ":enable='between(t,%.3f,%.3f)'" % (start, end)
    return ("drawtext=fontfile=%s:textfile=%s:fontsize=%d:fontcolor=white:"
            "borderw=%d:bordercolor=black:line_spacing=8:x=(w-text_w)/2:y=%s%s"
            % (FONT, textfile, size, border, y, enable))


def main():
    spec_path = sys.argv[1] if len(sys.argv) > 1 else "spec.json"
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)

    out = spec.get("out", "out.mp4")
    src = spec.get("src", "source.mp4")
    if spec.get("url"):
        run(["yt-dlp", "-f", "best[height<=1080]/best", "--no-playlist",
             "-o", src, "--force-overwrites", spec["url"]])
    if not os.path.exists(src):
        sys.exit("source file not found: " + src)

    sw = int(probe_number(src, "stream=width", "v:0"))
    sh = int(probe_number(src, "stream=height", "v:0"))
    dur = probe_number(src, "format=duration")
    audio = has_audio(src)

    keep = spec.get("keep") or [[0.0, min(dur, DEFAULT_KEEP)]]
    keep = [[max(0.0, float(a)), min(dur, float(b))] for a, b in keep if float(b) > float(a)]
    if not keep:
        sys.exit("empty keep ranges")

    teaser = spec.get("teaser")
    if teaser is None:
        end_keep = keep[-1][1]
        t_start = max(keep[-1][0], end_keep - DEFAULT_TEASER)
        teaser = {"start": t_start, "end": end_keep}
    elif teaser is False:
        teaser = None

    # Build the segment list on the output timeline
    segs = []
    pos = 0.0
    teaser_len = 0.0
    if teaser:
        ts, te = float(teaser["start"]), float(teaser["end"])
        segs.append((ts, te))
        teaser_len = te - ts
        pos = teaser_len
    keep_out = []  # (src_start, src_end, out_start)
    for a, b in keep:
        segs.append((a, b))
        keep_out.append((a, b, pos))
        pos += b - a
    total = pos

    def to_out(t):
        for a, b, o in keep_out:
            if a <= t <= b:
                return o + (t - a)
        return None

    layout = spec.get("layout", "stack")
    tmpdir = tempfile.mkdtemp()

    use_stack = layout == "stack" and spec.get("facecam") and spec.get("game")
    if use_stack:
        fx, fy, fw, fh = rect(spec["facecam"], sw, sh)
        gx, gy, gw, gh = rect(spec["game"], sw, sh)
        hook_y = TOP_H + 40
        punch_y = H - 520
    else:
        layout = "single"
        hook_y = 1360
        punch_y = 1560

    def layout_chain(i):
        """Filter chain for input i. Output label: [v<i>]."""
        if use_stack:
            return (
                "[%d:v]fps=%d,split=2[fa%d][ga%d];"
                "[fa%d]crop=%d:%d:%d:%d,scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d[top%d];"
                "[ga%d]crop=%d:%d:%d:%d,scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d[bot%d];"
                "[top%d][bot%d]vstack[v%d]"
                % (i, FPS, i, i,
                   i, fw, fh, fx, fy, W, TOP_H, W, TOP_H, i,
                   i, gw, gh, gx, gy, W, BOT_H, W, BOT_H, i,
                   i, i, i))
        return (
            "[%d:v]fps=%d,split=2[bg%d][fg%d];"
            "[bg%d]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,boxblur=30:5[bgb%d];"
            "[fg%d]scale=%d:-2[fgs%d];"
            "[bgb%d][fgs%d]overlay=(W-w)/2:(H-h)/2[v%d]"
            % (i, FPS, i, i, i, W, H, W, H, i, i, W, i, i, i, i))

    n = len(segs)
    parts = [layout_chain(i) for i in range(n)]
    parts.append("%sconcat=n=%d:v=1:a=0[vc]" % ("".join("[v%d]" % i for i in range(n)), n))

    vf = "[vc]"
    if teaser:
        vf += ("drawbox=x=0:y=0:w=iw:h=ih:color=white@1.0:t=fill:enable='between(t,%.3f,%.3f)',"
               "drawbox=x=0:y=0:w=iw:h=ih:color=white@0.5:t=fill:enable='between(t,%.3f,%.3f)',"
               % (teaser_len, teaser_len + 0.08, teaser_len + 0.08, teaser_len + FADE))
    texts = []
    hook = spec.get("teaser_text") or spec.get("hook")
    if hook:
        hook_end = teaser_len if teaser else min(3.0, total)
        texts.append(drawtext(write_text(tmpdir, "hook", hook, 18), 68, hook_y, 0.0, hook_end))
    for i, p in enumerate(spec.get("punchlines", [])):
        s_out, e_out = to_out(float(p["start"])), to_out(float(p["end"]))
        if s_out is None:
            continue
        if e_out is None:
            e_out = total
        texts.append(drawtext(write_text(tmpdir, "punch%d" % i, p["text"], 18), 68, punch_y, s_out, e_out))
    credit = spec.get("credit")
    if credit:
        texts.append(drawtext(write_text(tmpdir, "credit", "Credit: " + credit, 40),
                              34, H - 150, None, None, border=4))
    vf += ",".join(texts) if texts else "null"
    vf += "[vout]"
    parts.append(vf)

    maps = ["-map", "[vout]"]
    if audio:
        for i in range(n):
            parts.append("[%d:a]asetpts=PTS-STARTPTS[a%d]" % (i, i))
        parts.append("%sconcat=n=%d:v=0:a=1[ac]" % ("".join("[a%d]" % i for i in range(n)), n))
        if teaser:
            delay = max(0, int((teaser_len - 0.15) * 1000))
            parts.append(
                "anoisesrc=d=0.6:c=pink:a=0.35,highpass=f=500,"
                "afade=t=in:d=0.25,afade=t=out:st=0.25:d=0.35,adelay=%d|%d[wh]" % (delay, delay))
            parts.append("[ac][wh]amix=inputs=2:duration=first:normalize=0[am]")
            last = "[am]"
        else:
            last = "[ac]"
        parts.append("%sloudnorm=I=-16:TP=-1.5:LRA=11[aout]" % last)
        maps += ["-map", "[aout]"]

    script = os.path.join(tmpdir, "graph.txt")
    with open(script, "w", encoding="utf-8") as f:
        f.write(";\n".join(parts))

    with open(os.path.splitext(out)[0] + ".graph.txt", "w", encoding="utf-8") as f:
        f.write(";\n".join(parts))
    inputs = []
    for a, b in segs:
        inputs += ["-ss", "%.3f" % a, "-t", "%.3f" % (b - a), "-i", src]
    cmd = ["ffmpeg", "-y", "-v", "error"] + inputs + ["-filter_complex_script", script] + maps + [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out]
    run(cmd)

    # QA frames: hook, payoff (about 75%), last frame
    base = os.path.splitext(out)[0]
    out_dur = probe_number(out, "format=duration")
    for name, t in (("hook", min(0.8, out_dur / 2)), ("payoff", out_dur * 0.75), ("end", max(0, out_dur - 0.2))):
        run(["ffmpeg", "-y", "-v", "error", "-ss", "%.2f" % t, "-i", out,
             "-frames:v", "1", "-q:v", "3", "%s_%s.jpg" % (base, name)])

    if spec.get("caption"):
        with open(os.path.join(os.path.dirname(out) or ".", "caption.txt"), "w", encoding="utf-8") as f:
            f.write(spec["caption"][:1000])

    print("layout=%s source=%dx%d out_duration=%.1fs" % (layout, sw, sh, out_dur))
    if out_dur < 12 or out_dur > 20:
        print("WARNING: length %.1fs is outside the 12-20s target" % out_dur)


if __name__ == "__main__":
    main()
