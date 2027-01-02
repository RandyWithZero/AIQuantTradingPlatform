"""Build a fresh, local index from pinned views and isolated replays."""

import argparse
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

WEB = Path(__file__).resolve().parents[1]
ROOT = WEB.parents[1]
COSTS = os.environ.get("HUB_PROFILE") == "costs"
COST_VIEW = "9cd3b87415788ce670a778196bb54b142a271e0dc468772588f071bd382a6603"
VIEWS = {
    "backtest": "cb4a4b5998256c88db59d3157f703e41951dd75b2f82a299691e44ce5f43f309",
    "overnight": "ac90b44a0ecc126dd9e3337be347b2e91ba68eec33c7dab830e195ab1c3bd35e",
    "option_replay": "12213daa4cfd739a01c3c3e333d3b01a1dbbe5898925de7e02ed38becd5db14e",
}
REPORTS = (*VIEWS, "half_day", "split", "comparison")


def day_body(body):
    # The hub owns the immutable snapshot, slot checks and explicit skip state.
    # Keep #107's per-book validation and both render paths unchanged.
    start = body.index("  const current = market?.currency")
    body = (body[:start] + "  const selected = market?.currency === currency && market.scenarios?.[scenario]\n"
            + body[body.index("  const data = isDelisting", start):])
    start = body.index("  const missing = report &&")
    body = body[:start] + "  const missing = t('Market data missing')\n" + body[body.index("  return <section", start):]
    start = body.index("  // Read once per render")
    body = body[:start] + body[body.index("  const t = key =>", start):]
    for arg in ("key", "'settled'", "'unknown'"):
        handler = "onClick={() => select(" + arg + ")}"
        if body.count(handler) != 1:
            raise ValueError("unexpected daily scenario handler")
        body = body.replace(handler, "onClick={() => canSelectScenario() && select(" + arg + ")}")
    return body


def cost_body(body):
    # #48 already supplies report to Market. Remove its standalone DOM reader
    # and use the hub's verified snapshot for both interaction types.
    body = body[:body.index("function readReport(")] + body[body.index("function Utc("):]
    for old, new in (
        ("  // Read once per interaction for both markets, including language changes.\n"
         "  const report = readReport()\n", ""),
        ("select({scenario:key,cost})", "canSelectScenario() && select({scenario:key,cost})"),
        ("select({scenario,cost:level})", "canSelectScenario() && select({scenario,cost:level})"),
    ):
        if body.count(old) != 1:
            raise ValueError("unexpected cost view handler or reader")
        body = body.replace(old, new)
    return body


def component(name, raw, costs=COSTS):
    """The draft apps have no exports. Adapt only their pinned mounting code."""
    tiered = costs and name == "overnight"
    if sha256(raw).hexdigest() != (COST_VIEW if tiered else VIEWS[name]):
        raise ValueError(f"{name}: unexpected view revision")
    source = raw.decode()
    # Drop standalone root, storage and DOM reads. Keep the original App body,
    # scenarios, tables and formatting. The hub owns the single language bar.
    imports, body = source.split("\n\n", 1)
    imports = "\n".join(line for line in imports.splitlines() if line.startswith("import {"))
    start = "function Movement" if name == "option_replay" else "const routes"
    body = body[body.index(start):body.index("\nfunction render(")]
    header = body[body.index("    <header>"):body.index("    <main>")]
    body = body.replace(header, "")
    if name == "option_replay":
        body = body.replace("function App(", "export function App(")
    else:
        body = (body.replace("function App({locale})", "export function App({locale, report, market, canSelectScenario})")
                .replace("routes.map(", "routes.filter(([id]) => id === market+'-S').map("))
        if name == "backtest":
            body = day_body(body)
        elif tiered:
            body = cost_body(body)
        else:
            click = "onClick={() => select(key)}"
            if body.count(click) != 1:
                raise ValueError(f"{name}: unexpected scenario handler")
            body = (body.replace(click, "onClick={() => canSelectScenario() && select(key)}")
                    .replace("function Market({route,", "function Market({report, route,")
                    .replace("<Market key=", "<Market report={report} key="))
    if name == "overnight":
        anchor = '      <div className="markets">'
        if body.count(anchor) != 1:
            raise ValueError("unexpected overnight layout")
        body = body.replace("market, canSelectScenario})", "market, canSelectScenario, comparison})")
        level = "cost" if tiered else "1"
        body = body.replace(anchor, "      {comparison(scenario," + level + ")}\n" + anchor)
        body += "export const selectCost = " + ("selectedPair" if tiered else "null") + "\n"
    if name == "backtest":
        body += ("export function Bar({locale, preference, render}) {\n"
                 "  const t = key => reportText(locale, key)\n  return (\n" + header + "  )\n}\n")
    return imports + "\n\n" + body


