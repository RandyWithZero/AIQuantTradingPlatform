"""Publish only the complete synthetic report returned by tools.option_replay."""

import json
import os
from html import escape
from pathlib import Path

from tools.option_replay.__main__ import report


def main():
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(key) != value for key, value in required.items()):
        raise SystemExit("SIMULATOR/A with both switches off required")

    data = report()  # Includes upstream prefix validation and temporary journal cleanup.
    if (data["environment"] != "SIMULATOR" or data["account_id"] != "A"
            or data["live_enabled"] is not False or data["allow_options"] is not False):
        raise ValueError("Invalid scope")
    layout = [("US-C", 4), ("US-P", 9), ("HK-C", 4), ("HK-P", 9)]
    for contract, (route, count) in zip(data["contracts"], layout, strict=True):
        ids = [row["event_id"] for row in contract["events"]]
        if contract["contract_id"] != route or ids != [f"{route}/{i+1}" for i in range(count)]:
            raise ValueError("Incomplete history")

    here = Path(__file__).resolve().parent
    zh = json.loads((here / "messages.json").read_text(encoding="utf-8"))
    payload = json.dumps(data, allow_nan=False, ensure_ascii=True).replace("<", "\\u003c")
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuantLab · {escape(zh["Option event replay"])}</title>
<link rel="stylesheet" href="app.css">
</head>
<body>
<div id="app">{escape(zh["Waiting for replay data"])}</div>
<script id="replay" type="application/json">{payload}</script>
<script defer src="app.js"></script>
</body>
</html>
"""
    with (here.parent / "dist/option_replay/index.html").open("x", encoding="utf-8") as out:
        out.write(html)


if __name__ == "__main__":
    main()
