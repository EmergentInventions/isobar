"""Upload an edition to YouTube (@IsobarNews): the landscape bulletin, then the four vertical clips as Shorts.

Runs inside the render workflow straight after each video is published to the GitHub release, so YouTube gets them in
the same order. Uses the files the render already writes: title.txt, description.txt (with chapters), thumbnail.png,
the .srt captions, and shorts/isobar-DATE-shortN.mp4 with its post text (first line = hook = Short title).

  python -m isobar.youtube ED bulletin --video isobar-DATE-draft.mp4
  python -m isobar.youtube ED shorts

Credentials (GitHub secrets): YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN (made once with ops/youtube_auth.py).
If they are missing the step says so and exits cleanly, so the render never fails because of YouTube.
Settings (GitHub repo variables, all optional):
  YT_PRIVACY        public (default), unlisted or private
  YT_HOLD_MINUTES   0 (default) = publish straight away; e.g. 30 = upload as scheduled, going public 30 min later
                    (a window to stop it in YouTube Studio)
  YT_ROUNDUP_HOURS  hours after the bulletin to publish clip 4, the Below the Radar roundup (default 4)
Every upload is recorded in ED/youtube.json; anything already there is never uploaded twice.
"""
import argparse, datetime as dt, json, os, re, sys, time
from pathlib import Path

import requests

API = "https://www.googleapis.com/youtube/v3"
UP = "https://www.googleapis.com/upload/youtube/v3"
NEWS = "25"   # YouTube category: News & Politics


def token():
    need = ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")
    if not all(os.environ.get(k) for k in need):
        return None
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"youtube: could not get an access token ({r.status_code}): {r.text[:300]}\n"
                 "If it says invalid_grant, the refresh token has expired or was revoked: run ops/youtube_auth.py again.")
    return r.json()["access_token"]


def clean(s, limit, nbytes=False):
    """YouTube rejects < and > in titles and descriptions; titles max 100 characters, descriptions 5000 bytes."""
    s = s.replace("<", "‹").replace(">", "›").strip()
    if nbytes:
        while len(s.encode()) > limit: s = s[: max(0, len(s) - 50)].rsplit("\n", 1)[0]
        return s
    if len(s) <= limit: return s
    return s[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def tags_for(ed):
    t = []
    try:
        t = list(json.load(open(ed / "editorial.json")).get("title_tags") or [])
    except Exception:
        pass
    t += ["Isobar News", "world news", "news today", "news summary"]
    out, total = [], 0
    for x in t:
        x = re.sub(r"[<>,]", "", x).strip()
        if x and x not in out and total + len(x) + 3 <= 480: out.append(x); total += len(x) + 3
    return out


def upload(tok, path, snippet, status, tries=6):
    """Resumable upload; survives dropped connections by asking YouTube how much arrived and carrying on from there."""
    size = path.stat().st_size; h = {"Authorization": f"Bearer {tok}"}
    r = requests.post(f"{UP}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={**h, "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Length": str(size),
                               "X-Upload-Content-Type": "video/mp4"}, json={"snippet": snippet, "status": status}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"upload start failed for {path.name} ({r.status_code}): {r.text[:500]}")
    url, start = r.headers["Location"], 0
    for k in range(tries):
        try:
            with open(path, "rb") as f:
                f.seek(start)
                r = requests.put(url, data=f, timeout=1800, headers={**h, "Content-Type": "video/mp4",
                                 "Content-Length": str(size - start), "Content-Range": f"bytes {start}-{size-1}/{size}"})
            if r.status_code in (200, 201): return r.json()
            if r.status_code not in (308, 500, 502, 503, 504): raise RuntimeError(f"upload failed for {path.name} ({r.status_code}): {r.text[:500]}")
        except requests.RequestException as ex:
            print(f"youtube: connection dropped ({ex!r}); resuming", flush=True)
        time.sleep(min(60, 2 ** k * 3))
        q = requests.put(url, headers={**h, "Content-Length": "0", "Content-Range": f"bytes */{size}"}, timeout=60)
        if q.status_code in (200, 201): return q.json()
        rng = q.headers.get("Range")
        start = int(rng.split("-")[1]) + 1 if rng else 0
    raise RuntimeError(f"upload of {path.name} did not finish after {tries} tries")


