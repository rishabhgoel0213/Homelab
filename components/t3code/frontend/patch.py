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
# Forward an optional override through the composer's two-argument adapter.
# Apply it to T3's resolved options before validation and its single draft write.
def replace_once(pattern, replacement):
    global source
    source, count = re.subn(pattern, replacement, source)
    if count != 1:
        raise SystemExit("T3 model selection changed. Review the effort integration.")


replace_once(
    rf"\(({ident}),({ident})\)=>\{{({ident})\(null\),({ident})\(\1,\2\)\}}(?=.{{0,240}}onInstanceModelChange:)",
    r"(\1,\2,homelabOptions)=>{\3(null),\4(\1,\2,homelabOptions)}",
)
# The native callback skips an already-selected model. An effort-only change
# must still go through, preserving its other options (e.g. service tier).
same = re.search(
    rf"if\(!({ident})\|\|((?:{ident})==={ident}&&({ident})\.instanceId==={ident}&&\3\.model===\1)"
    rf"\)\{{[^{{}}]*?({ident})\?\.focusComposer[^{{}}]*?\}}let {ident}={ident}\.getState\(\)\.stickyOptionsByModelByProvider",
    source,
)
if not same:
    raise SystemExit("T3 same-model guard changed. Review the effort integration.")
model, condition, selection, options = same.groups()
source = source[:same.start(2)] + f"!{options}?.homelabEffort&&" + source[same.start(2):]
replace_once(
    rf"({ident}\({ident}\({ident},{re.escape(model)},)({ident})(\),{ident}\?\.driver,{ident}\?\.models\.find\({ident}=>{ident}\.slug==={re.escape(model)}\)\?\.capabilities\))",
    lambda m: (m[1] + f"homelabEffortOptions({options}?.homelabEffort,"
               f"{condition}?{selection}.options:undefined,{m[2]})" + m[3]),
)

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
keys = (here / "keys.js").read_text()
html = html.replace("<head>", f'<head>\n<script type="importmap">{mapping}</script>\n<style>{css}</style><script>{keys}</script>')
index.write_text(html)
