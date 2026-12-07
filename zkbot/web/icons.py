"""One set of line icons for the whole app (no emoji anywhere).

24 px grid, stroke = currentColor, round caps/joins, drawn in the style of Lucide (ISC
licence; several shapes are Lucide's, the rest drawn to match). Use `icon("bed")` in templates.
"""

from __future__ import annotations

from markupsafe import Markup

P = {
    # ---- app UI -------------------------------------------------------------------------
    "bell": '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2.2 2.2 0 0 0 4 0"/>',
    "logout": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
    "monitor": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "chev": '<path d="m9 18 6-6-6-6"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-4.3-4.3"/>',
    "user": '<circle cx="12" cy="8.5" r="4"/><path d="M4 20.5c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "home": '<path d="M4 11 12 4l8 7"/><path d="M6 10v9h12v-9"/>',
    "chart": '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M8 17v-5M13 17V8M18 17v-8"/>',
    "wallet": '<path d="M19 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0 0 4h14a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2"/><path d="M3 5v14a2 2 0 0 0 2 2h14a1 1 0 0 0 1-1v-4"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "users": '<circle cx="9" cy="8" r="3.2"/><path d="M3.5 19a5.5 5.5 0 0 1 11 0"/><path d="M16 5.2a3 3 0 0 1 0 5.6M17.5 14a5 5 0 0 1 3 5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "zap": '<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/>',
    "key": '<path d="M2.6 17.4A2 2 0 0 0 2 18.8V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.2a2 2 0 0 0 1.4-.6l.8-.8a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r=".5"/>',
    "pin": '<path d="M20 10c0 5-5.5 10.2-7.4 11.8a1 1 0 0 1-1.2 0C9.5 20.2 4 15 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>',
    "camera": '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3z"/><circle cx="12" cy="13" r="3"/>',
    "chat": '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22z"/>',
    "book": '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
    "note": '<path d="M5 4h10l4 4v12H5z"/><path d="M15 4v4h4M8 12h8M8 16h6"/>',
    "paw": '<circle cx="11" cy="4" r="2"/><circle cx="18" cy="8" r="2"/><circle cx="20" cy="16" r="2"/><path d="M9 10a5 5 0 0 1 5 5v3.5a3.5 3.5 0 0 1-6.8 1C6.5 17.5 4.5 16.8 4.5 16.8A3.5 3.5 0 0 1 5.5 10z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M6.3 17.7l-1.4 1.4M19.1 4.9l-1.4 1.4"/>',
    "refresh": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    "pencil": '<path d="M21.2 6.8a1 1 0 0 0-4-4L3.8 16.2a2 2 0 0 0-.5.8L2 21.4a.5.5 0 0 0 .6.6L7 20.7a2 2 0 0 0 .8-.5z"/>',
    "shuffle": '<path d="m18 14 4 4-4 4"/><path d="m18 2 4 4-4 4"/><path d="M2 18h2a4 4 0 0 0 3.3-1.7l5.4-7.6A4 4 0 0 1 16 7h6"/><path d="M2 6h2a4 4 0 0 1 3.6 2.2"/><path d="M22 18h-6a4 4 0 0 1-3.3-1.8l-.4-.4"/>',
    "pause": '<rect x="14" y="4" width="4" height="16" rx="1"/><rect x="6" y="4" width="4" height="16" rx="1"/>',
    "play": '<path d="M6 4l14 8-14 8z"/>',
    "trash": '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
    "send": '<path d="M4 12l16-8-6 16-2-7z"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>',
    "wrench": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.1-3.1a1 1 0 0 1 1.6.3 6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9 1 1 0 0 1 .3 1.6z"/>',
    # ---- inventory --------------------------------------------------------------------------
    "package": '<path d="M11 21.7a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16V8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7z"/><path d="M12 22V12"/><path d="m3.3 7 7.7 4.7a2 2 0 0 0 2 0L20.7 7"/>',
    "coffee": '<path d="M10 2v2M14 2v2M6 2v2"/><path d="M16 8a1 1 0 0 1 1 1v8a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4V9a1 1 0 0 1 1-1h14a4 4 0 1 1 0 8h-1"/>',
    "beans": '<ellipse cx="8.5" cy="12" rx="4.5" ry="6.5" transform="rotate(-20 8.5 12)"/><path d="M6.5 7.5c2 2 1 6 3.5 9"/><ellipse cx="16.5" cy="11" rx="3.5" ry="5" transform="rotate(20 16.5 11)"/><path d="M15.2 7c1.6 1.5.8 4.6 2.6 7"/>',
    "capsule": '<path d="M6 10h12l-1.6 9.2a2 2 0 0 1-2 1.8H9.6a2 2 0 0 1-2-1.8z"/><path d="M4 10h16"/><path d="M8 10a4 4 0 0 1 8 0"/>',
    "tea": '<path d="M4 10h12v4a6 6 0 0 1-6 6h0a6 6 0 0 1-6-6z"/><path d="M16 11h1.5a2.5 2.5 0 0 1 0 5H16"/><path d="M10 10V6.5l2.5-2"/><rect x="11.5" y="2" width="3" height="3" rx=".5"/>',
    "sugar": '<rect x="3" y="12" width="8" height="8" rx="1"/><rect x="13" y="12" width="8" height="8" rx="1"/><rect x="8" y="3" width="8" height="8" rx="1"/>',
    "salt": '<path d="M8 10h8l-1.2 11H9.2z"/><path d="M8 10a4 4 0 0 1 8 0"/><path d="M11 5.5h.01M13 6h.01M12 7.5h.01"/>',
    "grinder": '<path d="M9 2h6v3H9z"/><path d="M8 5h8l-1 6 1 10H8l1-10z"/><path d="M9.5 11h5"/>',
    "oil": '<path d="M10 2h4v3h-4z"/><path d="M10 5 8 9v11a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2V9l-2-4"/><path d="M8 13h8"/>',
    "bottle": '<path d="M9 9h6l1 2.5V20a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2v-8.5z"/><path d="M11 9V5h4"/><path d="M12 2h-1v3"/><path d="M8 15h8"/>',
    "tablets": '<circle cx="8" cy="13" r="5"/><path d="M4.5 9.5l7 7"/><circle cx="17.5" cy="8.5" r="3.5"/><path d="M15 6l5 5"/>',
    "sponge": '<rect x="3" y="7" width="18" height="11" rx="2.5"/><path d="M7 11h.01M11 13.5h.01M15 11h.01M17.5 14.5h.01M8.5 15h.01M13 10h.01"/>',
    "roll": '<ellipse cx="7" cy="9" rx="4" ry="5"/><ellipse cx="7" cy="9" rx="1.2" ry="1.6"/><path d="M7 4h10a4 5 0 0 1 4 5v12h-10v-7"/>',
    "towel-roll": '<rect x="7" y="4" width="10" height="17" rx="2"/><path d="M5 4h14"/><path d="M12 2v2"/><path d="M7 9h10M7 16h10"/>',
    "trash-bag": '<path d="M9 7c-3 2-5 6-5 9a5 5 0 0 0 5 5h6a5 5 0 0 0 5-5c0-3-2-7-5-9"/><path d="M9 7h6"/><path d="M10 7 8.5 3.5M14 7l1.5-3.5"/>',
    "napkin": '<path d="M4 4h16v16H4z"/><path d="M4 4l16 16"/><path d="M20 4 12 12"/>',
    "soap": '<rect x="3" y="10" width="18" height="10" rx="4"/><circle cx="9" cy="5.5" r="1.8"/><circle cx="14.5" cy="4.5" r="1.2"/><path d="M7 15h6"/>',
    "shower": '<path d="m4 4 2.5 2.5"/><path d="M13.5 6.5a5 5 0 0 0-7 7"/><path d="M15 5 5 15"/><path d="M14 17v.01M10 16v.01M13 13v.01M16 10v.01M11 20v.01M17 14v.01M20 11v.01"/>',
    "cotton": '<circle cx="12" cy="12" r="8.5"/><path d="M8 10c1.5-1.5 6.5-1.5 8 0M8 14c1.5 1.5 6.5 1.5 8 0"/>',
    "washer": '<rect x="4" y="2" width="16" height="20" rx="2"/><circle cx="12" cy="13" r="5"/><path d="M8 6h.01M11 6h.01"/><path d="M10 14a2.5 2.5 0 0 0 4-1"/>',
    "spray": '<path d="M9 9h6v12a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1z"/><path d="M10 9V6h5l2 2"/><path d="M10 6V4h3"/><path d="M19 5h.01M21 3h.01M21 7h.01"/>',
    "window": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M12 3v18M3 12h18"/>',
    "bucket": '<path d="M4 8h16l-1.8 12.3A2 2 0 0 1 16.2 22H7.8a2 2 0 0 1-2-1.7z"/><path d="M6 8a6 4 0 0 1 12 0"/><path d="M5 13h14"/>',
    "toilet": '<path d="M6 2h7v8H6z"/><path d="M4 10h15a7 7 0 0 1-7 7h-1a7 7 0 0 1-7-7"/><path d="M9 17l-1 5h8l-1-5"/>',
    "gloves": '<path d="M18 11V6a2 2 0 0 0-4 0"/><path d="M14 10V4a2 2 0 0 0-4 0v2"/><path d="M10 10.5V6a2 2 0 0 0-4 0v8"/><path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.9-6-2.3l-3.6-3.6a2 2 0 0 1 2.8-2.8L7 15"/>',
    "sparkles": '<path d="M9.9 15.5A2 2 0 0 0 8.5 14l-6.1-1.6a.5.5 0 0 1 0-1L8.5 10A2 2 0 0 0 9.9 8.5l1.6-6.1a.5.5 0 0 1 1 0L14 8.5A2 2 0 0 0 15.5 10l6.1 1.5a.5.5 0 0 1 0 1L15.5 14a2 2 0 0 0-1.4 1.5l-1.6 6.1a.5.5 0 0 1-1 0z"/>',
    "bed": '<path d="M2 4v16"/><path d="M2 8h18a2 2 0 0 1 2 2v10"/><path d="M2 17h20"/><path d="M6 8v9"/>',
    "towel": '<path d="M3 4h18"/><path d="M6 4v14a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V4"/><path d="M6 15h12"/>',
    "towel-small": '<path d="M5 6h14"/><path d="M8 6v10a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2V6"/><path d="M8 14h8"/>',
    "mat": '<rect x="3" y="6" width="18" height="11" rx="2"/><path d="M6 17v2.5M10 17v2.5M14 17v2.5M18 17v2.5"/><path d="M7 11.5h10"/>',
    "pillow": '<path d="M4 7c3-2 13-2 16 0 1.4 3 1.4 7 0 10-3 2-13 2-16 0-1.4-3-1.4-7 0-10z"/><path d="M8 12h8"/>',
    "blanket": '<path d="M3 5h18v11H3z"/><path d="M3 16c0 2.2 1.8 3 4 3h14v-3"/><path d="M7 9h10"/>',
    "utensils": '<path d="M3 2v7a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2a5 5 0 0 0-5 5v6a2 2 0 0 0 2 2h3zm0 0v7"/>',
    "spoon": '<ellipse cx="12" cy="6.5" rx="4" ry="4.5"/><path d="M12 11v11"/>',
    "fork": '<path d="M8 2v6a4 4 0 0 0 8 0V2"/><path d="M12 2v6"/><path d="M12 12v10"/>',
    "knife": '<path d="M7 2c6 3 8 8 7 13h-4z"/><path d="M10 15v7"/>',
    "plate": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/>',
    "bowl": '<path d="M3 11h18a9 9 0 0 1-18 0z"/><path d="M8 21h8"/>',
    "mug": '<path d="M4 7h12v10a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4z"/><path d="M16 10h2a2.5 2.5 0 0 1 0 5h-2"/>',
    "wine": '<path d="M8 22h8"/><path d="M7 10h10"/><path d="M12 15v7"/><path d="M12 15a5 5 0 0 0 5-5c0-2-.5-4-2-8H9c-1.5 4-2 6-2 8a5 5 0 0 0 5 5z"/>',
    "glass": '<path d="M5.1 4.1A1 1 0 0 1 6.1 3h11.8a1 1 0 0 1 1 1.1l-1.7 16.1a2 2 0 0 1-2 1.8H8.8a2 2 0 0 1-2-1.8z"/><path d="M6 12a5 5 0 0 1 6 0 5 5 0 0 0 6 0"/>',
    "pan": '<circle cx="9" cy="13" r="6.5"/><path d="M15.5 13H22"/>',
    "pot": '<path d="M2 12h20"/><path d="M20 12v8a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-8"/><path d="m4 8 16-4"/><path d="m8.9 6.8-.5-1.8a2 2 0 0 1 1.5-2.4l1.9-.5a2 2 0 0 1 2.4 1.5l.5 1.8"/>',
    "board": '<rect x="3" y="6" width="15" height="12" rx="2"/><path d="M18 12h3.5"/>',
    "hanger": '<path d="M12 7.5a2 2 0 1 1 2-2"/><path d="M12 7.5v.5l9 7.3a1 1 0 0 1-.6 1.7H3.6a1 1 0 0 1-.6-1.7L12 8"/>',
    "flame": '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.4-.5-2-1-3-1-2.1-.2-4.1 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.2.4-2.3 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    "log": '<rect x="2" y="8" width="17" height="8" rx="4"/><ellipse cx="18.5" cy="12" rx="2.5" ry="4"/><path d="M6 12h7"/>',
    "match": '<path d="M5 19 16 8"/><circle cx="18" cy="6" r="2.5"/>',
    "bulb": '<path d="M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5"/><path d="M9 18h6"/><path d="M10 22h4"/>',
    "battery": '<rect x="2" y="7" width="16" height="10" rx="2"/><path d="M22 11v2"/><path d="M6 10v4M10 10v4"/>',
    "first-aid": '<rect x="3" y="6" width="18" height="14" rx="2"/><path d="M9 6V4h6v2"/><path d="M12 10v6M9 13h6"/>',
}