def prepare(name):
    web = ROOT / name / "apps/web"
    # Exclusive even for a skipped report. Never inspect an old dist directory.
    (web / "dist").mkdir()
    (web / "dist" / name).mkdir()
    src, dst = web / name, WEB / name
    dst.mkdir()
    view = component(name, (src / "app.jsx").read_bytes())
    (dst / "view.jsx").write_text(view, encoding="utf-8")
    for filename in ("messages.json", "locale.mjs"):
        copyfile(src / filename, dst / filename)
    if name == "backtest":
        copyfile(src / "delisting.mjs", dst / "delisting.mjs")
    if name == "option_replay":
        copyfile(src / "history.mjs", dst / "history.mjs")
    if name == "overnight" and COSTS:
        copyfile(src / "results.mjs", dst / "results.mjs")
    css = (src / "style.css").read_text(encoding="utf-8")
    if name != "backtest":
        css = "@scope (." + name + ") {\n" + css + "\n}\n"
    (dst / "style.css").write_text(css, encoding="utf-8")


def generate(name):
    # A distinct interpreter and working directory per backend version.
    if name == "comparison":
        raw = subprocess.check_output([sys.executable, "-I", "-B", WEB / "report_hub/replay_rows.py"],
                                      cwd=ROOT / "overnight", text=True)
        if "<" in raw or not isinstance(json.loads(raw), dict):
            raise ValueError("invalid comparison")
        return raw.strip()
    job = ROOT / name
    if name not in VIEWS:
        subprocess.run([sys.executable, "-I", "-B", WEB / "report_hub/session_report.py"],
                       cwd=job, check=True)
        return (job / "report.json").read_text(encoding="utf-8")
    subprocess.run([sys.executable, "-B", "-m", f"apps.web.{name}.generate"], cwd=job, check=True)
    path = job / "apps/web/dist" / name / "index.html"
    key = "replay" if name == "option_replay" else "report"
    tag = f'<script id="{key}" type="application/json">'
    _, content = path.read_text(encoding="utf-8").split(tag)
    raw, end, _ = content.partition("</script>")
    if not end or "<" in raw or not isinstance(json.loads(raw), dict):
        raise ValueError(f"{name}: invalid report")
    return raw


def document(results):
    # Only an explicit skip can yield null. A failed child aborts publication.
    plan, slots = {}, []
    for name in REPORTS:
        raw = results[name]
        plan[name] = None if raw is None else sha256(raw.encode()).hexdigest()
        if raw is not None:
            slots.append(f'<script type="application/json" id="{name}">{raw}</script>')
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuantLab · 离线报告</title>
<link rel="stylesheet" href="app.css">
</head>
<body>
<div id="app">报告尚未加载</div>
<script type="application/json" id="plan">{json.dumps(plan)}</script>
{chr(10).join(slots)}
<script defer src="app.js"></script>
</body>
</html>
"""


def collect(skipped):
    if "overnight" in skipped:
        skipped = set(skipped) | {"comparison"}
    return document({name: None if name in skipped else generate(name) for name in REPORTS})


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--skip", choices=REPORTS, action="append", default=[])
    args = parser.parse_args()
    for name in VIEWS:
        prepare(name)
    page = collect(args.skip)
    with (WEB / "dist/index.pending").open("x", encoding="utf-8") as out:
        out.write(page)


if __name__ == "__main__":
    main()
