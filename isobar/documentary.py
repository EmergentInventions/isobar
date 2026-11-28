"""Load-Bearing: a documentary renderer for Isobar's in-depth series. Separate from the daily bulletin's render.py.

The film is a shot list (features/<slug>/film.json). Each shot is one visual idea held for one or two spoken sentences:
dark cinematic frames, film grain, slow push-ins, hard cuts inside a chapter and dips to black around chapter cards.
Isobar.News branding stays light: a small corner bug, the mark in the ident and end card, the red accent and the
Garamond/Inter type.

Shot kinds: ident, chapter, words, terminal, email, map, figure, timeline, clippings, arch, versions, endcard.
Every shot takes "say" (the narration) except ident/chapter, where it is optional.

Usage: python -m isobar.documentary features/load-bearing-01 [--stills]
Writes isobar-<slug>-draft.mp4 (+ .srt), thumbnail.png and title.txt into the folder.
"""
import argparse, json, math, re, subprocess, sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from isobar.common import sentences  # noqa: E402

W, H, FPS = 1920, 1080, 30
LEAD, TAIL = 0.45, 0.6
INK, INK2, INK3 = (15, 16, 20), (30, 32, 38), (44, 46, 53)
PAPER, SOFT, DIM = (238, 233, 224), (150, 147, 142), (92, 92, 96)
ACC, HILITE = (205, 62, 46), (247, 214, 120)
ASSETS = Path(__file__).resolve().parent.parent / "assets"
FD = str(ASSETS / "fonts") + "/"
MONO = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
MONO_B = Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf")


def serif(w, s, it=False): return ImageFont.truetype(FD + f"eb-garamond-latin-{w}-{'italic' if it else 'normal'}.ttf", s)
def sans(w, s): return ImageFont.truetype(FD + f"Inter-{w}.otf", s)
def mono(s, bold=False):
    f = MONO_B if bold else MONO
    return ImageFont.truetype(str(f), s) if f.exists() else sans("Medium", s)


MARK = Image.open(ASSETS / "logo" / "isobar-u2.png").convert("RGBA")
def mark(sz): return MARK.resize((sz, sz), Image.LANCZOS)
def mix(a, b, t): t = max(0.0, min(1.0, t)); return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
def ease(t): t = max(0.0, min(1.0, t)); return 1 - (1 - t) ** 3
DUMMY = ImageDraw.Draw(Image.new("L", (1, 1)))


def wrap(t, f, mw):
    out, cur = [], ""
    for w in t.split():
        x = (cur + " " + w).strip()
        if DUMMY.textlength(x, font=f) <= mw: cur = x
        else: out.append(cur); cur = w
    return out + [cur]


# ---------- the room: ink, faint isobar contours, vignette, grain ----------
def _room():
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    yy, xx = np.mgrid[0:H:4, 0:W:4] / 400.0
    f = (np.exp(-((xx - 3.6) ** 2 + (yy - 1.9) ** 2) / 1.6) * 1.2 - np.exp(-((xx - 0.8) ** 2 + (yy - 0.4) ** 2) / 2.2)
         + 0.35 * np.sin(xx * 1.3 + yy * 0.7) + 0.25 * np.cos(yy * 2.1 - xx * 0.4))
    fig = plt.figure(figsize=(W / 100, H / 100), dpi=100); ax = fig.add_axes([0, 0, 1, 1]); ax.set_axis_off()
    ax.contour(f, levels=22, colors="k", linewidths=1.0, origin="upper", extent=[0, W, H, 0])
    ax.set_xlim(0, W); ax.set_ylim(H, 0); fig.canvas.draw()
    c = (255 - np.asarray(fig.canvas.buffer_rgba())[..., 0].astype(np.float32)) / 255.0; plt.close(fig)
    a = np.ones((H, W, 3), np.float32) * INK + c[..., None] * 7.0
    vig = (np.linspace(-1, 1, W)[None, :] ** 2 * 0.8 + np.linspace(-1, 1, H)[:, None] ** 2)
    a *= (1 - 0.38 * np.clip(vig, 0, 1.6) / 1.6)[..., None]
    return np.clip(a, 0, 255).astype(np.uint8)


