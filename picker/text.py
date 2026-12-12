"""Title normalization, genre canonicalization and a tiny Valve KeyValues (VDF) parser."""
import re
import unicodedata
from difflib import SequenceMatcher

_EDITION_WORDS = (r"game of the year|goty|definitive|enhanced|complete|deluxe|gold|ultimate|special|"
                  r"anniversary|collector'?s|digital|standard|premium|legendary|royal|extended|"
                  r"director'?s|platinum|champion|ultra|final|classic")
_EDITION_RE = re.compile(
    rf"\s*[:\-–—]?\s*(\(|\b)(the\s+)?(({_EDITION_WORDS})\s+)+(edition|cut|version)\)?\s*$", re.I)
_GOTY_RE = re.compile(r"\s*[:\-–—]?\s*\(?\b(goty|game of the year)\b\)?\s*$", re.I)
_DIRCUT_RE = re.compile(r"\s*[:\-–—]?\s*\bdirector'?s cut\b\s*$", re.I)
_MARKS_RE = re.compile(r"[™®©℗]")


def clean_title(title: str) -> str:
    """Display/search-friendly title: trademark symbols and edition suffixes removed."""
    t = _MARKS_RE.sub("", title or "").strip()
    for _ in range(2):
        t = _EDITION_RE.sub("", t)
        t = _GOTY_RE.sub("", t)
        t = _DIRCUT_RE.sub("", t)
    return t.strip(" -:–—") or (title or "").strip()


def norm_title(title: str) -> str:
    """Aggressively normalized key used to merge the same game across stores."""
    t = clean_title(title)
    ascii_t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    if len(ascii_t.strip()) >= max(1, len(t.strip()) // 2):
        t = ascii_t
    t = t.lower().replace("&", " and ")
    t = re.sub(r"[’'`]", "", t)
    t = re.sub(r"[^\w]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def similarity(a: str, b: str) -> float:
    a, b = norm_title(a), norm_title(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


_GENRE_MAP = {
    "role-playing (rpg)": "RPG", "role-playing": "RPG", "rpg": "RPG", "role playing": "RPG",
    "shooter": "Shooter", "fps": "Shooter", "first-person shooter": "Shooter",
    "action": "Action", "adventure": "Adventure", "strategy": "Strategy",
    "real time strategy (rts)": "Strategy", "turn based strategy (tbs)": "Strategy", "tactical": "Strategy",
    "real-time strategy (rts)": "Strategy", "turn-based strategy (tbs)": "Strategy", "open world": "Open World",
    "role-playing game": "RPG", "action-adventure": "Adventure", "shmup": "Shooter",
    "simulation": "Simulation", "simulator": "Simulation", "sport": "Sports", "sports": "Sports",
    "racing": "Racing", "puzzle": "Puzzle", "platform": "Platformer", "platformer": "Platformer",
    "indie": "Indie", "casual": "Casual", "arcade": "Arcade", "fighting": "Fighting",
    "hack and slash/beat 'em up": "Action", "point-and-click": "Adventure",
    "massively multiplayer": "MMO", "card & board game": "Card & Board", "music": "Music",
    "visual novel": "Visual Novel", "survival": "Survival", "horror": "Horror",
}


def canon_genre(g: str) -> str | None:
    if not g:
        return None
    k = g.strip().lower()
    if k in ("free to play", "early access", "utilities", "software", "design & illustration",
             "animation & modeling", "audio production", "video production", "web publishing",
             "education", "photo editing", "game development", "accounting", "movie", "documentary",
             "episodic", "short", "tutorial", "360 video", "nudity", "violent", "gore", "sexual content"):
        return None
    return _GENRE_MAP.get(k, g.strip().title() if g.islower() else g.strip())


# ---------------------------------------------------------------- VDF
_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|(//[^\n]*)')


def parse_vdf(text: str) -> dict:
    """Parses Valve's text KeyValues format into nested dicts (keys lower-cased)."""
    stack = [{}]
    key = None
    for m in _TOKEN.finditer(text):
        s, brace, comment = m.groups()
        if comment:
            continue
        if brace == "{":
            d = {}
            stack[-1][(key or "").lower()] = d
            stack.append(d)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            s = s.replace('\\"', '"').replace("\\\\", "\\")
            if key is None:
                key = s
            else:
                stack[-1][key.lower()] = s
                key = None
    return stack[0]
