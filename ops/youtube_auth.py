"""One-off: let the render workflow upload to the @IsobarNews channel.

1. Download the OAuth client file from Google Cloud (APIs & Services > Credentials > your Desktop client > Download JSON).
2. Run, on your own computer:  python3 youtube_auth.py ~/Downloads/client_secret_XXXX.json
3. A browser opens: sign in, choose the @IsobarNews channel, allow access.
4. The script stores YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN as secrets on
   EmergentInventions/isobar-editions with the GitHub CLI (gh), so the token is never printed or pasted anywhere.
   Without gh it writes them to youtube_secrets.txt next to this script for you to add by hand, then delete.

Only the Python standard library is needed. Run it again if uploads ever fail with "invalid_grant".
"""
import http.server, json, os, secrets, shutil, subprocess, sys, threading, urllib.parse, urllib.request, webbrowser

REPO = "EmergentInventions/isobar-editions"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.force-ssl"


def main():
    if len(sys.argv) != 2: sys.exit(__doc__)
    c = json.load(open(os.path.expanduser(sys.argv[1])))
    c = c.get("installed") or c.get("web") or c
    cid, csec = c["client_id"], c["client_secret"]
    state, got = secrets.token_urlsafe(16), {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state: got.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
            ok = "code" in got
            self.wfile.write(("<h2>Done. You can close this tab.</h2>" if ok else f"<h2>Not authorised: {got.get('error', 'unknown')}</h2>").encode())
        def log_message(self, *a): pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H); redirect = f"http://127.0.0.1:{srv.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state})
    threading.Thread(target=srv.handle_request, daemon=True).start()
    print("Opening your browser to sign in. If it does not open, visit:\n" + url)
    webbrowser.open(url)
    while "code" not in got and "error" not in got: threading.Event().wait(0.5)
    srv.server_close()
    if "code" not in got: sys.exit(f"Not authorised: {got.get('error')}")
    data = urllib.parse.urlencode({"code": got["code"], "client_id": cid, "client_secret": csec,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    tok = json.load(urllib.request.urlopen("https://oauth2.googleapis.com/token", data))
    if "refresh_token" not in tok: sys.exit("Google returned no refresh token. Remove the app's access at myaccount.google.com/permissions and run again.")
    # which channel was chosen
    req = urllib.request.Request("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
                                 headers={"Authorization": "Bearer " + tok["access_token"]})
    items = json.load(urllib.request.urlopen(req)).get("items") or []
    print("Channel:", ", ".join(i["snippet"]["title"] + " " + i["snippet"].get("customUrl", "") for i in items) or "(none found)")
    vals = {"YT_CLIENT_ID": cid, "YT_CLIENT_SECRET": csec, "YT_REFRESH_TOKEN": tok["refresh_token"]}
    if shutil.which("gh"):
        for k, v in vals.items():
            subprocess.run(["gh", "secret", "set", k, "-R", REPO], input=v.encode(), check=True)
        print(f"Saved {', '.join(vals)} as secrets on {REPO}. Uploads start with the next render.")
    else:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "youtube_secrets.txt")
        with open(out, "w") as f: f.write("".join(f"{k}={v}\n" for k, v in vals.items()))
        os.chmod(out, 0o600)
        print(f"GitHub CLI not found. Add these three as repository secrets on {REPO} (Settings > Secrets and variables > Actions),\n"
              f"copying each value from {out}, then delete that file.")


if __name__ == "__main__":
    main()