ROOM = _room()
_rng = np.random.default_rng(11)
GRAIN = [_rng.normal(0, 3.2, (H // 2, W // 2, 1)).astype(np.float32) for _ in range(6)]
def room(): return Image.fromarray(ROOM.copy())


def finish(arr, t, dur, k, fade_in=0.0, fade_out=0.0):
    """Grain, then fades through black."""
    g = GRAIN[(k // 6) % len(GRAIN)]          # grain refreshes 5 times a second: texture without the bitrate of per-frame noise
    g = np.repeat(np.repeat(g, 2, 0), 2, 1)
    out = arr.astype(np.float32) + g
    a = 1.0
    if fade_in: a = min(a, ease(t / fade_in))
    if fade_out: a = min(a, ease((dur - t) / fade_out))
    if a < 1: out *= a
    return np.clip(out, 0, 255).astype(np.uint8)


def push(img, t, dur, amt=0.045, centre=(0.5, 0.5)):
    """Slow documentary push-in towards `centre` (fractions of the frame)."""
    z = 1 + amt * min(1, t / max(1, dur)); cw, ch = W / z, H / z
    x0 = (W - cw) * centre[0]; y0 = (H - ch) * centre[1]
    return img.resize((W, H), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))


class Film:
    def __init__(self, folder):
        self.ed = Path(folder); self.spec = json.load(open(self.ed / "film.json"))
        self.f = self.spec["feature"]; self.shots = self.spec["shots"]
        self.slug = self.ed.name; self.events = []          # (seconds, sfx kind) for the mix
        for k, s in enumerate(self.shots):
            s["name"] = f"s{k:03d}"
        self.chapter_of = {}
        cur = None
        for s in self.shots:
            if s["kind"] == "chapter": cur = (s["num"], s["title"])
            elif s["kind"] in ("ident", "endcard"): cur = None
            self.chapter_of[s["name"]] = cur

    # ---------- voice ----------
    def voice(self, out):
        """Kokoro (British, bm_george) per shot, sentence by sentence, with timings; Festival if Kokoro fails."""
        from isobar import tts_draft as T
        out.mkdir(exist_ok=True); durs, tim = {}, {}
        todo = [(s["name"], s["say"]) for s in self.shots if s.get("say")]
        try:
            import soundfile as sf
            k = T.kokoro(); lex = T.lexicon(self.ed)
            for n, text in todo:
                parts, marks, pos, sr = [], [], 0.0, 24000
                for snt in sentences(text):
                    a, sr = k.create(T.to_phonemes(k, snt, lex), voice=T.VOICE, speed=self.f.get("speed", 0.96), lang="en-gb", is_phonemes=True)
                    if parts: parts.append(np.zeros(int(0.42 * sr), dtype=a.dtype)); pos += 0.42
                    marks.append([round(pos, 3), round(pos + len(a) / sr, 3), snt]); pos += len(a) / sr; parts.append(a)
                sf.write(out / f"{n}_raw.wav", np.concatenate(parts), sr); tim[n] = marks
        except Exception as e:
            print("documentary voice: Kokoro unavailable, using Festival:", repr(e))
            for n, text in todo:
                (out / f"{n}.txt").write_text(text)
                subprocess.run(["text2wave", "-eval", "(voice_cmu_us_slt_arctic_hts)", str(out / f"{n}.txt"), "-o", str(out / f"{n}_raw.wav")], check=True)
        for n, _ in todo:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(out / f"{n}_raw.wav"), "-af", T.FILTER, "-ac", "2", str(out / f"{n}.wav")], check=True)
            durs[n] = T.dur(out / f"{n}.wav")
        json.dump(durs, open(out / "durations.json", "w"), indent=1); json.dump(tim, open(out / "timings.json", "w"), indent=1, ensure_ascii=False)
        return durs, tim

    def plan(self, durs):
        MIN = {"ident": 5.5, "chapter": 3.2, "endcard": 9.0}
        for s in self.shots:
            sp = durs.get(s["name"], 0.0)
            s["speech"] = sp
            s["dur"] = max(MIN.get(s["kind"], 2.5), (LEAD + sp + TAIL) if sp else 0, s.get("hold", 0))

    def marks(self, s):
        """Sentence timings within the shot (seconds from shot start)."""
        m = self.tim.get(s["name"])
        if m: return [[LEAD + a, LEAD + b, t] for a, b, t in m]
        ss = sentences(s.get("say", "")); n = sum(len(x) for x in ss) or 1; pos = LEAD; out = []
        for x in ss: d = s["speech"] * len(x) / n; out.append([pos, pos + d, x]); pos += d
        return out

    # ---------- overlays ----------
    def overlay(self, s):
        """Chapter tag (top left) and the Isobar.News bug (bottom right), as one RGBA layer."""
        lay = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(lay)
        ch = self.chapter_of.get(s["name"])
        if ch and s["kind"] not in ("chapter",):
            d.text((80, 78), f"{ch[0]:02d}", font=serif(500, 30, True), fill=ACC + (230,), anchor="ls")
            d.text((128, 76), ch[1].upper(), font=sans("SemiBold", 17), fill=SOFT + (200,), anchor="ls")
        if s["kind"] not in ("ident", "endcard", "chapter"):
            m = mark(30); m.putalpha(m.split()[3].point(lambda v: int(v * 0.6))); lay.alpha_composite(m, (W - 80 - 30 - 150, H - 84))
            d.text((W - 80 - 142, H - 60), "Isobar", font=serif(600, 26), fill=PAPER + (150,), anchor="ls")
            x = W - 80 - 142 + DUMMY.textlength("Isobar", font=serif(600, 26))
            d.text((x, H - 60), ".News", font=serif(600, 26), fill=ACC + (170,), anchor="ls")
        return lay

    # ---------- shots ----------
    def sh_ident(self, s):
        base = room(); dur = s["dur"]
        def at(t):
            im = base.copy(); d = ImageDraw.Draw(im)
            a = ease((t - 0.3) / 0.9)
            d.text((W // 2, 330), "ISOBAR.NEWS PRESENTS", font=sans("SemiBold", 22), fill=mix(INK, SOFT, a), anchor="mm")
            arch_draw(im, (W // 2, 700), 120, 170, 9, ease((t - 0.6) / 1.6), key_label=None, scale=1.0)
            b = ease((t - 1.6) / 1.0)
            d.text((W // 2, 840), self.f["series"], font=serif(600, 150), fill=mix(INK, PAPER, b), anchor="ms")
            c = ease((t - 2.4) / 0.9)
            d.text((W // 2, 905), self.f["strapline"], font=sans("Regular", 30), fill=mix(INK, SOFT, c), anchor="ms")
            return push(im, t, dur, 0.03)
        return at

    def sh_chapter(self, s):
        dur = s["dur"]; self.events.append((self.t0 + 0.1, "whoosh"))
        def at(t):
            im = room(); d = ImageDraw.Draw(im)
            a = ease((t - 0.2) / 0.7); b = ease((t - 0.55) / 0.8)
            d.text((W // 2, 430), f"{s['num']:02d}", font=serif(500, 90, True), fill=mix(INK, ACC, a), anchor="ms")
            d.text((W // 2, 600), s["title"], font=serif(600, 150), fill=mix(INK, PAPER, b), anchor="ms")
            r = ease((t - 0.9) / 1.0) * 180
            d.line([W // 2 - r, 660, W // 2 + r, 660], fill=ACC, width=3)
            if s.get("sub"):
                d.text((W // 2, 730), s["sub"], font=sans("Regular", 30), fill=mix(INK, SOFT, ease((t - 1.2) / 0.8)), anchor="ms")
            return push(im, t, dur, 0.02)
        return at

    def sh_words(self, s):
        """Kinetic type: the phrase builds word by word while it is spoken; accent words in red."""
        dur = s["dur"]; F = serif(600, s.get("size", 120)); acc = {w.lower().strip(".,:;") for w in s.get("accent", [])}
        lines = wrap(s["big"], F, s.get("width", 1500)); lh = int(F.size * 1.12)
        y0 = H // 2 - (len(lines) * lh) // 2 + int(F.size * 0.8) - (40 if s.get("small") else 0)
        words = []
        for q, ln in enumerate(lines):
            x = W // 2 - DUMMY.textlength(ln, font=F) / 2
            for w in ln.split():
                words.append((x, y0 + q * lh, w)); x += DUMMY.textlength(w + " ", font=F)
        mk = self.marks(s); sp_end = (mk[0][1] if mk else LEAD + 1.5)
        span = min(max(0.9, sp_end - LEAD) * 0.75, 0.32 * len(words))
        when = [LEAD - 0.1 + span * k / max(1, len(words)) for k in range(len(words))]
        small_at = when[-1] + 0.6 if words else 0.5
        if s.get("small_at") == "late": small_at = max(small_at, dur * 0.55)
        base = room()
        def at(t):
            im = base.copy(); d = ImageDraw.Draw(im)
            for (x, y, w), t0 in zip(words, when):
                a = ease((t - t0) / 0.45)
                if a <= 0: continue
                col = ACC if w.lower().strip(".,:;") in acc else PAPER
                d.text((x, y + int(18 * (1 - a))), w, font=F, fill=mix(INK, col, a), anchor="ls")
            if s.get("small"):
                a = ease((t - small_at) / 0.6)
                for q, ln in enumerate(wrap(s["small"], sans("Regular", 34), 1300)):
                    d.text((W // 2, y0 + len(lines) * lh + 30 + q * 46), ln, font=sans("Regular", 34), fill=mix(INK, SOFT, a), anchor="ms")
            return push(im, t, dur, 0.035)
        return at

    def sh_terminal(self, s):
        """A terminal window; commands type themselves, output appears after a beat. Lines: {"cmd"} | {"out"} | {"note"}."""
        dur = s["dur"]; F = mono(34); FB = mono(34, True); lh = 52
        WW, WH_ = s.get("w", 1320), 120 + lh * max(4, len(s["lines"]) + 1)
        X0, Y0 = (W - WW) // 2, (H - WH_) // 2
        win = Image.new("RGBA", (WW + 80, WH_ + 80), (0, 0, 0, 0)); sd = ImageDraw.Draw(win)
        sd.rounded_rectangle([40, 50, WW + 40, WH_ + 50], 18, fill=(0, 0, 0, 150)); win = win.filter(ImageFilter.GaussianBlur(18))
        wd = ImageDraw.Draw(win)
        wd.rounded_rectangle([40, 40, WW + 40, WH_ + 40], 14, fill=(11, 12, 15, 255), outline=INK3 + (255,), width=2)
        wd.rounded_rectangle([40, 40, WW + 40, 96], 14, fill=INK2 + (255,)); wd.rectangle([40, 80, WW + 40, 96], fill=INK2 + (255,))
        for k in range(3): wd.ellipse([66 + k * 30, 58, 84 + k * 30, 76], fill=INK3 + (255,))
        wd.text((40 + WW // 2, 69), s.get("title", "bash"), font=sans("Medium", 20), fill=SOFT + (255,), anchor="mm")
        base = room(); base.paste(win, (X0 - 40, Y0 - 40), win)
        # schedule
        mk = self.marks(s); t = 0.6; sched = []
        speed = s.get("cps", 26)
        total_chars = sum(len(l.get("cmd", "")) for l in s["lines"])
        avail = max(1.5, dur - 1.6 - 0.5 * len(s["lines"]))
        if total_chars / speed > avail: speed = total_chars / avail
        for l in s["lines"]:
            if "cmd" in l:
                sched.append((t, t + len(l["cmd"]) / speed, l)); t += len(l["cmd"]) / speed + 0.35
                for c in range(0, len(l["cmd"]), 3): self.events.append((self.t0 + sched[-1][0] + c / speed, "key"))
            else:
                t += l.get("wait", 0.15); sched.append((t, t, l)); t += 0.25
        def at(tt):
            im = base.copy(); d = ImageDraw.Draw(im); y = Y0 + 70 + lh; cur = None
            for t0, t1, l in sched:
                if tt < t0: break
                if "cmd" in l:
                    n = len(l["cmd"]) if tt >= t1 else int(len(l["cmd"]) * (tt - t0) / max(1e-3, t1 - t0))
                    d.text((X0 + 40, y), "$", font=FB, fill=ACC, anchor="ls")
                    d.text((X0 + 40 + 40, y), l["cmd"][:n], font=F, fill=PAPER, anchor="ls")
                    cur = (X0 + 80 + DUMMY.textlength(l["cmd"][:n], font=F) + 4, y) if tt < t1 + 0.35 else None
                else:
                    col = SOFT if "note" in l else (HILITE if l.get("hi") else (200, 198, 192))
                    d.text((X0 + 40, y), l.get("out", l.get("note", "")), font=F, fill=col, anchor="ls"); cur = None
                y += lh
            if cur is None and (not sched or tt >= sched[-1][1]):
                cur = (X0 + 80, y)
                d.text((X0 + 40, y), "$", font=FB, fill=ACC, anchor="ls")
            if cur and (tt * 1.6) % 1 < 0.6:
                d.rectangle([cur[0], cur[1] - 30, cur[0] + 18, cur[1] + 6], fill=PAPER)
            return push(im, tt, dur, 0.05)
        return at

    def sh_email(self, s):
        """A stylised message card, labelled as an illustration: header fields only, body as grey bars."""
        dur = s["dur"]; CW, CH = 1180, 560; X0, Y0 = (W - CW) // 2, (H - CH) // 2 + 10
        card = Image.new("RGBA", (CW + 80, CH + 80), (0, 0, 0, 0)); cd = ImageDraw.Draw(card)
        cd.rounded_rectangle([40, 52, CW + 40, CH + 52], 10, fill=(0, 0, 0, 170)); card = card.filter(ImageFilter.GaussianBlur(20)); cd = ImageDraw.Draw(card)
        cd.rounded_rectangle([40, 40, CW + 40, CH + 40], 10, fill=(236, 231, 221, 255))
        fields = s["fields"]; y = 40 + 80
        for k, (lab, val) in enumerate(fields):
            cd.text((40 + 50, y), lab, font=sans("SemiBold", 24), fill=(120, 116, 110, 255), anchor="ls")
            cd.text((40 + 170, y), val, font=serif(600, 34), fill=INK + (255,), anchor="ls"); y += 58
        cd.line([90, y - 22, CW - 10, y - 22], fill=(205, 198, 186, 255), width=2)
        rng = np.random.default_rng(5); bars = []
        for k in range(5):
            bars.append((90, y + k * 46, 90 + int(rng.uniform(0.55, 1.0) * (CW - 140)), y + k * 46 + 16))
        cd.text((CW + 40 - 36, 40 + 46), "ILLUSTRATION", font=sans("Bold", 16), fill=(160, 154, 146, 255), anchor="rs")
        base = room()
        def at(t):
            im = base.copy().convert("RGBA"); a = ease((t - 0.2) / 0.7)
            c = card.copy(); cdd = ImageDraw.Draw(c)
            for k, b in enumerate(bars):
                g = ease((t - 0.9 - k * 0.25) / 0.5)
                if g > 0: cdd.rounded_rectangle([b[0] + 40, b[1], b[0] + 40 + int((b[2] - b[0]) * g), b[3]], 6, fill=(214, 207, 195, 255))
            if a < 1: c.putalpha(c.split()[3].point(lambda v: int(v * a)))
            im.alpha_composite(c, (X0 - 40, Y0 - 40 + int(30 * (1 - a))))
            return push(im.convert("RGB"), t, dur, 0.05)
        return at

    def sh_map(self, s):
        """A dark map that flies in from continent to the place, with a pulsing pin and an italic label."""
        dur = s["dur"]; big, (px, py) = dark_map(s["lat"], s["lon"], W * 3, H * 3, span=s.get("span", 34))
        zmax = s.get("zoom", 3.2); self.events.append((self.t0 + 1.0, "soft"))
        def at(t):
            e = ease(t / min(5.5, dur * 0.6)); z = 1 + (zmax - 1) * e + 0.15 * max(0, t - 5.5) / max(1, dur - 5.5)
            cw, ch = W * 3 / z, H * 3 / z
            x0 = min(max(px - cw * 0.42, 0), W * 3 - cw); y0 = min(max(py - ch / 2, 0), H * 3 - ch)
            im = big.resize((W, H), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch)); d = ImageDraw.Draw(im)
            qx, qy = (px - x0) * W / cw, (py - y0) * H / ch
            ph = (t % 1.8) / 1.8; r = 10 + 46 * ph
            d.ellipse([qx - r, qy - r, qx + r, qy + r], outline=mix(INK, ACC, 1 - ph), width=3)
            d.ellipse([qx - 13, qy - 13, qx + 13, qy + 13], fill=PAPER); d.ellipse([qx - 9, qy - 9, qx + 9, qy + 9], fill=ACC)
            a = ease((t - 1.6) / 0.8)
            if a > 0:
                d.text((qx + 40, qy - 8), s["label"], font=serif(500, 46, True), fill=mix(INK2, PAPER, a), anchor="ls")
                if s.get("sub"): d.text((qx + 42, qy + 34), s["sub"], font=sans("Regular", 24), fill=mix(INK2, SOFT, a), anchor="ls")
            return im
        return at

    def sh_figure(self, s):
        """One big number that counts up, a label, and its source."""
        dur = s["dur"]; F = serif(600, s.get("size", 300)); self.events.append((self.t0 + 0.4, "rise"))
        def at(t):
            im = room(); d = ImageDraw.Draw(im); p = ease((t - 0.3) / 1.8)
            d.text((W // 2, 600), counted(s["big"], p), font=F, fill=ACC, anchor="ms")
            a = ease((t - 1.2) / 0.7)
            for q, ln in enumerate(wrap(s["label"], sans("Regular", 38), 1300)):
                d.text((W // 2, 745 + q * 52), ln, font=sans("Regular", 38), fill=mix(INK, PAPER, a), anchor="ms")
            if s.get("source"):
                d.text((W // 2, 930), s["source"], font=sans("Regular", 22), fill=mix(INK, DIM, a), anchor="ms")
            return push(im, t, dur, 0.03)
        return at

    def sh_timeline(self, s):
        dur = s["dur"]; items = s["items"]; n = len(items); X0, X1, LY = 260, W - 260, 560
        xs = [X0 + (X1 - X0) * k / max(1, n - 1) for k in range(n)]; colw = (X1 - X0) / max(1, n - 1) - 30
        mk = self.marks(s); appear = []
        for k, it in enumerate(items):
            r = mk[min(k, len(mk) - 1)][0] if mk else 1 + k * 2
            appear.append(max(r, appear[-1] + 0.8 if appear else 0.6))
        self.events += [(self.t0 + a, "tick") for a in appear]
        def at(t):
            im = room(); d = ImageDraw.Draw(im)
            if s.get("title"): d.text((X0 - 60, 300), s["title"].upper(), font=sans("Bold", 24), fill=ACC, anchor="ls")
            shown = [k for k in range(n) if t >= appear[k]]
            d.line([X0 - 60, LY, X1 + 60, LY], fill=INK3, width=2)
            if shown:
                k = shown[-1]; g = ease((t - appear[k]) / 0.6); prev = xs[k - 1] if k else X0 - 60
                d.line([X0 - 60, LY, prev + (xs[k] - prev) * g, LY], fill=PAPER, width=3)
            for k in shown:
                a = ease((t - appear[k]) / 0.5); x = xs[k]; last = k == n - 1
                rr = int(7 + 6 * a); d.ellipse([x - rr, LY - rr, x + rr, LY + rr], fill=ACC if last else PAPER)
                d.text((x, LY - 44), items[k]["date"], font=serif(600, 44), fill=mix(INK, ACC if last else PAPER, a), anchor="ms")
                for q, ln in enumerate(wrap(items[k]["text"], sans("Regular", 27), colw)[:4]):
                    d.text((x, LY + 70 + q * 38), ln, font=sans("Regular", 27), fill=mix(INK, SOFT, a), anchor="ms")
            return push(im, t, dur, 0.03)
        return at

    def sh_clippings(self, s):
        """Headlines as published land on a dark desk; the telling words get highlighted."""
        dur = s["dur"]; items = s["items"]; n = len(items); CW = 560
        rng = np.random.default_rng(7); cards = []
        gx = [W // 2 - (n * CW + (n - 1) * 50) // 2 + k * (CW + 50) for k in range(n)]
        for k, it in enumerate(items):
            plain, marked, mask = clip_card(it["outlet"], it["headline"], it.get("mark"), CW)
            cards.append(dict(plain=plain, marked=marked, mask=mask, ang=float(rng.uniform(-2.4, 2.4)), x=gx[k], y=330 + int(rng.integers(-30, 30)), it=it))
        mk = self.marks(s); appear = []
        for k in range(n):
            r = mk[min(k + (1 if len(mk) > n else 0), len(mk) - 1)][0] if mk else 1 + k * 2
            appear.append(max(r, appear[-1] + 0.9 if appear else 0.5))
        self.events += [(self.t0 + a, "paper") for a in appear] + [(self.t0 + a + 0.6, "marker") for a, c in zip(appear, cards) if c["it"].get("mark")]
        desk = room()
        def shadowed(img, ang):
            r = img.rotate(ang, resample=Image.BICUBIC, expand=True)
            sh = Image.new("RGBA", (r.width + 40, r.height + 40), (0, 0, 0, 0))
            sh.paste(Image.new("RGBA", r.size, (0, 0, 0, 255)), (18, 24), r.split()[3].point(lambda v: int(v * 0.5)))
            sh = sh.filter(ImageFilter.GaussianBlur(12)); sh.alpha_composite(r, (0, 0)); return sh
        cache = {}
        def at(t):
            im = desk.copy().convert("RGBA"); d = ImageDraw.Draw(im)
            d.text((gx[0], 230), "HOW IT WAS REPORTED", font=sans("Bold", 22), fill=ACC, anchor="ls")
            for k, c in enumerate(cards):
                if t < appear[k]: continue
                g = ease((t - appear[k]) / 0.45); hm = ease((t - appear[k] - 0.6) / 0.6) if c["it"].get("mark") else 0
                key = (k, round(hm, 2)) if hm < 1 else (k, 1)
                if g >= 1 and key in cache: img = cache[key]
                else:
                    if hm <= 0: card = c["plain"]
                    elif hm >= 1: card = c["marked"]
                    else:
                        from PIL import ImageChops
                        sw = Image.new("L", c["mask"].size, 0); ImageDraw.Draw(sw).rectangle([0, 0, int(c["mask"].width * hm), c["mask"].height], fill=255)
                        card = c["plain"].copy(); card.paste(c["marked"], (0, 0), ImageChops.multiply(c["mask"], sw))
                    img = shadowed(card, c["ang"] + 7 * (1 - g))
                    if g >= 1: cache[key] = img
                if g < 1: img = img.copy(); img.putalpha(img.split()[3].point(lambda v: int(v * g)))
                im.alpha_composite(img, (c["x"], c["y"] - int(50 * (1 - g))))
            return push(im.convert("RGB"), t, dur, 0.03)
        return at

    def sh_arch(self, s):
        """The series' signature: an arch of blocks; everything above rests on one red keystone."""
        dur = s["dur"]; items = s.get("items", []); self.events.append((self.t0 + 0.2, "soft"))
        mk = self.marks(s); key_at = s.get("key_at", 1.8)
        def at(t):
            im = room(); d = ImageDraw.Draw(im)
            g = ease(t / key_at) if key_at else 1
            deck = 940 - 380 - 22; n = len(items)
            arch_draw(im, (W // 2, 940), 250, 380, 11, g, key_label=s.get("key"), key_sub=s.get("key_sub"), glow=ease((t - key_at) / 0.8),
                      wall=ease((t - key_at) / 0.6), deck=deck)
            d = ImageDraw.Draw(im)
            # the load: labelled blocks resting on the deck
            if n:
                DW = 2 * 380; d.line([W // 2 - DW // 2, deck, W // 2 + DW // 2, deck], fill=mix(INK, INK3, ease((t - key_at) / 0.5)), width=3)
                bw = (DW - (n - 1) * 12) / n
                for k, it in enumerate(items):
                    t0 = key_at + 0.4 + k * min(0.55, max(0.25, (s["speech"] * 0.7) / max(1, n)))
                    a = ease((t - t0) / 0.5)
                    if a <= 0: continue
                    x0 = W // 2 - DW // 2 + k * (bw + 12); y1 = deck - 2 - int(30 * (1 - a)); y0 = y1 - 96
                    d.rectangle([x0, y0, x0 + bw, y1], fill=mix(INK, INK2, a), outline=mix(INK, DIM, a), width=2)
                    lns = wrap(it, sans("SemiBold", 24), bw - 20)[:2]
                    for q, ln in enumerate(lns):
                        d.text((x0 + bw / 2, (y0 + y1) / 2 + (q - (len(lns) - 1) / 2) * 32), ln, font=sans("SemiBold", 24), fill=mix(INK, PAPER, a), anchor="mm")
            return push(im, t, dur, 0.03, centre=(0.5, 0.7))
        return at

    def sh_versions(self, s):
        """Two lanes from 2006: Bash itself keeps releasing; the copy on Macs stays at 3.2."""
        dur = s["dur"]; Y0, Y1 = 2006, 2026; X0, X1 = 300, W - 260
        def xof(y): return X0 + (X1 - X0) * (y - Y0) / (Y1 - Y0)
        LB, LM = 440, 720
        bash_pts = [(2006, "3.2"), (2009, "4.0 \u00b7 GPL version 3"), (2026, "5.3, still patched")]
        mac_pts = [(2006, "3.2")]
        self.events.append((self.t0 + 0.8, "rise"))
        span = max(3.0, s["speech"] * 0.7)
        def at(t):
            im = room(); d = ImageDraw.Draw(im)
            p = ease((t - 0.6) / span); xe = X0 + (X1 - X0) * p
            for y in (2006, 2009, 2014, 2019, 2026):
                d.text((xof(y), 900), str(y), font=sans("Medium", 24), fill=SOFT, anchor="ms"); d.line([xof(y), 860, xof(y), 872], fill=INK3, width=2)
            d.line([X0, 866, X1, 866], fill=INK3, width=2)
            for ly, lab, col in ((LB, "Bash", PAPER), (LM, "Bash on Macs", ACC)):
                d.text((X0 - 40, ly + 10), lab, font=sans("SemiBold", 28), fill=col, anchor="rs")
                d.line([X0, ly, X1, ly], fill=INK2, width=4); d.line([X0, ly, xe, ly], fill=col, width=6)
            for y, txt in bash_pts:
                if xe >= xof(y) - 1:
                    d.ellipse([xof(y) - 11, LB - 11, xof(y) + 11, LB + 11], fill=PAPER)
                    d.text((xof(y), LB - 32), txt, font=serif(600, 36), fill=PAPER, anchor="ms" if y != 2026 else "rs")
            if xe >= X0:
                d.ellipse([X0 - 11, LM - 11, X0 + 11, LM + 11], fill=ACC); d.text((X0, LM - 32), "3.2", font=serif(600, 36), fill=ACC, anchor="ms")
            if p > 0.95:
                d.text((X1, LM - 32), "still 3.2", font=serif(600, 36), fill=ACC, anchor="rs")
            for m in s.get("marks", []):
                if xe >= xof(m["year"]):
                    x = xof(m["year"]); d.line([x, LM - 70, x, LM + 70], fill=SOFT, width=2)
                    d.text((x + 14, LM + 60), m["text"], font=serif(500, 34, True), fill=PAPER, anchor="ls")
            return push(im, t, dur, 0.025)
        return at

    def sh_endcard(self, s):
        dur = s["dur"]
        def at(t):
            im = room(); d = ImageDraw.Draw(im)
            a = ease((t - 0.2) / 0.8); m = mark(120); m.putalpha(m.split()[3].point(lambda v: int(v * a))); im.paste(m, (W // 2 - 60, 170), m)
            d.text((W // 2, 430), self.f["series"], font=serif(600, 120), fill=mix(INK, PAPER, a), anchor="ms")
            b = ease((t - 1.0) / 0.8)
            for q, ln in enumerate(wrap(self.f["ask"], sans("Regular", 36), 1200)):
                d.text((W // 2, 520 + q * 50), ln, font=sans("Regular", 36), fill=mix(INK, SOFT, b), anchor="ms")
            c = ease((t - 2.2) / 0.8)
            d.text((W // 2, 700), "NEXT", font=sans("Bold", 22), fill=mix(INK, ACC, c), anchor="ms")
            d.text((W // 2, 770), self.f["next"], font=serif(600, 58), fill=mix(INK, PAPER, c), anchor="ms")
            e = ease((t - 3.2) / 0.8)
            d.text((W // 2, 920), "@IsobarNews  ·  Isobar.News", font=serif(600, 40), fill=mix(INK, ACC, e), anchor="ms")
            return im
        return at

    # ---------- assembly ----------
    def builder(self, s):
        return getattr(self, "sh_" + s["kind"])(s)

    def render(self, audio, out_name, stills=False):
        self.tim = json.load(open(audio / "timings.json")) if (audio / "timings.json").exists() else {}
        sc = self.ed / "_shots"; sc.mkdir(exist_ok=True)
        if stills:
            (self.ed / "stills").mkdir(exist_ok=True); t = 0.0
            for s in self.shots:
                self.t0 = t; at = self.builder(s); lay = self.overlay(s); tt = s["dur"] * s.get("still_at", 0.85)
                img = at(tt).convert("RGBA"); img.alpha_composite(lay)
                img.convert("RGB").save(self.ed / "stills" / f"{s['name']}_{s['kind']}.png"); t += s["dur"]
            return
        t = 0.0; parts = []
        for k, s in enumerate(self.shots):
            self.t0 = t; at = self.builder(s); lay = np.array(self.overlay(s)).astype(np.float32)
            la = lay[..., 3:4] / 255.0; lc = lay[..., :3]
            fi = 0.5 if s["kind"] in ("ident", "chapter", "endcard") or (k and self.shots[k - 1]["kind"] == "chapter") else 0.0
            fo = 0.45 if s["kind"] in ("chapter", "endcard") or (k + 1 < len(self.shots) and self.shots[k + 1]["kind"] == "chapter") else 0.0
            if k == 0: fi = 0.8
            nf = int(round((t + s["dur"]) * FPS)) - int(round(t * FPS)); tmp = sc / f"{s['name']}.mp4"
            p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-tune", "grain", "-maxrate", "12M", "-bufsize", "24M", "-pix_fmt", "yuv420p", str(tmp)], stdin=subprocess.PIPE)
            for f in range(nf):
                tt = f / FPS; arr = np.array(at(tt).convert("RGB")).astype(np.float32)
                arr = arr * (1 - la) + lc * la
                p.stdin.write(finish(arr, tt, s["dur"], f, fi, fo).tobytes())
            p.stdin.close(); assert p.wait() == 0
            # audio for the shot: voice after LEAD, padded to the shot's length
            src = audio / f"{s['name']}.wav"; wav = sc / f"{s['name']}.wav"; d = nf / FPS
            if src.exists():
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-af", f"adelay={int(LEAD*1000)}|{int(LEAD*1000)},apad,atrim=0:{d}", "-ar", "48000", "-ac", "2", str(wav)], check=True)
            else:
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(d), str(wav)], check=True)
            parts.append((tmp.name, wav.name, d)); t += s["dur"]; print(s["name"], s["kind"], round(d, 2), flush=True)
        (sc / "v.txt").write_text("".join(f"file '{a}'\n" for a, _, _ in parts))
        (sc / "a.txt").write_text("".join(f"file '{b}'\n" for _, b, _ in parts))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(sc / "v.txt"), "-c", "copy", str(sc / "v.mp4")], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(sc / "a.txt"), "-c:a", "pcm_s16le", str(sc / "a.wav")], check=True)
        out = self.ed / out_name
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(sc / "v.mp4"), "-i", str(sc / "a.wav"), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)], check=True)
        self.captions(out.with_suffix(".srt"))
        return out

    def captions(self, path):
        cues, t = [], 0.0
        for s in self.shots:
            for a, b, x in (self.marks(s) if s.get("say") else []):
                chunks, cur = [], ""
                for w in x.split():
                    if cur and len(cur) + 1 + len(w) > 84: chunks.append(cur); cur = w
                    else: cur = (cur + " " + w).strip()
                chunks.append(cur); tot = sum(len(c) for c in chunks) or 1; pos = a
                for c in chunks:
                    dd = (b - a) * len(c) / tot; cues.append((t + pos, t + pos + dd, c)); pos += dd
            t += s["dur"]
        def ts(x): ms = int(round(x * 1000)); return f"{ms//3600000:02d}:{ms//60000%60:02d}:{ms//1000%60:02d},{ms%1000:03d}"
        def two(c):
            if len(c) <= 42: return c
            sp = [k for k, ch in enumerate(c) if ch == " "]; k = min(sp, key=lambda k: abs(k - len(c) / 2)); return c[:k] + "\n" + c[k + 1:]
        path.write_text("".join(f"{k}\n{ts(a)} --> {ts(b)}\n{two(x)}\n\n" for k, (a, b, x) in enumerate(cues, 1)))

    def mix_music(self, vid):
        """The licensed bed (looped to end on its real ending), ducked under the voice, plus this film's sound effects."""
        from isobar import music as M
        total = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(vid)]))
        n = int(total * M.SR) + M.SR; fx = np.zeros(n, np.float32)
        for k, (at, kind) in enumerate(self.events):
            x = M.sfx("tick", seed=k) * 0.35 if kind == "key" else M.sfx(kind, seed=k); j = int(at * M.SR)
            if 0 <= j < n: fx[j:j + len(x)] += x[: n - j]
        json.dump({"scenes": {}, "events": []}, open(self.ed / "sfx_events_doc.json", "w"))
        M.build = lambda ed, audio, total: (None, fx)
        M.mix_into(self.ed, vid, "doc", effects=True, extra_db=self.f.get("music_db", -2.0))

    def fit_to_music(self):
        """Hold the end card so the music's own ending lands as the film ends."""
        from isobar import music as M
        total = sum(s["dur"] for s in self.shots)
        self.shots[-1]["dur"] += max(0.0, M.fitted_length(self.ed, total) - total)

    def thumbnail(self, path):
        TW_, TH_ = 1280, 720; im = Image.new("RGB", (TW_, TH_), INK); d = ImageDraw.Draw(im)
        F = mono(400, True); x0, y0, x1, y1 = d.textbbox((60, TH_ // 2), "$", font=F, anchor="lm")
        d.text((60, TH_ // 2), "$", font=F, fill=ACC, anchor="lm"); d.rectangle([x1 + 24, y1 - 34, x1 + 124, y1], fill=PAPER)
        tags = self.f.get("thumb", [self.f["title"]])[:2]; x = x1 + 170; fs = 104
        while fs > 50 and max(d.textlength(tg, font=serif(600, fs)) for tg in tags) > TW_ - x - 40: fs -= 4
        y = TH_ // 2 - int(fs * 1.25) * len(tags) // 2 + int(fs * 0.8)
        for tg in tags: d.text((x, y), tg, font=serif(600, fs), fill=PAPER, anchor="ls"); y += int(fs * 1.25)
        lab = self.f["series"].upper(); f = sans("Bold", 32)
        d.rectangle([x, TH_ - 140, x + d.textlength(lab, font=f) + 40, TH_ - 84], fill=ACC); d.text((x + 20, TH_ - 99), lab, font=f, fill=PAPER, anchor="ls")
        m = mark(40); im.paste(m, (x, TH_ - 64), m); d.text((x + 54, TH_ - 32), "Isobar.News", font=serif(600, 32), fill=PAPER, anchor="ls")
        im.save(path)


# ---------- drawing helpers ----------
def arch_draw(im, base, r_in, r_out, n, p, key_label=None, key_sub=None, glow=0.0, scale=1.0, wall=0.0, deck=0):
    """A semicircular arch of n voussoirs; blocks appear from both springers up, the keystone (red) last.
    p: 0..1 build progress."""
    d = ImageDraw.Draw(im); cx, cy = base; k_mid = n // 2
    if wall > 0:   # spandrel wall up to the deck, and piers down to the floor: the whole arch carries the deck
        m = Image.new("L", im.size, 0); md = ImageDraw.Draw(m)
        md.rectangle([cx - r_out, deck, cx + r_out, cy], fill=int(255 * wall)); md.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=0)
        md.rectangle([cx - r_out, cy, cx - r_in, im.size[1]], fill=int(255 * wall)); md.rectangle([cx + r_in, cy, cx + r_out, im.size[1]], fill=int(255 * wall))
        im.paste(Image.new("RGB", im.size, (22, 23, 28)), (0, 0), m); d = ImageDraw.Draw(im)
    order = sorted(range(n), key=lambda k: abs(k - k_mid), reverse=True)
    for rank, k in enumerate(order):
        a = ease(p * len(order) * 1.0 - rank) if p < 1 else 1.0
        if a <= 0: continue
        a0, a1 = math.pi * (1 - k / n), math.pi * (1 - (k + 1) / n)
        key = k == k_mid; ro = r_out + (18 if key else 0); drop = int(-40 * (1 - a))
        pts = [(cx + r_in * math.cos(a0 + (a1 - a0) * j / 8), cy - r_in * math.sin(a0 + (a1 - a0) * j / 8) + drop) for j in range(9)]
        pts += [(cx + ro * math.cos(a1 - (a1 - a0) * j / 8), cy - ro * math.sin(a1 - (a1 - a0) * j / 8) + drop) for j in range(9)]
        if key:
            if glow > 0:
                g = Image.new("RGBA", im.size, (0, 0, 0, 0)); ImageDraw.Draw(g).polygon(pts, fill=ACC + (int(120 * glow),))
                g = g.filter(ImageFilter.GaussianBlur(26)); im.paste(g, (0, 0), g); d = ImageDraw.Draw(im)
            d.polygon(pts, fill=mix(INK, ACC, a), outline=mix(INK, (240, 120, 100), a))
        else:
            d.polygon(pts, fill=mix(INK, INK2, a), outline=mix(INK, DIM, a))
    if key_label and p >= 1:
        ky = cy - (r_in + r_out) / 2 - 8
        d.text((cx, ky + 12), key_label, font=serif(600, 44), fill=PAPER, anchor="ms")
        if key_sub: d.text((cx, cy - r_in + 70), key_sub, font=sans("SemiBold", 26), fill=mix(INK, ACC, glow), anchor="ms")


def dark_map(lat, lon, w, h, span=34):
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    from mpl_toolkits.basemap import Basemap
    fig = plt.figure(figsize=(w / 100, h / 100), dpi=100); ax = fig.add_axes([0, 0, 1, 1]); ax.set_axis_off()
    yc = math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)); yh = math.radians(span) * h / w
    la0 = math.degrees(2 * math.atan(math.exp(yc - yh)) - math.pi / 2); la1 = math.degrees(2 * math.atan(math.exp(yc + yh)) - math.pi / 2)
    m = Basemap(projection="merc", llcrnrlat=la0, urcrnrlat=la1, llcrnrlon=lon - span, urcrnrlon=lon + span, resolution="i", ax=ax, fix_aspect=False)
    hx = lambda c: "#%02x%02x%02x" % c
    m.drawmapboundary(fill_color=hx(INK), linewidth=0); m.fillcontinents(color=hx(INK2), lake_color=hx(INK))
    m.drawcoastlines(color=hx(DIM), linewidth=1.4); m.drawcountries(color=hx(DIM), linewidth=1.2); m.drawstates(color=hx(INK3), linewidth=0.9)
    x, y = m(lon, lat); fig.canvas.draw()
    cw, chh = fig.canvas.get_width_height()
    img = Image.frombuffer("RGBA", (cw, chh), fig.canvas.buffer_rgba()).convert("RGB").resize((w, h))
    p = ax.transData.transform((x, y)); plt.close(fig)
    return img, (p[0] * w / cw, h - p[1] * h / chh)


_NUM = re.compile(r"^(\D*?)(\d[\d,]*\.?\d*)(.*)$")
def counted(big, p):
    m = _NUM.match(big or "")
    if not m or p >= 1: return big
    pre, num, post = m.groups(); val = float(num.replace(",", "")); dec = len(num.split(".")[1]) if "." in num else 0
    x = val * p
    return pre + (f"{x:,.{dec}f}" if "," in num else f"{x:.{dec}f}") + post


def clip_card(outlet, headline, mark_words, w):
    f = serif(600, 40); pad = 30; lines, cur = [], []
    for wd in headline.split():
        if cur and DUMMY.textlength(" ".join(cur + [wd]), font=f) > w - 2 * pad: lines.append(cur); cur = []
        cur.append(wd)
    lines.append(cur); h = pad + 40 + 18 + len(lines) * 50 + pad
    plain = Image.new("RGBA", (w, h), (244, 240, 232, 255)); d = ImageDraw.Draw(plain)
    d.text((pad, pad + 22), outlet.upper(), font=sans("Bold", 17), fill=(120, 116, 110), anchor="ls")
    d.line([pad, pad + 38, w - pad, pad + 38], fill=(214, 208, 198), width=2)
    mw = [x.lower().strip(".,;:'\"") for x in (mark_words or "").split()]; flat = [(li, wi, wd) for li, ln in enumerate(lines) for wi, wd in enumerate(ln)]
    hit = set()
    for s0 in range(len(flat)):
        if mw and [x[2].lower().strip(".,;:'\"") for x in flat[s0:s0 + len(mw)]] == mw:
            hit = {(x[0], x[1]) for x in flat[s0:s0 + len(mw)]}; break
    mask = Image.new("L", (w, h), 0); md = ImageDraw.Draw(mask); y = pad + 58
    for li, ln in enumerate(lines):
        x = pad
        for wi, wd in enumerate(ln):
            tw = d.textlength(wd, font=f)
            if (li, wi) in hit:
                nx = d.textlength(" ", font=f) if (li, wi + 1) in hit else 0
                md.rectangle([x - 4, y + 4, x + tw + nx + 4, y + 46], fill=255)
            x += tw + d.textlength(" ", font=f)
        y += 50
    marked = plain.copy(); marked.paste(Image.new("RGBA", (w, h), HILITE + (255,)), (0, 0), mask)
    for img in (plain, marked):
        dd = ImageDraw.Draw(img); y = pad + 58
        for ln in lines: dd.text((pad, y), " ".join(ln), font=f, fill=(22, 24, 29)); y += 50
    return plain, marked, mask


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("folder"); ap.add_argument("--stills", action="store_true")
    ap.add_argument("--no-voice", action="store_true", help="reuse audio_doc/ from an earlier run")
    a = ap.parse_args()
    film = Film(a.folder); audio = film.ed / "audio_doc"
    if a.no_voice and (audio / "durations.json").exists():
        durs = json.load(open(audio / "durations.json"))
    elif a.stills and not (audio / "durations.json").exists():
        durs = {s["name"]: len(s["say"].split()) / 2.3 for s in film.shots if s.get("say")}; audio.mkdir(exist_ok=True)
    else:
        durs, _ = film.voice(audio)
    film.plan(durs)
    if a.stills:
        film.render(audio, None, stills=True); film.thumbnail(film.ed / "stills" / "thumbnail.png"); return
    film.fit_to_music()
    out = film.render(audio, f"isobar-{film.slug}-draft.mp4")
    try:
        film.mix_music(out)
    except Exception as e:
        print("documentary: music failed, video kept without it:", repr(e))
    film.thumbnail(film.ed / "thumbnail.png")
    (film.ed / "title.txt").write_text(film.f.get("yt_title", film.f["title"]) + "\n")
    print("wrote", out, round(sum(s["dur"] for s in film.shots) / 60, 2), "min")


if __name__ == "__main__":
    main()