def set_thumbnail(tok, vid, png):
    r = requests.post(f"{UP}/thumbnails/set", params={"videoId": vid, "uploadType": "media"},
                      headers={"Authorization": f"Bearer {tok}", "Content-Type": "image/png"}, data=png.read_bytes(), timeout=120)
    if r.status_code != 200:
        msg = r.text[:300]
        hint = " (custom thumbnails need a phone-verified channel: youtube.com/verify)" if r.status_code == 403 else ""
        print(f"youtube: thumbnail not set ({r.status_code}){hint}: {msg}", flush=True); return False
    return True


def add_captions(tok, vid, srt, lang="en-GB"):
    meta = json.dumps({"snippet": {"videoId": vid, "language": lang, "name": "English"}})
    b = "isobar" + str(int(time.time()))
    body = (f"--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
            f"--{b}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + srt.read_bytes() + f"\r\n--{b}--".encode()
    r = requests.post(f"{UP}/captions", params={"uploadType": "multipart", "part": "snippet"},
                      headers={"Authorization": f"Bearer {tok}", "Content-Type": f"multipart/related; boundary={b}"}, data=body, timeout=120)
    if r.status_code != 200:
        print(f"youtube: captions not added ({r.status_code}): {r.text[:300]}", flush=True); return False
    return True


def check(tok, vid, wanted):
    """Report what YouTube actually did with the video (it can force uploads from unaudited apps to private)."""
    r = requests.get(f"{API}/videos", params={"part": "status", "id": vid}, headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    st = (r.json().get("items") or [{}])[0].get("status", {}) if r.ok else {}
    got = st.get("privacyStatus")
    if wanted == "public" and got == "private" and not st.get("publishAt"):
        print(f"youtube: WARNING {vid} is PRIVATE although public was asked for. YouTube may be locking uploads from this "
              "unaudited app to private; publish it by hand in YouTube Studio and see ops notes on the API audit.", flush=True)
    if st.get("rejectionReason") or st.get("failureReason"):
        print(f"youtube: WARNING {vid} problem: {st.get('rejectionReason') or st.get('failureReason')}", flush=True)
    return st


def status_for(publish_at=None):
    privacy = os.environ.get("YT_PRIVACY") or "public"
    hold = int(os.environ.get("YT_HOLD_MINUTES") or 0)
    now = dt.datetime.now(dt.timezone.utc)
    if publish_at is None and hold > 0 and privacy == "public":
        publish_at = now + dt.timedelta(minutes=hold)
    s = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True, "license": "youtube",
         "containsSyntheticMedia": (os.environ.get("YT_SYNTHETIC") or "false").lower() == "true"}
    if publish_at is not None and privacy == "public" and publish_at > now + dt.timedelta(minutes=2):
        s["privacyStatus"] = "private"; s["publishAt"] = publish_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return s


def comment(tok, vid, text):
    """Top-level comment as the channel (needs the youtube.force-ssl scope, which ops/youtube_auth.py asks for).
    The API cannot pin comments: pinning is one tap in YouTube Studio or the app. Returns the comment thread id or None."""
    ch = requests.get(f"{API}/channels", params={"part": "id", "mine": "true"}, headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    cid = ((ch.json().get("items") or [{}])[0].get("id")) if ch.ok else None
    if not cid:
        print(f"youtube: comment skipped, channel id not found ({ch.status_code})", flush=True); return None
    body = {"snippet": {"channelId": cid, "videoId": vid, "topLevelComment": {"snippet": {"textOriginal": text[:9000]}}}}
    r = requests.post(f"{API}/commentThreads", params={"part": "snippet"}, json=body,
                      headers={"Authorization": f"Bearer {tok}"}, timeout=60)
    if r.status_code != 200:
        print(f"youtube: comment not posted on {vid} ({r.status_code}): {r.text[:300]}", flush=True); return None
    print(f"youtube: comment posted on {vid}; PIN IT in YouTube Studio (Comments > ⋮ > Pin)", flush=True)
    return r.json()["id"]


def engage(ed):
    try: return json.load(open(ed / "script.json")).get("engage") or None
    except Exception: return None


def record(ed, key, info):
    f = ed / "youtube.json"; d = json.loads(f.read_text()) if f.exists() else {}
    d[key] = info; f.write_text(json.dumps(d, indent=2) + "\n")


def done(ed, key):
    f = ed / "youtube.json"
    return f.exists() and key in json.loads(f.read_text())


def bulletin(tok, ed, date, video):
    if done(ed, "bulletin"):
        print("youtube: bulletin already uploaded for", date, "(see youtube.json); not uploading again"); return
    v = ed / video
    title = clean((ed / "title.txt").read_text().strip(), 100)
    desc = (ed / "description.txt").read_text()
    if desc.strip().splitlines()[0].strip() == (ed / "title.txt").read_text().strip():   # the title opens the description file
        desc = desc.strip().split("\n", 1)[1].lstrip("\n")
    desc = clean(desc + "\n\nShorter takes: the Shorts tab on @IsobarNews.", 5000, nbytes=True)
    snippet = {"title": title, "description": desc, "tags": tags_for(ed), "categoryId": NEWS,
               "defaultLanguage": "en-GB", "defaultAudioLanguage": "en-GB"}
    st = status_for()
    res = upload(tok, v, snippet, st); vid = res["id"]
    print(f"youtube: bulletin uploaded https://youtu.be/{vid} ({st.get('publishAt') or st['privacyStatus']})", flush=True)
    info = {"id": vid, "url": f"https://youtu.be/{vid}", "file": video, "privacy": st["privacyStatus"],
            "publishAt": st.get("publishAt"), "uploaded": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    record(ed, "bulletin", info)   # recorded before the extras, so a failure below never causes a second upload
    png = ed / "thumbnail.png"
    info["thumbnail"] = set_thumbnail(tok, vid, png) if png.exists() else False
    srt = next(iter(sorted(ed.glob(f"{Path(video).stem}.srt"))), None) or next(iter(sorted(ed.glob(f"isobar-{date}*.srt"))), None)
    info["captions"] = add_captions(tok, vid, srt) if srt else False
    info["status"] = check(tok, vid, os.environ.get("YT_PRIVACY") or "public")
    eng = engage(ed)
    if eng and eng.get("comment"):
        info["comment"] = comment(tok, vid, eng["comment"])
    record(ed, "bulletin", info)


def shorts(tok, ed, date):
    f = ed / "youtube.json"; b = json.loads(f.read_text()).get("bulletin") if f.exists() else None
    base = dt.datetime.now(dt.timezone.utc)
    try: asks = {x["slot"]: (x.get("question") or x.get("ask") or "").strip() for x in json.load(open(ed / "editorial.json")).get("shorts") or []}
    except Exception: asks = {}
    if b and b.get("publishAt"): base = dt.datetime.fromisoformat(b["publishAt"].replace("Z", "+00:00"))
    for n in (1, 2, 3, 4):
        key, v, t = f"short{n}", ed / "shorts" / f"isobar-{date}-short{n}.mp4", ed / "shorts" / f"isobar-{date}-short{n}.txt"
        if done(ed, key): print(f"youtube: {key} already uploaded; skipping"); continue
        if not v.exists() or not t.exists(): print(f"youtube: {key} missing; skipping"); continue
        text = t.read_text().strip(); hook = text.splitlines()[0].strip()
        if n == 4: hook = "Below the Radar: " + hook[0].lower() + hook[1:] if hook else "Below the Radar"
        snippet = {"title": clean(hook, 100), "description": clean(text, 5000, nbytes=True), "tags": tags_for(ed),
                   "categoryId": NEWS, "defaultLanguage": "en-GB", "defaultAudioLanguage": "en-GB"}
        when = base + dt.timedelta(hours=float(os.environ.get("YT_ROUNDUP_HOURS") or 4)) if n == 4 else None
        st = status_for(when)
        try:
            res = upload(tok, v, snippet, st)
        except Exception as ex:
            print(f"youtube: {key} failed: {ex}", flush=True); continue
        vid = res["id"]
        print(f"youtube: {key} uploaded https://youtube.com/shorts/{vid} ({st.get('publishAt') or st['privacyStatus']})", flush=True)
        info = {"id": vid, "url": f"https://youtube.com/shorts/{vid}", "privacy": st["privacyStatus"],
                "publishAt": st.get("publishAt"), "status": check(tok, vid, os.environ.get("YT_PRIVACY") or "public"),
                "uploaded": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        record(ed, key, info)
        q = asks.get(n)
        if q:   # links are not clickable on Shorts, so the Short's own comment asks for comments, never a poll link
            info["comment"] = comment(tok, vid, f"Your say: {q} Tell us below."); record(ed, key, info)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("edition"); ap.add_argument("what", choices=["bulletin", "shorts"])
    ap.add_argument("--video", help="bulletin file inside ED (default isobar-DATE-draft.mp4)")
    a = ap.parse_args(); ed = Path(a.edition); date = ed.name
    tok = token()
    if tok is None:
        print("youtube: upload skipped (YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN secrets not set)"); return
    if a.what == "bulletin": bulletin(tok, ed, date, a.video or f"isobar-{date}-draft.mp4")
    else: shorts(tok, ed, date)


if __name__ == "__main__":
    main()
