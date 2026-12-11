"""Best-guess spoken/title language of a video (2-letter code) for the language filter.

Order: a non-Latin script in the title wins (uploaders often leave YouTube's language at 'en');
then YouTube's own audio/default language; then a few fencing words in a Latin-script title.
"""
from __future__ import annotations

import re

_KANA = re.compile(r"[぀-ヿ]")
_HANGUL = re.compile(r"[가-힯]")
_HAN = re.compile(r"[一-鿿]")
_CYR = re.compile(r"[Ѐ-ӿ]")
_UKR = re.compile(r"[іїєґІЇЄҐ]")
_GREEK = re.compile(r"[Ͱ-Ͽ]")
_HEBREW = re.compile(r"[֐-׿]")
_ARABIC = re.compile(r"[؀-ۿ]")
_THAI = re.compile(r"[฀-๿]")

# words that only show up in one language's fencing titles
_WORDS = [
    ("fr", r"\b(escrime|[ée]p[ée]iste|championnats?|coupe du monde|tireurs?|le[çc]on)\b"),
    ("it", r"\b(scherma|spadisti|spada|sciabola|fioretto|campionati|giornata|lezione|assoluti)\b"),
    ("es", r"\b(esgrima|espada masculina|campeonato|lecci[óo]n|espadista)\b"),
    ("pt", r"\b(esgrima|espada masculina|campeonato brasileiro|aula de)\b"),
    ("de", r"\b(fechten|degen herren|meisterschaft|fechter|lektion)\b"),
    ("pl", r"\b(szermierka|szpada|mistrzostwa|lekcja)\b"),
    ("hu", r"\b(v[íi]v[áa]s|p[áa]rbajt[őo]r|bajnoks[áa]g)\b"),
    ("nl", r"\b(schermen|degen heren|kampioenschap)\b"),
    ("sv", r"\b(f[äa]ktning|v[äa]rja)\b"),
    ("fi", r"\b(miekkailu|kalpa)\b"),
    ("cs", r"\b(šerm|kord mu[žz]i)\b"),
    ("ro", r"\b(scrim[ăa]|spadă|campionatul)\b"),
    ("tr", r"\b(eskrim|kılıç)\b"),
    ("en", r"\b(fencing|epee lesson|world cup|championships?|grand prix|footwork|tutorial|how to)\b"),
]
_WORDS_RE = [(code, re.compile(p, re.I)) for code, p in _WORDS]


def guess_lang(title: str | None, yt_lang: str | None = None, desc: str | None = None) -> str | None:
    t = title or ""
    if _KANA.search(t):
        return "ja"
    if _HANGUL.search(t):
        return "ko"
    if _CYR.search(t):
        return "uk" if _UKR.search(t) else "ru"
    if _HAN.search(t):
        return "zh"
    for code, rx in (("el", _GREEK), ("he", _HEBREW), ("ar", _ARABIC), ("th", _THAI)):
        if rx.search(t):
            return code
    if yt_lang:
        base = yt_lang.split("-")[0].split("_")[0].lower()
        if re.fullmatch(r"[a-z]{2,3}", base) and base not in ("zxx", "und", "mul"):
            return base
    for text in (t, (desc or "")[:400]):
        for code, rx in _WORDS_RE:
            if rx.search(text):
                return code
    return None
