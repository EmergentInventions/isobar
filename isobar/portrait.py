"""Portrait bulletin (1080x1920) for viewers on phones: the whole show, same order and soundtrack as the landscape one.

Built after the landscape render, from its outputs: the scene lengths (scene_lengths_<audio>.json) and the finished
video's soundtrack (voice, music bed and sound effects already mixed). So it needs no second voice pass and is cut
exactly where the landscape one is. The look follows the vertical clips: wordmark and date at the top, the story's
map/photo/card panel, a large headline, and captions burned in (big, for reading on a phone with the sound low).

Usage: python -m isobar.portrait ED --audio audio_draft --from isobar-DATE-draft.mp4 --out isobar-DATE-draft-portrait.mp4
"""
import argparse, json, math, multiprocessing as mp, os, subprocess, sys
from pathlib import Path

import numpy as np

W, H, FPS = 1080, 1920, 30
PX, PY, PW, PH = 60, 330, 960, 700           # story panel
ZM = 2.5                                     # map drawn at 2.5x, camera zooms in
TOP, BOTTOM = 300, 1350                      # content area; captions sit below it, clear of the phone player controls
CAP_Y = 1470                                 # caption centre
R = None                                     # the landscape renderer module (maps, cards, fonts, paper, timings)


def _ap():
    ap = argparse.ArgumentParser(); ap.add_argument("edition"); ap.add_argument("--audio", default="audio_draft")
    ap.add_argument("--from", dest="src", required=True, help="finished landscape video in ED (its soundtrack is reused)")
    ap.add_argument("--out", required=True); ap.add_argument("--stills", action="store_true", help="one PNG per scene, no video")
    return ap


# ---------- shared pieces ----------
def paper():
    from PIL import Image
    return Image.fromarray(PAPER.copy())


def header(im, counter=None):
    from PIL import ImageDraw
    d = ImageDraw.Draw(im); m = R.mark(56); im.paste(m, (PX, 150), m); R.wordmark(im, (PX + 72, 200), 52)
    day = R.S["date"].split(" ", 1)[1] if " " in R.S["date"] else R.S["date"]
    d.text((W - PX, 196), day, font=R.sans("Medium", 28), fill=R.SOFT, anchor="rs")
    if counter:
        dw = d.textlength(day, font=R.sans("Medium", 28))
        d.text((W - PX - dw - 28, 196), counter, font=R.sans("SemiBold", 28), fill=R.ACC, anchor="rs")
    d.line([PX, 236, W - PX, 236], fill=R.INK, width=3)


def lines_fit(d, text, font, width, n):
    """Wrap to at most n lines, ending with an ellipsis if cut."""
    ls = R.wrap(d, text, font, width)
    if len(ls) <= n: return ls
    ls = ls[:n]
    while ls[-1] and d.textlength(ls[-1] + "…", font=font) > width: ls[-1] = ls[-1].rsplit(" ", 1)[0]
    ls[-1] += "…"; return ls


_CAP = {}
def caption(text):
    from PIL import Image, ImageDraw
    if text in _CAP: return _CAP[text]
    f = R.sans("Bold", 52); im = Image.new("RGBA", (W - 2 * PX, 220), (0, 0, 0, 0)); dd = ImageDraw.Draw(im)
    ls = R.wrap(dd, text, f, W - 2 * PX - 80)[:2]; lh = 66; hgt = lh * len(ls) + 34
    wmax = max(dd.textlength(l, font=f) for l in ls) + 60; x0 = (im.width - wmax) / 2; y0 = (220 - hgt) / 2
    dd.rounded_rectangle([x0, y0, x0 + wmax, y0 + hgt], 18, fill=(22, 24, 29, 228))
    for q, l in enumerate(ls): dd.text((im.width / 2, y0 + 17 + lh / 2 + q * lh), l, font=f, fill=(247, 244, 238, 255), anchor="mm")
    _CAP[text] = im; return im


