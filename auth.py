#!/usr/bin/env python3
"""One-time LinkedIn sign-in for linkedin-ads-mcp. Stores the token in ~/.linkedin-ads (or LINKEDIN_ADS_SECRETS_DIR), chmod 600.

Two ways in:

  auth.py --paste     Paste an access token made with the Developer Portal token generator
                      (https://www.linkedin.com/developers/tools/oauth/token-generator).
                      No redirect URL needed. This is the quick route.

  auth.py             Browser OAuth flow. Needs LINKEDIN_CLIENT_ID / LINKEDIN_CLIENT_SECRET in
                      linkedin.env and the redirect URL below added on the app's Auth tab.

Access tokens last 60 days. A refresh token is only returned to some apps; when there is none,
re-run this script when the token expires.
"""
import getpass
import http.server
import json
import os
import secrets
import sys
import time
import urllib.parse
import webbrowser

import requests
from dotenv import load_dotenv

SEC = os.path.expanduser(os.environ.get("LINKEDIN_ADS_SECRETS_DIR", "~/.linkedin-ads"))
load_dotenv(f"{SEC}/linkedin.env")
os.makedirs(SEC, mode=0o700, exist_ok=True)
try:
    os.chmod(SEC, 0o700)  # tighten a folder that already existed, too
except PermissionError:
    print(f"Warning: can't set {SEC} to 0700 (not your folder?). Make sure only you can read it.")
OUT = f"{SEC}/linkedin_token.json"
REDIRECT = os.environ.get("LINKEDIN_REDIRECT_URI", "http://localhost:8765/callback")
SCOPES = os.environ.get("LINKEDIN_SCOPES", "r_ads r_ads_reporting")
SIXTY_DAYS = 60 * 24 * 3600


def save(tok: dict) -> None:
    tmp = f"{OUT}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # private from creation
    with os.fdopen(fd, "w") as fh:
        json.dump(tok, fh)
    os.replace(tmp, OUT)  # atomic swap
    days = int((tok["expires_at"] - time.time()) / 86400)
    print(f"Token stored at {OUT} (about {days} days left; refresh token: "
          f"{'yes' if tok.get('refresh_token') else 'no'}).")


if "--paste" in sys.argv:
    if sys.stdin.isatty():
        token = getpass.getpass("Paste the LinkedIn access token (input hidden): ").strip()
    else:
        # No terminal (e.g. Claude Code's `!` prompt): ask with a hidden macOS dialog instead.
        import subprocess
        token = subprocess.run(
            ["osascript", "-e", 'text returned of (display dialog "Paste the LinkedIn access token" '
             'default answer "" with hidden answer)'],
            capture_output=True, text=True).stdout.strip()
    if not token:
        raise SystemExit("No token entered.")
    if any(c.isspace() for c in token) or len(token) < 100:
        # Real tokens are long and have no spaces. The usual culprit: the clipboard still held
        # the command you just copied, so that got pasted instead of the token.
        raise SystemExit("That doesn't look like a LinkedIn token (too short or has spaces). "
                         "Copy the token from the generator page, then run this again. Nothing was saved.")
    # The generator does not hand over the expiry, so assume the standard 60 days from now.
    save({"access_token": token, "expires_at": time.time() + SIXTY_DAYS})
    raise SystemExit(0)

CLIENT_ID = os.environ.get("LINKEDIN_CLIENT_ID")
CLIENT_SECRET = os.environ.get("LINKEDIN_CLIENT_SECRET")
if not (CLIENT_ID and CLIENT_SECRET):
    raise SystemExit("Set LINKEDIN_CLIENT_ID and LINKEDIN_CLIENT_SECRET in linkedin.env, or use --paste.")

redirect = urllib.parse.urlparse(REDIRECT)
if redirect.hostname not in ("localhost", "127.0.0.1"):
    raise SystemExit("LINKEDIN_REDIRECT_URI must point at localhost.")

state = secrets.token_urlsafe(16)
auth_url = "https://www.linkedin.com/oauth/v2/authorization?" + urllib.parse.urlencode({
    "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT,
    "state": state, "scope": SCOPES}, quote_via=urllib.parse.quote)
print("Opening browser for LinkedIn sign-in…")
webbrowser.open(auth_url)

captured = {}


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 10  # a client that connects and sends nothing can't block the loop

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        # Only the real redirect counts: right path AND the state this run generated.
        # Anything else (a stray tab, a web page poking localhost) gets a 404 and is ignored.
        if url.path != redirect.path or not secrets.compare_digest(qs.get("state", ""), state):
            self.send_response(404)
            self.end_headers()
            return
        captured.update(qs)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Signed in. You can close this tab.")

    def log_message(self, *args):
        pass


# Loopback only; keep serving until the real callback arrives (stray requests get a 404).
server = http.server.HTTPServer(("127.0.0.1", redirect.port or 80), Handler)
server.timeout = 5
deadline = time.time() + 300
while not captured and time.time() < deadline:
    server.handle_request()
if not captured:
    raise SystemExit("No sign-in redirect within 5 minutes. Run auth.py again.")
if "code" not in captured:
    # Don't print the whole query: it can contain the authorization code.
    raise SystemExit(f"auth failed: {captured.get('error', 'state mismatch or no code')}: "
                     f"{captured.get('error_description', '')[:200]}")

r = requests.post("https://www.linkedin.com/oauth/v2/accessToken", data={
    "grant_type": "authorization_code", "code": captured["code"], "client_id": CLIENT_ID,
    "client_secret": CLIENT_SECRET, "redirect_uri": REDIRECT}, timeout=60)
if r.status_code != 200:
    raise SystemExit(f"token exchange failed ({r.status_code}): {r.text[:300]}")
res = r.json()
tok = {"access_token": res["access_token"],
       "expires_at": time.time() + res.get("expires_in", SIXTY_DAYS)}
if res.get("refresh_token"):
    tok["refresh_token"] = res["refresh_token"]
save(tok)
