"""Attach the slider at the single composer call site in the official web build."""
import hashlib
import json
from pathlib import Path
import re
import sys

here = Path(__file__).parent
client = Path(sys.argv[1])
chunk, = (client / "assets").glob("ChatView-*.js")
source = chunk.read_text()
# Capture Vite's identifiers instead of assuming they are stable across releases.
ident = r"[\w$]+"
call = re.compile(
    rf"\(0,({ident})\.jsx\)\(({ident}),(\{{\.\.\.{ident},\.\.\.{ident},onInstanceModelChange:{ident}\}})\)"
)
if len(call.findall(source)) != 1 or "onProviderModelSelect:" not in source:
    raise SystemExit("T3 composer picker changed. Review the preset integration before updating.")
source = call.sub(r"homelabPicker(\1.jsx,\2,\3)", source)
source += "\n" + (here / "picker.js").read_text()
digest = hashlib.sha256(source.encode()).hexdigest()[:16]
replacement = chunk.with_name(f"HomelabChat-{digest}.js")
replacement.write_text(source)
# The upstream chunks are immutable for a year. Redirect imports before any
# module loads, including cached imports and references between lazy chunks.
url = "/assets/" + chunk.name
target = "/assets/" + replacement.name
mapping = json.dumps({"imports": {url: target}})
index = client / "index.html"
html = index.read_text()
assert html.count("<head>") == 1 and 'type="importmap"' not in html
css = (here / "picker.css").read_text()
html = html.replace("<head>", f'<head>\n<script type="importmap">{mapping}</script>\n<style>{css}</style>')
index.write_text(html)