def cues(name):
    """Caption chunks for a scene, in scene time: [(start, end, text)]."""
    from .shorts import chunks
    if name not in R.TEXT or name in ("00_cold", "00_sting"): return []   # the cold open's words are already on screen
    out = []
    for s0, s1, s in R.marks(name):
        cs = chunks(s, 28); tot = sum(len(c) for c in cs) or 1; pos = s0
        for c in cs:
            dd = (s1 - s0) * len(c) / tot; out.append((R.LEAD + pos, R.LEAD + pos + dd, c)); pos += dd
    return out


def with_captions(fn, name):
    from PIL import Image
    cs = cues(name)
    def at(t):
        arr = fn(t); cue = next((c for c in cs if c[0] <= t < c[1]), None)
        if cue:
            cim = caption(cue[2]); y0 = CAP_Y - 110
            reg = Image.fromarray(arr[y0:y0 + 220, PX:W - PX]); reg.paste(cim, (0, 0), cim); arr[y0:y0 + 220, PX:W - PX] = np.array(reg)
        return arr
    return at


def with_ask(fn, name, dur):
    """YOUR SAY banner (render.ask_banner) above the captions from when the ask is spoken; never fails the scene."""
    E = R.ENG
    if not E.get("scene") or name != E["scene"]: return fn
    try:
        b = np.array(R.ask_banner(W - 2 * PX, E["question"], E["kind"], big=True)); bh, bw = b.shape[:2]
        y0 = BOTTOM - bh; t0 = min(max(R.when_said(name, E["ask"]) or dur - 6, 0.5), dur - 2.5)
        al = b[..., 3:4].astype(np.float32) / 255; rgb = b[..., :3].astype(np.float32)
    except Exception as ex:
        print(f"portrait: YOUR SAY banner skipped: {ex!r}", flush=True); return fn
    def at(t):
        arr = fn(t)
        if t < t0: return arr
        e = 1 - (1 - min(1.0, (t - t0) / 0.45)) ** 3; dy = int((1 - e) * 40)
        reg = arr[y0 + dy:y0 + dy + bh, PX:PX + bw].astype(np.float32); hh = reg.shape[0]; a = al[:hh] * e
        arr[y0 + dy:y0 + dy + hh, PX:PX + bw] = (reg * (1 - a) + rgb[:hh] * a).astype(np.uint8)
        return arr
    return at


def reveal_times(name, texts, first=0.7, gap=1.0, dur=None):
    out = []
    for k, tx in enumerate(texts):
        r = R.when_said(name, tx)
        if r is None: r = first + k * 2.0
        r = max(r, out[-1] + gap if out else first)
        if dur: r = min(r, dur - 1.0)
        out.append(r)
    return out


# ---------- scenes: each returns at(t) -> HxWx3 uint8 ----------
def sc_cold(name, dur):
    from PIL import Image, ImageDraw
    img, credit = R.lead_visual(W, int(H * 0.62))
    base = paper()
    photo = credit is not None
    if img is not None:
        top = np.array(img.convert("RGB")).astype(np.float32); hh = top.shape[0]
        band = (np.linspace(0, 1, hh)[:, None] ** 2.0 * 0.95)[..., None]
        top = top * (1 - band) + np.array(R.PAPER, dtype=np.float32) * band
        base.paste(Image.fromarray(top.astype(np.uint8)), (0, 0))
        if photo:
            cb = credit.crop((0, credit.height - 34, W, credit.height)); base.paste(cb, (0, 0), cb)
    d0 = ImageDraw.Draw(base)
    d0.text((PX, int(H * 0.62) + 40), "TOP STORY  ·  " + R.ST[0]["label"].upper(), font=R.sans("Bold", 32), fill=R.ACC, anchor="ls")
    mk = R.marks(name) or [[0, R.DUR[name], R.TEXT[name]]]
    F = R.serif(600, 64); states = []
    for k in range(len(mk) + 1):
        im = base.copy(); d = ImageDraw.Draw(im); y = int(H * 0.62) + 80
        for ln in [ln for _, _, s in mk[:k] for ln in R.wrap(d, s, F, W - 2 * PX)]:
            d.text((PX, y), ln, font=F, fill=R.INK); y += 74
        states.append(np.array(im))
    starts = [R.LEAD + m[0] for m in mk]
    return lambda t: states[sum(1 for s0 in starts if t >= s0 - 0.05)].copy()


