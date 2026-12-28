"""Check the repository deployment credential against the one configured user program."""
import base64
import http.client
import json
import os
import sys

account = os.environ.get("SITE_ACCOUNT")
token = os.environ.get("SITE_TOKEN")
if account != "zubayr" or not token:
    raise SystemExit("Site credential is not configured")
path = "/v1/site/1072305/"
auth = base64.b64encode(f"{token} account={account}:".encode()).decode()
conn = http.client.HTTPSConnection("api.alwaysdata.com", timeout=15)
conn.request("GET", path, headers={"Authorization": "Basic " + auth})
res = conn.getresponse()
print("Site read status", res.status)
if res.status != 200:
    sys.exit(0)
site = json.loads(res.read())
expected = ".runtime/rust-9e19c625b32a93d065189868edbb6ceff7fedcd5/start"
command = str(site.get("command", "")).strip().split()
valid = (site.get("id") == 1072305 and site.get("type") == "user_program"
         and not site.get("is_disabled") and bool(command)
         and any(command[0] == base + expected for base in ("", "./", "/home/zubayr/mediahub/"))
         and command[1:] in ([], ["serve"]))
print("Site user program matches pinned launcher", valid)
