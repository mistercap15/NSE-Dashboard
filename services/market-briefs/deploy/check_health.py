#!/usr/bin/env python3
"""Run with sudo on the droplet; verify loopback service without exposing key."""
import json
import urllib.request
from pathlib import Path
values = {}
for line in Path("/etc/bulldesk-briefs/env").read_text().splitlines():
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        values[key] = value
secret = values["MARKET_BRIEFS_SERVICE_SECRET"]
req = urllib.request.Request("http://127.0.0.1:8095/health", headers={"Authorization": "Bearer " + secret})
with urllib.request.urlopen(req, timeout=10) as response:
    result = json.load(response)
assert result["ok"] is True
print("Loopback service healthy. Target device enrolled:", result["deviceRegistered"])