def sc_sting(name, dur):
    from PIL import Image, ImageDraw
    frames = {}
    def at(t):
        k = int(t * FPS) if t < 2.0 else 60
        if k in frames: return frames[k].copy()
        im = paper(); a = min(1, max(0, (t - 0.15) / 0.7)); e = 1 - (1 - a) ** 3; sz = int(300 * (0.88 + 0.12 * e))
        if a > 0:
            m = R.mark(sz); m.putalpha(m.split()[3].point(lambda v: int(v * a))); im.paste(m, (W // 2 - sz // 2, 760 - sz // 2), m)
        b = min(1, max(0, (t - 0.7) / 0.6))
        if b > 0:
            TS = 140; tw = ImageDraw.Draw(Image.new("L", (1, 1))).textlength(R.S["show"], font=R.serif(600, TS))
            R.wordmark(im, ((W - tw) / 2, 1080), TS, alpha=b)
        frames[k] = np.array(im); return frames[k].copy()
    return at


def sc_intro(name, dur):
    from PIL import ImageDraw
    base = paper(); header(base); d = ImageDraw.Draw(base)
    d.text((PX, 330), "Today's stories", font=R.serif(600, 76), fill=R.INK, anchor="ls")
    d.text((PX, 380), "Most covered first, then three below the radar", font=R.sans("Regular", 30), fill=R.SOFT, anchor="ls")
    fs = 40
    while True:   # shrink until the whole list fits above the captions
        F = R.serif(500, fs); lh = int(fs * 1.14); rows = []; y = 410
        for i, st in enumerate(R.ST):
            if R.RADAR_IDX and i in (R.RADAR_IDX[0], R.RADAR_IDX[-1] + 1):
                rows.append(("div" if i == R.RADAR_IDX[0] else "div2", y + 34)); y += 54
            ls = lines_fit(d, st["headline"], F, W - 2 * PX - 80, 2)
            rows.append((i, y, ls)); y += 22 + len(ls) * lh
        if y <= BOTTOM or fs <= 30: break
        fs -= 2
    states = []
    for k in range(len(rows) + 1):
        im = base.copy(); dd = ImageDraw.Draw(im)
        for row in rows[:k]:
            if row[0] in ("div", "div2"):
                lab = "BELOW THE RADAR" if row[0] == "div" else "MORE OF THE MOST COVERED"; yy = row[1]
                dd.text((PX, yy), lab, font=R.sans("Bold", 24), fill=R.ACC if row[0] == "div" else R.SOFT, anchor="ls")
                x0 = PX + dd.textlength(lab, font=R.sans("Bold", 24)) + 20
                dd.line([x0, yy - 8, W - PX, yy - 8], fill=R.ACC if row[0] == "div" else R.LINE, width=2); continue
            i, yy, ls = row
            dd.line([PX, yy + 6, W - PX, yy + 6], fill=R.LINE, width=1)
            dd.text((PX, yy + 18 + fs), f"{i+1:02d}", font=R.serif(500, fs, True), fill=R.ACC, anchor="ls")
            for q, ln in enumerate(ls): dd.text((PX + 80, yy + 18 + fs + q * lh), ln, font=F, fill=R.INK, anchor="ls")
        states.append(np.array(im))
    return lambda t: states[0 if t < 0.5 else min(len(rows), int((t - 0.5) / 0.4) + 1)].copy()


def sc_radar(name, dur):
    from PIL import ImageDraw
    base = paper(); header(base); d = ImageDraw.Draw(base)
    m = R.mark(140); base.paste(m, (PX, 320), m)
    d.text((PX, 590), "Below the Radar", font=R.serif(600, 96), fill=R.INK, anchor="ls")
    for q, ln in enumerate(R.wrap(d, "Less coverage. Picked for impact, with the reason shown.", R.sans("Regular", 32), W - 2 * PX)):
        d.text((PX, 650 + q * 42), ln, font=R.sans("Regular", 32), fill=R.SOFT, anchor="ls")
    rad = [s for s in R.ST if s["segment"] == "radar"]; states = [np.array(base)]
    for k in range(1, len(rad[:3]) + 1):
        im = base.copy(); dd = ImageDraw.Draw(im); y = 780
        for j, st in enumerate(rad[:k]):
            dd.text((PX, y + 46), f"{R.RADAR_IDX[j]+1:02d}", font=R.serif(500, 44, True), fill=R.ACC, anchor="ls")
            for ln in lines_fit(dd, st["headline"], R.serif(600, 46), W - 2 * PX - 90, 2):
                dd.text((PX + 90, y + 46), ln, font=R.serif(600, 46), fill=R.INK, anchor="ls"); y += 54
            for ln in lines_fit(dd, st.get("why", ""), R.sans("Regular", 28), W - 2 * PX - 90, 2):
                dd.text((PX + 90, y + 34), ln, font=R.sans("Regular", 28), fill=R.SOFT, anchor="ls"); y += 36
            y += 50
        states.append(np.array(im))
    n = len(states) - 1
    return lambda t: states[min(n, int(max(0, t - 1.2) / 1.6) + (1 if t > 1.2 else 0))].copy()


def sc_story(i, name, dur):
    from PIL import Image, ImageDraw
    st = R.ST[i]; base = paper(); header(base, f"{i+1:02d} / {R.N:02d}"); d = ImageDraw.Draw(base)
    radar = st["segment"] == "radar"
    label = ("BELOW THE RADAR" if radar else f"TOP STORY {i+1:02d}") + ("   " + st.get("label", "").upper() if st.get("label") else "")
    d.text((PX, 300), label, font=R.sans("Bold", 30), fill=R.ACC, anchor="ls")
    y = PY + PH + 40
    for ln in R.wrap(d, st["headline"], R.serif(600, 62), W - 2 * PX)[:3]:
        d.text((PX, y), ln, font=R.serif(600, 62), fill=R.INK); y += 70
    y += 26
    if y + 70 <= BOTTOM:
        d.text((PX, y + 24), "REPORTED BY", font=R.sans("SemiBold", 22), fill=R.SOFT, anchor="ls")
        d.text((W - PX, y + 28), f"{st['sources']} outlets", font=R.serif(600, 40), fill=R.INK, anchor="rs")
        d.rectangle([PX, y + 46, W - PX, y + 53], fill=R.LINE)
        d.rectangle([PX, y + 46, PX + int((W - 2 * PX) * st["sources"] / R.MAXSRC), y + 53], fill=R.SOFT if radar else R.ACC)
    # panel: map (or shaded countries) -> photo when its subject is spoken -> card when its figure is spoken
    big, pin, has_pin, zmax = None, None, False, 2.6
    names = st.get("countries") or ([st["country"]] if st.get("country") else [])
    if st.get("lat") is not None:
        big, pin = R.flat_map(st["lat"], st["lon"], int(PW * ZM), int(PH * ZM), span=60); has_pin = True
    elif names:
        big, pin = R.country_map(names, int(PW * ZM), int(PH * ZM)); zmax = 1.9
    place = st.get("place") if has_pin else (", ".join(names) if big is not None else None)
    PMASK = Image.new("L", (PW, PH), 0); ImageDraw.Draw(PMASK).rounded_rectangle([0, 0, PW - 1, PH - 1], 10, fill=255)
    if big is None:
        panel = Image.new("RGB", (PW, PH), (239, 233, 222)); pd = ImageDraw.Draw(panel); lab = st.get("label") or ""
        fs = 110
        while fs > 50 and pd.textlength(lab, font=R.serif(500, fs, True)) > PW - 80: fs -= 4
        pd.text((PW // 2, PH // 2), lab, font=R.serif(500, fs, True), fill=R.INK, anchor="mm"); base.paste(panel, (PX, PY), PMASK)
    if place:
        tag = Image.new("RGBA", (PW, 60), (0, 0, 0, 0)); td = ImageDraw.Draw(tag); f = R.sans("SemiBold", 28)
        tw = min(PW - 40, td.textlength(place, font=f) + 36); td.rounded_rectangle([20, 8, 20 + tw, 56], 10, fill=(247, 244, 238, 235))
        td.text((38, 32), place, font=f, fill=R.INK, anchor="lm"); place_tag = tag
    else:
        place_tag = None
    card = st.get("chart") or st.get("card"); tc = None
    if card and dur > 10:
        cue = card.get("text") or (" ".join(x["label"] for x in card["items"]) if card.get("kind") in ("bars", "seats")
                                   else card.get("label", "") + " " + card.get("big", ""))
        tc = min(max(R.when_said(name, cue) or dur * 0.5, 5.0, dur * 0.35), dur - 4)
    pid = st.get("photo"); ph = R.PHOTOS.get(pid) if pid else None
    pf = R.ED / "photos" / f"use_{R.photo_safe(pid)}.jpg" if pid else None
    photo, credit, tp = None, None, None
    if ph and pf and pf.exists() and dur > 10:
        tp = max(5.0, R.when_said(name, ph["subject"]) or dur * 0.3)
        if tc is not None and tp > tc - 5: tp = max(5.0, tc - 7)
        if big is None: tp = 0.0
        if tp < dur - 4:
            try:
                photo = R.cover(Image.open(pf).convert("RGB"), int(PW * 1.1), int(PH * 1.1)); credit = R.photo_credit(ph, PW, PH)
            except Exception as ex:
                print(f"portrait: photo skipped in {name}: {ex!r}", flush=True); tp = None
        else:
            tp = None
    card_cache = {}
    def card_at(t):
        p = 1.0 if card.get("kind") in ("quote", "framing") else min(1.0, (t - tc) / 1.6)
        key = round(p, 2)
        if key not in card_cache: card_cache[key] = R.make_card(card, 620, 460, p).resize((PW, PH), Image.LANCZOS)
        return card_cache[key]
    BASE = np.array(base)
    def at(t):
        arr = BASE.copy(); panel, pin_xy = None, None
        if big is not None:
            e = 1 - (1 - min(1, t / 4.5)) ** 3; z = 1 + (zmax - 1.2) * e + 0.2 * max(0, t - 4.5) / max(1, dur - 4.5)
            bw, bh = big.size; cw, ch = bw / z, bh / z; bx, by = pin
            x0 = min(max(bx - cw / 2, 0), bw - cw); y0 = min(max(by - ch / 2, 0), bh - ch)
            panel = big.resize((PW, PH), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))
            if has_pin: pin_xy = (int((bx - x0) * PW / cw), int((by - y0) * PH / ch))
            if place_tag is not None: panel.paste(place_tag, (0, PH - 76), place_tag)
        for t0, kind in ((tp, "photo" if photo is not None else None), (tc, "card" if card else None)):
            if t0 is None or kind is None or t < t0: continue
            try:
                if kind == "photo":
                    zz = 1 + 0.08 * min(1, (t - t0) / 8); iw, ih = photo.size; cw, ch = iw / zz, ih / zz
                    top = photo.resize((PW, PH), Image.BILINEAR, box=((iw - cw) / 2, (ih - ch) / 2, (iw + cw) / 2, (ih + ch) / 2))
                    top.paste(credit, (0, 0), credit)
                else:
                    top = card_at(t)
            except Exception as ex:   # a bad photo or card must never stop the video
                print(f"portrait: panel layer skipped in {name}: {ex!r}", flush=True); continue
            a = min(1.0, (t - t0) / 0.4)
            under = panel if panel is not None else Image.fromarray(arr[PY:PY + PH, PX:PX + PW])
            panel = top if a >= 1 else Image.blend(under, top, a)
            if a > 0.3: pin_xy = None
        if panel is not None:
            if pin_xy:
                dp = ImageDraw.Draw(panel); r = 8 + 26 * ((t % 1.6) / 1.6); x, y = pin_xy
                dp.ellipse([x - r, y - r, x + r, y + r], outline=R.ACC, width=3); dp.ellipse([x - 13, y - 13, x + 13, y + 13], fill=R.PAPER)
                dp.ellipse([x - 10, y - 10, x + 10, y + 10], fill=R.ACC)
            reg = Image.fromarray(arr[PY:PY + PH, PX:PX + PW]); reg.paste(panel, (0, 0), PMASK); arr[PY:PY + PH, PX:PX + PW] = np.array(reg)
        return arr
    return at


def sc_timeline(name, dur):
    from PIL import ImageDraw
    i = R.DOC_I; items = R.DOC["timeline"]["items"][:6]
    base = paper(); header(base); d = ImageDraw.Draw(base)
    d.text((PX, 310), "HOW WE GOT HERE", font=R.sans("Bold", 30), fill=R.ACC, anchor="ls")
    y = 330
    for ln in R.wrap(d, R.ST[i]["headline"], R.serif(600, 54), W - 2 * PX)[:3]:
        d.text((PX, y), ln, font=R.serif(600, 54), fill=R.INK); y += 62
    fs = 32
    while True:
        F = R.sans("Regular", fs); rows = []; yy = y + 50
        for it in items:
            ls = lines_fit(d, it["text"], F, W - 2 * PX - 70, 3); rows.append((yy, ls)); yy += 52 + len(ls) * int(fs * 1.3) + 26
        if yy <= BOTTOM or fs <= 24: break
        fs -= 2
    LX = PX + 14; appear = reveal_times(name, [it["text"] for it in items], 0.6, 0.8, dur)
    R.SFX.setdefault(name, [])
    states = []
    for k in range(len(items) + 1):
        im = base.copy(); dd = ImageDraw.Draw(im)
        if k: dd.line([LX, rows[0][0] - 10, LX, rows[k - 1][0] + 30], fill=R.INK, width=3)
        for j in range(k):
            ry, ls = rows[j]; last = j == len(items) - 1; col = R.ACC if last else R.INK
            dd.ellipse([LX - 11, ry + 4, LX + 11, ry + 26], fill=col)
            dd.text((LX + 50, ry + 30), items[j]["date"], font=R.serif(600, 42), fill=col, anchor="ls")
            for q, ln in enumerate(ls): dd.text((LX + 50, ry + 52 + q * int(fs * 1.3) + fs), ln, font=F, fill=R.INK, anchor="ls")
        states.append(np.array(im))
    return lambda t: states[sum(1 for a in appear if t >= a)].copy()


def sc_clips(name, dur):
    from PIL import Image, ImageDraw, ImageFilter
    C = R.DOC["clippings"]; items = C["items"][:6]
    base = Image.new("RGB", (W, H), R.DESK)
    vig = np.linspace(-1, 1, W)[None, :] ** 2 + np.linspace(-1, 1, H)[:, None] ** 2
    base = Image.fromarray((np.array(base).astype(np.float32) * (1 - 0.10 * np.clip(vig, 0, 1.6)[..., None])).astype(np.uint8))
    header(base); d = ImageDraw.Draw(base)
    d.text((PX, 310), "HOW IT WAS REPORTED", font=R.sans("Bold", 30), fill=R.ACC, anchor="ls")
    d.text((PX, 352), "Headlines as published", font=R.sans("Regular", 28), fill=R.SOFT, anchor="ls")
    CW = 465; gx = [PX, W - PX - CW]; rng = np.random.default_rng(7)
    def shadowed(img, ang):
        r = img.rotate(ang, resample=Image.BICUBIC, expand=True)
        sh = Image.new("RGBA", (r.width + 30, r.height + 30), (0, 0, 0, 0)); a = r.split()[3].point(lambda v: int(v * 0.28))
        sh.paste(Image.new("RGBA", r.size, (40, 30, 20, 255)), (16, 20), a); sh = sh.filter(ImageFilter.GaussianBlur(9))
        sh.alpha_composite(r, (0, 0)); return sh
    cards, colh = [], [400, 400]
    for k, it in enumerate(items):
        plain, marked, _ = R._clip_card(it["outlet"], it["headline"], it.get("mark"), CW)
        c = k % 2; ang = float(rng.uniform(-2.2, 2.2))
        cards.append(dict(plain=shadowed(plain, ang), marked=shadowed(marked, ang), x=gx[c] - 10, y=colh[c], mark=it.get("mark"), it=it))
        colh[c] += plain.height + 26
    scale = min(1.0, (BOTTOM - 170 - 400) / max(1, max(colh) - 400))   # squeeze the stack if six long headlines overflow
    if scale < 1:
        for c in cards:
            for key in ("plain", "marked"): c[key] = c[key].resize((int(c[key].width * scale), int(c[key].height * scale)), Image.LANCZOS)
            c["y"] = 400 + int((c["y"] - 400) * scale); c["x"] = PX - 10 if c["x"] < W // 2 else W - PX - c["plain"].width + 20
    appear = reveal_times(name, [c["it"]["outlet"] + " " + (c["mark"] or "") for c in cards], 0.8, 0.9, dur)
    nxt = C.get("next"); tn = R.when_said(name, nxt) if nxt else None
    BASE = base.convert("RGBA")
    def at(t):
        im = BASE.copy()
        for k, c in enumerate(cards):
            if t < appear[k]: continue
            g = min(1, (t - appear[k]) / 0.45); e = 1 - (1 - g) ** 3
            img = c["marked"] if c["mark"] and t >= appear[k] + 0.9 else c["plain"]
            if e < 1: img = img.copy(); img.putalpha(img.split()[3].point(lambda v: int(v * e)))
            im.alpha_composite(img, (c["x"], c["y"] + int(-40 * (1 - e))))
        if tn is not None and t >= tn:
            a = min(1, (t - tn) / 0.5); dd = ImageDraw.Draw(im); y0 = BOTTOM - 160
            dd.rectangle([0, y0, W, BOTTOM], fill=R.INK + (int(235 * a),))
            dd.text((PX, y0 + 50), "WHAT NEXT", font=R.sans("Bold", 26), fill=(255, 214, 205, int(255 * a)), anchor="ls")
            for q, ln in enumerate(lines_fit(dd, nxt, R.sans("Medium", 32), W - 2 * PX, 2)):
                dd.text((PX, y0 + 100 + q * 42), ln, font=R.sans("Medium", 32), fill=R.PAPER + (int(255 * a),), anchor="ls")
        return np.array(im.convert("RGB"))
    return at


def sc_outro(name, dur):
    from PIL import ImageDraw
    base = paper(); header(base); d = ImageDraw.Draw(base)
    m = R.mark(170); base.paste(m, (W // 2 - 85, 380), m)
    d.text((W // 2, 700), "Back tomorrow", font=R.serif(600, 100), fill=R.INK, anchor="ms")
    d.text((W // 2, 790), "This edition drew on reporting from", font=R.sans("Regular", 34), fill=R.SOFT, anchor="ms")
    d.text((W // 2, 890), f"{len(R.S['all_outlets'])} outlets", font=R.serif(600, 92), fill=R.ACC, anchor="ms")
    d.text((W // 2, 950), "around the world.", font=R.sans("Regular", 34), fill=R.SOFT, anchor="ms")
    d.text((W // 2, 1080), "isobar.news", font=R.serif(600, 52), fill=R.INK, anchor="ms")
    d.text((W // 2, 1140), "YouTube: @IsobarNews", font=R.sans("SemiBold", 36), fill=R.INK, anchor="ms")
    y = 1260
    for ln in R.wrap(d, R.S.get("credit", ""), R.sans("Regular", 26), W - 2 * PX)[:4]:
        d.text((W // 2, y), ln, font=R.sans("Regular", 26), fill=R.SOFT, anchor="ms"); y += 36
    arr = np.array(base)
    return lambda t: arr.copy()


def builder(name):
    if name == "00_cold": return sc_cold
    if name == "00_sting": return sc_sting
    if name == "01_intro": return sc_intro
    if name == "08a_radar": return sc_radar
    if name == "99_outro": return sc_outro
    if name.endswith("t_timeline"): return sc_timeline
    if name.endswith("c_clips"): return sc_clips
    if name.endswith("_story"): return lambda n, d: sc_story(int(n[:2]) - 2, n, d)
    raise ValueError(name)


def fade(arr, t, dur):
    f = min(1.0, t / 0.25, (dur - t) / 0.2)
    if f >= 1: return arr
    return (arr.astype(np.float32) * max(0, f) + PAPER.astype(np.float32) * (1 - max(0, f))).astype(np.uint8)


def encode(job):
    """One scene, rendered in its own process: exactly the frames the landscape render gave it."""
    name, start_f, nf, outdir = job
    dur = nf / FPS
    try:
        fn = with_captions(with_ask(builder(name)(name, dur), name, dur), name)
    except Exception as ex:   # a scene that cannot be built becomes plain paper with captions, never a failed video
        print(f"portrait: {name} fell back to plain paper: {ex!r}", flush=True)
        blank = PAPER.copy(); fn = with_captions(lambda t: blank.copy(), name)
    tmp = outdir / f"{name}.part.mp4"
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", str(tmp)], stdin=subprocess.PIPE)
    for f in range(nf):
        t = f / FPS; p.stdin.write(np.ascontiguousarray(fade(fn(t), t, dur)).tobytes())
    p.stdin.close(); assert p.wait() == 0, name
    tmp.replace(outdir / f"{name}.mp4"); print("portrait:", name, round(dur, 2), flush=True)
    return name


def main():
    global R, PAPER
    a = _ap().parse_args(); ed = Path(a.edition)
    sys.argv = ["render.py", str(ed), "--audio", a.audio, "--out", "unused.mp4"]
    from . import render as _r                         # maps, cards, photos, fonts, paper and the scene timings
    R = _r; PAPER = np.ascontiguousarray(R.PAPER_ARR.transpose(1, 0, 2))
    L = json.load(open(ed / f"scene_lengths_{a.audio}.json"))
    jobs, g = [], 0.0
    outdir = ed / f"portrait_{a.audio}"; outdir.mkdir(exist_ok=True)
    for name, d in L.items():
        s0, s1 = int(round(g * FPS)), int(round((g + d) * FPS)); jobs.append((name, s0, s1 - s0, outdir)); g += d
    if a.stills:
        (ed / "stills").mkdir(exist_ok=True)
        from PIL import Image
        for name, _, nf, _ in jobs:
            dur = nf / FPS; fn = with_captions(with_ask(builder(name)(name, dur), name, dur), name)
            t = min(dur - 1.0, 2.5) if name == "00_sting" else (dur - 1.0 if name == R.ENG.get("scene") else dur * 0.7)
            Image.fromarray(fn(t)).save(ed / "stills" / f"portrait_{name}.png")
        return
    todo = [j for j in jobs if not (outdir / f"{j[0]}.mp4").exists()]
    todo.sort(key=lambda j: -j[2])                     # longest scenes first keeps every core busy to the end
    with mp.get_context("fork").Pool(max(1, os.cpu_count() or 1)) as pool:
        for _ in pool.imap_unordered(encode, todo): pass
    (outdir / "list.txt").write_text("".join(f"file '{n}.mp4'\n" for n, *_ in jobs))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(outdir / "list.txt"), "-c", "copy", str(outdir / "v.mp4")], check=True)
    out = ed / a.out
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(outdir / "v.mp4"), "-i", str(ed / a.src), "-map", "0:v", "-map", "1:a",
                    "-c", "copy", "-shortest", "-movflags", "+faststart", str(out) + ".part.mp4"], check=True)
    os.replace(str(out) + ".part.mp4", out)
    print("portrait: wrote", out, flush=True)


if __name__ == "__main__":
    main()
