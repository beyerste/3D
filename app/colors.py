"""Ordnet Filamentfarben (#RRGGBB) einem Grundton zu, damit sich das Lager nach Farbe filtern lässt."""

import colorsys

# Reihenfolge in der Filterleiste, mit der Farbe des Punkts davor
COLOR_GROUPS = {
    "Weiß": "#FFFFFF",
    "Grau": "#9CA3AF",
    "Schwarz": "#111111",
    "Rot": "#DC2626",
    "Orange": "#F97316",
    "Gelb": "#FACC15",
    "Grün": "#16A34A",
    "Türkis": "#14B8A6",
    "Blau": "#2563EB",
    "Lila": "#7C3AED",
    "Rosa": "#F472B6",
    "Beige": "#E8D5B7",
    "Braun": "#7B4A2B",
}


def color_group(color: str) -> str:
    """Grundton einer Farbe, z. B. "#C12E1F" -> "Rot"."""
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, saturation, value = colorsys.rgb_to_hsv(r, g, b)
    hue *= 360
    chroma = max(r, g, b) - min(r, g, b)
    # Helle Cremetöne sind schon bei wenig Farbe erkennbar beige
    pale_warm = 15 <= hue < 70 and value > 0.75 and saturation < 0.4
    if value < 0.16 or chroma < (0.06 if pale_warm else 0.12):
        return "Schwarz" if value <= 0.22 else "Weiß" if value >= 0.88 else "Grau"
    if pale_warm:
        return "Beige"
    if 10 <= hue < 40 and value < 0.68 or 40 <= hue < 68 and value < 0.55:
        return "Braun"
    if hue < 15 or hue >= 345:
        return "Rosa" if saturation < 0.5 and value > 0.75 else "Rot"
    if hue < 40:
        return "Orange"
    if hue < 68:
        return "Gelb"
    if hue < 165:
        return "Grün"
    if hue < 195:
        return "Türkis"
    if hue < 250:
        return "Blau"
    if hue < 290 or value < 0.6:
        return "Lila"
    return "Rosa"
