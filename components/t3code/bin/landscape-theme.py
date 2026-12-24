"""Build the T3 theme paired with a landscape, using its sky as the canvas."""
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

ACCENTS = {
    "alpine-lake": "#99d6ed",
    "dusk": "#a9c5eb",
    "misty-islands": "#abd3dc",
    "moonlit-cape": "#c0bdff",
    "red-rock": "#efaec1",
    "river-bend": "#91d4ce",
    "spruce-valley": "#91d6bc",
    "wind-dunes": "#efbd99",
}

CSS = """
/* The thread list also inherits general surface and toolbar colors. */
html[data-theme-id] [data-app-sidebar] {
  --background:#000; --app-chrome-background:#000; --toolbar-background:#000;
  --card:#000; --surface-raised:#141414; --toolbar-control:#141414;
  --foreground:#ededed; --card-foreground:#ededed; --toolbar-foreground:#ededed;
  --muted:#181818; --muted-foreground:#aaa; --secondary-label:#aaa;
  --accent:#222; --accent-foreground:#fff; --secondary:#181818;
  --border:#242424; --input:#333; --ring:#bbb; --icon-muted:#aaa;
  background:#000!important;
}
[data-app-sidebar] .sidebar-stage-backdrop { display:none!important }
[data-slot="sidebar"],[data-slot="sidebar-inner"] { background:#000!important }
[data-slot="sidebar"]::before,[data-slot="sidebar"]::after,
[data-slot="sidebar-inner"]::before,[data-slot="sidebar-inner"]::after { background:none!important }
[data-workspace-area="conversation"] {
  background:var(--background) var(--theme-background-image,none) center / 100% 100% no-repeat!important
}
.messages-timeline-scroll { background:transparent!important }
[data-slot="composer-host"],[data-chat-composer-form],
[data-thread-details-card] { background-color:var(--card)!important }
.chat-markdown-codeblock { background-color:var(--code-background)!important }
[data-thread-terminal-drawer] { background:#000!important }
"""


def mix(base, tint, amount):
    a, b = bytes.fromhex(base[1:]), bytes.fromhex(tint[1:])
    return "#" + bytes(round(x + amount * (y - x)) for x, y in zip(a, b)).hex()


def theme(svg):
    sky = ElementTree.parse(svg).find("{http://www.w3.org/2000/svg}rect").attrib["fill"]
    accent = ACCENTS[svg.stem]

    def tint(amount):
        return mix(sky, accent, amount)

    ink = mix(sky, "#000000", 0.24)
    return {
        "version": 1,
        "name": "Dusk Rotation",
        "appearance": "dark",
        "canvas": sky,
        "accent": accent,
        "colors": {
            "sidebar": "#000000",
            "sidebarForeground": "#ededed",
            "sidebarMutedForeground": "#aaaaaa",
            "sidebarControlSurface": "#141414",
            "sidebarRowSelected": "#202020",
            "sidebarRowActive": "#1a1a1a",
            "sidebarRowHover": "#121212",
            "sidebarBorder": "#242424",
            "chrome": ink,
            "toolbar": sky,
            "toolbarBorder": tint(0.17),
            "toolbarControl": tint(0.08),
            "toolbarControlHover": tint(0.16),
            "surface": tint(0.06),
            "surfaceRaised": tint(0.09),
            "surfaceOverlay": tint(0.08),
            "messageSurface": tint(0.13),
            "secondary": tint(0.10),
            "muted": tint(0.08),
            "border": tint(0.19),
            "input": tint(0.24),
            "focus": accent,
            "codeBackground": ink,
            "terminalBackground": "#000000",
            "terminalCursor": accent,
            "text": mix("#ffffff", accent, 0.18),
            "textMuted": mix("#b5b5b5", accent, 0.28),
        },
        "css": CSS.strip(),
    }


if __name__ == "__main__":
    json.dump(theme(Path(sys.argv[1])), sys.stdout, indent=2)