# What the admin can pick for their own items (key, Lithuanian label)
CHOICES = [
    ("package", "Dėžė"), ("bottle", "Buteliukas"), ("spray", "Purškiklis"), ("sponge", "Kempinė"),
    ("roll", "Rulonas"), ("soap", "Muilas"), ("washer", "Skalbimas"), ("bucket", "Kibiras"),
    ("sparkles", "Valymas"), ("coffee", "Kava"), ("tea", "Arbata"), ("mug", "Puodelis"),
    ("plate", "Lėkštė"), ("utensils", "Įrankiai"), ("pan", "Keptuvė"), ("pot", "Puodas"),
    ("glass", "Stiklinė"), ("wine", "Taurė"), ("bed", "Lova"), ("pillow", "Pagalvė"),
    ("blanket", "Antklodė"), ("towel", "Rankšluostis"), ("mat", "Kilimėlis"), ("hanger", "Pakaba"),
    ("bulb", "Lemputė"), ("battery", "Elementai"), ("flame", "Ugnis"), ("log", "Malkos"),
    ("first-aid", "Vaistinėlė"), ("key", "Raktai"),
]


def svg(name: str, cls: str = "") -> Markup:
    body = P.get(name) or P["package"]
    return Markup(f'<svg class="ic{(" " + cls) if cls else ""}" viewBox="0 0 24 24" aria-hidden="true">{body}</svg>')
