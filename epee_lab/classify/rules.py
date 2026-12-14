"""Deterministic first-pass classification from title/description/channel.

Everything produced here is stored with source='rule' and a modest confidence, so that
AI analysis and human verification can override it. Nothing is guessed when no signal exists.
"""
from __future__ import annotations

import re
import unicodedata

from .. import db
from ..sources.fie import norm
from .lang import guess_lang

# ---------- weapon / gender ----------
EPEE = r"(?:[ée]p[ée]e|epee|spada|шпаг|degen|espada|エペ|重剑|重劍|에페)"
MEN = r"(?:\bmen'?s?\b|\bmale\b|\bhommes?\b|\bmasculin[ea]?\b|\bmaschile\b|\buomini\b|мужч\w*|\bherren\b|男子|남자)"
WOMEN = r"(?:\bwomen'?s?|ladies|\bfemale|femmes?|f[ée]minin[ea]?|femminile|donne|женщ\w*|damen|femenina|女子|여자)"
OTHER_WEAPON = r"(?:\bfoil\b|fleuret|fioretto|рапир|\bflorett|florete|フルーレ|\bsabre\b|saber|sciabola|сабл|säbel|サーブル)"
# FIE / USA Fencing event codes for other weapons or women's épée (FMI, SMI, WE, WTE, Div I WE ...)
OTHER_CODES = r"(?:\b(?:FMI|FMT|FWI|FWT|FFI|FFT|SMI|SMT|SWI|SWT|SFI|SFT|WTE|WEI|WET|EFI|EFT|MFT|MST|JWE|CWE|JWF|JMF|JWS|JMS|CWF|CMF|CWS|CMS|Y\d{2}[MW][FS]|Y\d{2}WE)\b|\b(?:WE|WF|WS|MF)\b(?=\s*(?:T\d|[-–]|Final|Semi|Round|Gold|Bronze|DE\b|Pool))|(?:Div\s*I+A?|NAC|JO|SN)\s+(?:WE|WF|WS|MF)\b)"
NON_FENCING = r"(?:kendo|剣道|archery|アーチェリー|scherma storica|\bhema\b|longsword|historical fencing|bowling|esports?)"
WHEELCHAIR = r"(?:wheelchair|fauteuil|carrozzina|para[ -]?fencing|車いす)"

ME_ZH = r"(?:男重|男子重[剑劍]|男子エペ|남자\s*에페)"
ME_CODES = r"(?:\bME\b|\bMEI\b|\bMET\b|\bMTE\b|\bEMI\b|\bEMT\b|\bY\d{2}ME\b|\bSME\b|\bJME\b|\bCME\b|\bMS\b(?=.*\bep))"

# ---------- kind ----------
LESSON = r"(?:lesson|le[cç]on|lezione|урок|lecci[oó]n|drill|exercise|exercice|esercizi|training|entra[iî]nement|allenamento|tutorial|how to|technique|footwork|warm[- ]?up|レッスン|練習|トレーニング|フットワーク|ドリル|稽古)"
TACTICS = r"(?:tough calls?|seconde? intention|second intention|decisions?|how .{0,20} works|analysis|analyse|analisi|breakdown|\btactics?\b|tactique|tattic|strategy|strat[ée]gie|explained|explain|commentary|review|разбор|тактик|解説|戦術|分析|考察)"
VS = r"(?:\s(?:v|vs|v\.|vs\.|VS|Vs|versus|contre|contro|против)\s|\s[-–—]\s(?=[A-ZÀ-Ý]{2,}))"
ROUND_PATTERNS = [
    (r"\b(?:bronze)\b|3位決定", "BRONZE"),
    (r"\b(?:semi[- ]?finals?|demi[- ]?finale?s?|semifinal[ei]?|полуфинал\w*)\b|準決勝", "SF"),
    (r"\b(?:quarter[- ]?finals?|quarts? de finale|quarti di finale|четвертьфинал\w*|table of 8|T8)\b|準々決勝", "QF"),
    (r"\b(?:gold medal|gold|finals?|finale|финал)\b|決勝", "F"),
    (r"\b(?:table of 16|T16|last 16|1/8)\b|ベスト16", "T16"),
    (r"\b(?:table of 32|T32|last 32|1/16)\b|ベスト32", "T32"),
    (r"\b(?:table of 64|T64|last 64)\b", "T64"),
    (r"\b(?:poules?|pools?)\b|予選プール", "POOL"),
    (r"\b(?:team|[ée]quipes?|squadra|команд\w*)\b|団体", "TEAM"),
]
LEVEL_PATTERNS = [
    (r"olympi|jeux olympiques|giochi olimpici|олимпи|五輪|オリンピック|tokyo 2020|paris 2024|rio 2016|london 2012|los angeles 2028", "OG"),
    (r"world championships?|championnats? du monde|campionat[io] mondial|mondiali|чемпионат мира|worlds\b|世界選手権|weltmeisterschaft", "WCH"),
    (r"\bjunior|cadet|\bU20\b|\bU17\b|ジュニア|カデ", "JR"),
    (r"grand prix|\bGP\b", "GP"),
    (r"world cup|coupe du monde|coppa del mondo|кубок мира|weltcup|ワールドカップ|\bWC\b", "WC"),
    (r"european championships?|championnats? d'europe|europei|чемпионат европы|asian championships?|アジア選手権|pan ?american|african championships?|zonal|european games|asian games|アジア大会", "ZONAL"),
    (r"全日本|インカレ|国体|国民スポーツ大会|高校総体|インターハイ|日本選手権|学生選手権|関東学生|関西学生|national championships?|\bNAC\b|summer nationals|championnats? de france|campionati italiani|first ?division|\bD1\b", "NATIONAL"),
]
LESSON_TOPICS = [
    (r"footwork|foot ?work|jeu de jambes|passi|フットワーク|足さばき", "footwork"),
    (r"distance|measure|mesure|misura|間合い|距離", "distance"),
    (r"toe ?touch|foot ?touch|foot ?shot|toe shot|touche au pied|piede|足突き|つま先", "foot_touch"),
    (r"wrist|hand ?shot|hand touch|arm shot|forearm|touche au bras|bras|手突き|小手|前腕", "hand_touch"),
    (r"fl[eè]che|freccia|フレッシュ", "fleche"),
    (r"\blunge\b|fente|affondo|ランジ|ファント", "lunge"),
    (r"parr(?:y|ies)|riposte|parade|parata|パラード|リポスト", "parry_riposte"),
    (r"prise de fer|\bbind\b|envelopment|\bcroisé|\bliement|剣取り|プリーズ", "prise_de_fer"),
    (r"counter[- ]?attack|stop hit|contre[- ]?attaque|contrattacco|カウンター", "counter"),
    (r"feint|feinte|finta|フェイント", "feint"),
    (r"french grip|poign[ée]e fran[cç]aise|フレンチ", "vs_french"),
    (r"left[- ]?hand|lefty|lefties|gaucher|mancino|左利き|サウスポー", "vs_lefty"),
    (r"tactic|strategy|time management|last minute|game plan|戦術|時間|試合運び|試合展開", "bout_tactics"),
    (r"private lesson|individual lesson|le[cç]on individuelle|lezione individuale|個人レッスン", "private_lesson"),
    (r"partner drill|pair drill|with partner|対人|相対練習|ペア", "partner_drill"),
    (r"strength|conditioning|fitness|physical|フィジカル|筋トレ", "fitness"),
    (r"mental|mindset|psycholog|メンタル", "mental"),
]

COUNTRY = r"\(([A-Z]{3})\)|\b([A-Z]{3})\b"


def _strip_accents(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


# FIE channel file-style titles: "20100403 wf chm Baku", "5032011 ms GP", "Rio 2015 WE GP", "FE M F Individual",
# "2018 Wuxi World Championships - MF Ind", "EW Team champion" (gender + weapon, or weapon + gender)
FIE_CODE = re.compile(r"(?<![A-Za-z])(ME|MF|MS|WE|WF|WS|EW)(?=[\s_]+(?i:gp|chm|chz|ind\w*|team|zone\w*|wch|wc|world|europe\w*|"
                      r"semi\w*|final\w*|podium|champion\w*|t\d+|\d))|\d{7,8}[\s_]+(me|mf|ms|we|wf|ws)[\s_]")
FIE_FE = re.compile(r"\bFE ([MW]) ([EFS])\b|\b([MFW]) ([EFS]) (?=Individual|Team)")


def fie_code(t: str) -> int | None:
    m = FIE_FE.search(t)
    if m:
        c = ((m.group(1) or m.group(3)).replace("F", "W")) + (m.group(2) or m.group(4))
    else:
        x = FIE_CODE.search(t)
        c = (x.group(1) or x.group(2)).upper() if x else ""
    if not c:
        return None
    return 1 if c in ("ME", "EM") else 0


def weapon_gender(text: str) -> tuple[int | None, float]:
    t = text
    fc = fie_code(t)
    if fc is not None:
        return fc, 0.9
    tl = _strip_accents(t.lower())
    if re.search(WHEELCHAIR, tl, re.I) or re.search(NON_FENCING, tl, re.I):
        return 0, 0.7
    has_epee = bool(re.search(EPEE, t, re.I) or re.search(EPEE, tl, re.I))
    has_other = bool(re.search(OTHER_WEAPON, tl, re.I))
    has_men = bool(re.search(MEN, tl, re.I))
    has_women = bool(re.search(WOMEN, tl, re.I))
    code_me = bool(re.search(ME_CODES, t))
    if re.search(OTHER_CODES, t) and not code_me and not (has_epee and has_men):
        return 0, 0.75
    if re.search(ME_ZH, t) and not has_women:
        return 1, 0.9
    if has_epee and has_men and not has_women and not has_other:
        return 1, 0.9
    if code_me and not has_women and not has_other:
        return 1, 0.7
    if (has_other and not has_epee) or (has_women and not has_men and has_epee):
        return 0, 0.85
    if has_epee and not has_women and not has_other:
        return None, 0.4   # épée but gender unknown → leave undecided for AI
    return None, 0.0


FOIL = r"(?:\bfoil\b|fleuret|fioretto|рапир|\bflorett|florete|フルーレ|花[剑劍]|플뢰레)"
SABRE = r"(?:\bsabre\b|\bsaber\b|sciabola|сабл|säbel|\bsable\b|サーブル|佩[剑劍]|사브르)"
EV_ZH = {"男重": "ME", "女重": "WE", "男花": "MF", "女花": "WF", "男佩": "MS", "女佩": "WS"}


def event_of(title: str, is_epee_men: int | None = None) -> str | None:
    """Weapon + gender of a video, for the search filter: 'ME', 'WF', … or the weapon alone ('E' / 'F' / 'S')
    when the gender is not said. None when no single weapon is named (several weapons, or none)."""
    if is_epee_men == 1:
        return "ME"
    t = title or ""
    m = FIE_FE.search(t)
    if m:
        return ((m.group(1) or m.group(3)).replace("F", "W")) + (m.group(2) or m.group(4))
    x = FIE_CODE.search(t)
    if x:
        c = (x.group(1) or x.group(2)).upper()
        return "WE" if c == "EW" else c
    for k, c in EV_ZH.items():
        if k in t:
            return c
    tl = _strip_accents(t.lower())
    ws = [w for w, rx in (("E", EPEE), ("F", FOIL), ("S", SABRE)) if re.search(rx, t, re.I) or re.search(rx, tl, re.I)]
    if len(ws) != 1:
        return None
    men, women = bool(re.search(MEN, tl, re.I)), bool(re.search(WOMEN, tl, re.I))
    g = "M" if men and not women else "W" if women and not men else ""
    if ws[0] == "E" and g == "M" and is_epee_men == 0:
        return "E"   # the analysis said it is not men's épée: don't trust the title
    return g + ws[0]


# live / piste streams of a competition (they say "commentary" but are bouts, not analysis)
STREAM = r"(?:commentary|daily|main) (?:feed|stream|steam)|commentary steam|\bpiste (?:red|blue|green|yellow|rouge|bleue|verte|jaune|\d)|" \
         r"\b(?:red|blue|green|yellow) piste|\bday ?\d+\b.*\b(?:piste|session|feed|finals?)\b|live ?stream"


# TV / newspaper / aggregator news channels (their clips are reports, not bouts or lessons)
NEWS_CHANNEL = (r"news|ニュース|報道|\bANN\b|\bJNN\b|\bFNN\b|\bNNN\b|共同通信|時事通信|産経|毎日新聞|朝日新聞|読売|日経|"
                r"中日新聞|新聞|arirang|euronews|reuters|\bAFP\b|\bBBC\b|\bCNN\b|wowkorea|yahoo|연합|뉴스|新闻|сми|вести|новости|noticias|notizie|nachrichten|actualit|telesur")
# reports about people rather than footage of fencing (any channel)
NEWS_TITLE = (r"会見|記者会見|県民栄誉賞|市民栄誉賞|凱旋|表敬|報告会|祝賀|パレード|press conference|"
              r"ニュース|news|速報|기자회견|뉴스")
# channels that re-post news as narration over photos / clips (trend, update, celebrity, "24h" aggregators)
NARRATION_CHANNEL = r"update|pulse|24h|24x7|速報|trend|viral|celebrity|star ?player|ふしぎ|話題|芸能|まとめ|gossip"
# what the video analysis writes for footage that is not a bout: photos, studio talk, narration
NARRATION_SUMMARY = r"静止画|スライドショー|ニュース|報じ|報道|トーク|会見|ナレーション|読み上げ|インタビュー(?:動画|映像)|試合映像(?:自体)?は(?:含まれ|ない)"
NEWS_KEEP = r"fenc|フェンシング|escrim|scherm|esgrim|fecht|击剑|펜싱|фехтов"   # a fencing channel that is called "… News"


def news_of(title: str, channel: str | None, duration_s: int | None) -> bool:
    """A news report: short clip from a news channel, or a press conference / hometown report from anyone.
    Full broadcasts of a bout by a news channel (10 min or more, no press conference) stay matches."""
    title, channel, d = title or "", channel or "", duration_s or 0
    if re.search(r"会見|press conference|기자회견", title, re.I):
        return True
    news_ch = re.search(NEWS_CHANNEL + "|" + NARRATION_CHANNEL, channel, re.I) and not re.search(NEWS_KEEP, channel, re.I)
    if news_ch:
        return d < 600
    return bool(re.search(NEWS_TITLE, title, re.I)) and d < 600


def kind_of(title: str, desc: str, hint: str | None) -> tuple[str, float]:
    tl = title.lower()
    if re.search(STREAM, tl, re.I):
        return "match", 0.7
    if re.search(LESSON, tl, re.I):
        return "lesson", 0.75
    if re.search(TACTICS, tl, re.I):
        return "tactics", 0.7
    if re.search(VS, title) or any(re.search(p, tl, re.I) for p, _ in ROUND_PATTERNS[:7]):
        return "match", 0.75
    if hint in ("lesson", "tactics", "match"):
        d = (desc or "").lower()
        if hint == "lesson" and re.search(LESSON, d, re.I):
            return "lesson", 0.55
        if hint == "tactics" and re.search(TACTICS, d, re.I):
            return "tactics", 0.5
        if hint == "match":
            return "match", 0.4
        if not d:  # no description available (e.g. oEmbed import): trust the search category weakly
            return hint, 0.4
    return "unknown", 0.0


def level_of(text: str) -> str | None:
    for p, lv in LEVEL_PATTERNS:
        if re.search(p, text, re.I):
            return lv
    return None


def round_of(text: str) -> str | None:
    for p, r in ROUND_PATTERNS:
        if re.search(p, text, re.I):
            return r
    return None


AGE_PATTERNS = [
    (r"\bvet(?:eran)?s?\b|\bV[4-8]0\b|\bV[1-4]\b|v[ée]t[ée]rans?|ベテラン|マスターズ", "VETERAN"),
    (r"\bcadets?\b|\bU17\b|\bCME\b|カデ", "CADET"),
    (r"\bjunior\b|\bjuniors\b|\bU20\b|\bJME\b|ジュニア|юниор\w*|\bM20\b", "JUNIOR"),
    (r"\bY1[024]\b|\bY8\b|\bU1[0-5]\b|\bM1[0-5]\b|youth|minime|小学|中学|少年|키즈|benjamin", "YOUTH"),
    (r"\bdiv(?:ision)?\s*(?:I|1|IA|II|2)\b|\bsenior|\bopen\b|シニア|一般|全日本選手権", "SENIOR"),
]
EXTRA_LEVEL_PATTERNS = [
    (r"\bNCAA\b|USACFC|インカレ|学生選手権|学生リーグ|\bBUCS\b|universiade|ユニバーシアード|university|college|大学", "UNIV"),
    (r"インターハイ|(?<![A-Za-z])IH(?![A-Za-z])|高校総体|高校選抜|全国中学|中学校|高校|high school|lyc[ée]e", "SCHOOL"),
    (r"satellite|サテライト|open international|tournoi international|torneo internazionale", "OTHER_INTL"),
    (r"\bROC\b|\bRJCC\b|\bRYC\b|\bSYC\b|\bRCC\b|regional|r[ée]gional|club|クラブ|県大会|市民|ブロック", "LOCAL"),
]
_FLAG = re.compile(r"([\U0001F1E6-\U0001F1FF]{2})")
_IOC_FROM_ISO2 = {"JP": "JPN", "FR": "FRA", "IT": "ITA", "HU": "HUN", "CH": "SUI", "UA": "UKR", "KR": "KOR", "CN": "CHN", "US": "USA",
                  "RU": "RUS", "DE": "GER", "EE": "EST", "IL": "ISR", "VE": "VEN", "EG": "EGY", "KZ": "KAZ", "PL": "POL", "CZ": "CZE",
                  "ES": "ESP", "NO": "NOR", "GB": "GBR", "CA": "CAN", "BR": "BRA", "HK": "HKG", "TW": "TPE", "SG": "SGP", "AT": "AUT",
                  "GE": "GEO", "CO": "COL", "AR": "ARG", "NL": "NED", "SE": "SWE", "FI": "FIN", "BE": "BEL", "RO": "ROU", "SK": "SVK",
                  "TR": "TUR", "TN": "TUN", "AU": "AUS", "MX": "MEX", "CU": "CUB", "IN": "IND", "UZ": "UZB", "KG": "KGZ", "IR": "IRI"}


def event_meta(title: str, desc: str = "") -> dict:
    """Cheap regex reading of event year / level / age / countries from the title (source='rule')."""
    from .. import vocab
    title = unicodedata.normalize("NFKC", title).replace("’", "'")
    out: dict = {}
    m = re.findall(r"(?<!\d)(19[89]\d|20[0-3]\d)(?!\d)", title)
    if m:
        out["year"] = int(m[0])
    else:
        m2 = re.search(r"(?:^|[^\w'])'(\d{2})(?!\d)", title)
        if m2:
            out["year"] = 2000 + int(m2.group(1)) if int(m2.group(1)) < 40 else 1900 + int(m2.group(1))
    lvl = level_of(title)
    if lvl == "JR":   # age, not level
        lvl = None
    if lvl in (None, "NATIONAL"):   # school / university events are more specific than "national"
        for pat, code in EXTRA_LEVEL_PATTERNS:
            if re.search(pat, title, re.I) and (lvl is None or code in ("UNIV", "SCHOOL")):
                lvl = code
                break
    if lvl:
        out["level"] = lvl
    for pat, code in AGE_PATTERNS:
        if re.search(pat, title, re.I):
            out["age"] = code
            break
    cs = []
    for c in re.findall(r"\b([A-Z]{3})\b", title):
        if c in vocab.COUNTRIES and c not in cs:
            cs.append(c)
    for f in _FLAG.findall(title):
        iso = "".join(chr(ord(ch) - 0x1F1E6 + 65) for ch in f)
        c = _IOC_FROM_ISO2.get(iso)
        if c and c not in cs:
            cs.append(c)
    if cs:
        out["countries"] = ",".join(cs[:4])
    return out


def year_of(title: str, published: str | None) -> int | None:
    m = re.findall(r"\b(19[89]\d|20[0-3]\d)\b", title)
    if m:
        return int(m[-1])
    return None  # do not infer event year from upload date


CITY_RE = re.compile(r"\b(Doha|Budapest|Paris|Bern|Berne|Heidenheim|Tallinn|Vancouver|Cali|Sharm El Sheikh|Fujairah|Cairo|Milan|Milano|Tokyo|Rio|London|Kazan|Wuxi|Leipzig|Moscow|Kyiv|Kiev|Lima|Cartagena|Barcelona|Buenos Aires|Tbilisi|Busan|Shanghai|Basel|Udine|Tunis|Singapore|Xiong'?an|Delhi|Sydney|Plovdiv|Antalya|Montreal|Gwangju|Dubai|Algiers|Hong Kong|Wuhan|Seoul)\b", re.I)


_NAME_TOK = re.compile(r"^(?:[A-Za-zÀ-ÖØ-öø-ÿĀ-ž][A-Za-zÀ-ÖØ-öø-ÿĀ-ž'’.\-]*|\(?[A-Z]{3}\)?|[\U0001F1E6-\U0001F1FF]{2})$")
_STOP = {"final", "finale", "semi", "semifinal", "quarter", "gold", "bronze", "bout", "match", "highlights", "men's", "mens", "epee",
         "épée", "team", "and", "the", "of", "at", "in", "olympic", "olympics", "world", "cup", "grand", "prix", "fencing", "individual"}


def _name_run(tokens: list[str]) -> list[str]:
    out = []
    for tok in tokens:
        if not _NAME_TOK.match(tok) or tok.lower().strip("().") in _STOP or (len(tok) == 1 and tok.islower()):
            break
        out.append(tok)
        if len([t for t in out if not re.match(r"^\(?[A-Z]{3}\)?$|^[\U0001F1E6-\U0001F1FF]{2}$", t)]) >= 4:
            break
    return out


def split_fencers(title: str) -> tuple[str, str] | None:
    clean = re.sub(r"\[[^\]]*\]|【[^】]*】|「[^」]*」", " ", title)
    parts = re.split(VS, clean, maxsplit=1)
    if len(parts) != 2:
        return None
    lt = parts[0].split()
    rt = parts[1].split()
    left = list(reversed(_name_run(list(reversed(lt)))))
    right = _name_run(rt)
    # drop leading/trailing country/flag-only tokens to check there is a real name
    def has_name(ts):
        return any(not re.match(r"^\(?[A-Z]{3}\)?$|^[\U0001F1E6-\U0001F1FF]{2}$", t) for t in ts)
    if not left or not right or not has_name(left) or not has_name(right):
        return None
    return " ".join(left), " ".join(right)


def match_fencer(raw: str, con) -> tuple[int | None, float]:
    """Resolve a raw name chunk like 'KANO Koki (JPN)' to a fencer id. Unique matches only."""
    m = re.search(r"\(([A-Z]{3})\)|\b([A-Z]{3})\b\s*$", raw)
    country = (m.group(1) or m.group(2)) if m else None
    name = norm(re.sub(r"\([A-Z]{3}\)|\[[^\]]*\]", " ", raw))
    if country and name.endswith(" " + country):
        name = name[: -len(country) - 1]
    if not name:
        return None, 0
    r = con.execute("SELECT fencer_id FROM fencer_aliases WHERE alias=?", (name,)).fetchone()
    if r:
        return r[0], 0.9
    # surname-only (FIE convention: SURNAME in caps)
    toks = name.split()
    caps = [w for w in re.findall(r"[A-Z][A-Z'\-]{1,}", _strip_accents(raw)) if len(w) > 2 and w != country]
    cands = set()
    for t in ([caps[0]] if caps else []) + [toks[0], toks[-1]]:
        q = "SELECT id, country FROM fencers WHERE last_name=?"
        rows = con.execute(q, (t,)).fetchall()
        if country:
            rows = [x for x in rows if x["country"] == country]
        if len(rows) == 1:
            cands.add(rows[0]["id"])
    if len(cands) == 1:
        return cands.pop(), 0.7 if country else 0.55
    return None, 0


def _competition(con, title: str, level: str | None, year: int | None) -> int | None:
    if not level or not year:
        return None
    city = CITY_RE.search(title)
    label = {"OG": "Olympic Games", "WCH": "World Championships", "GP": "Grand Prix", "WC": "World Cup",
             "ZONAL": "Zonal Championships", "JR": "Junior/Cadet", "NATIONAL": "National"}.get(level, level)
    name = f"{label} {city.group(1).title()}" if city else label
    con.execute("INSERT OR IGNORE INTO competitions(name,year,level,city) VALUES(?,?,?,?)",
                (name, year, level, city.group(1).title() if city else None))
    return con.execute("SELECT id FROM competitions WHERE name=? AND year=?", (name, year)).fetchone()[0]


ANNOTATED = ("EXISTS (SELECT 1 FROM traits t WHERE t.bout_id=bouts.id) OR EXISTS (SELECT 1 FROM touches x WHERE x.bout_id=bouts.id) "
             "OR EXISTS (SELECT 1 FROM edits e WHERE e.entity='bouts' AND e.entity_id=bouts.id)")


def delete_rule_bouts(con, video_id: int) -> None:
    """Rule bouts are regenerated from titles, but never one somebody edited or annotated."""
    con.execute(f"DELETE FROM bouts WHERE video_id=? AND source='rule' AND NOT ({ANNOTATED})", (video_id,))


def classify_video(con, v) -> dict:
    if v["kind"] == "club":
        # club videos (部内動画) are registered by members: no title parsing, no rule bouts, no tags, no event metadata
        return {"kind": "club", "is_me": v["is_epee_men"]}
    title, desc = v["title"] or "", v["description"] or ""
    hint = None
    via = v["discovered_via"] or ""
    if via.startswith("search:"):
        hint = via.split(":")[1] or None
    text = f"{title}\n{desc[:400]}"
    is_me, wconf = weapon_gender(title)
    if is_me is None:
        is_me2, wconf2 = weapon_gender(text)
        if is_me2 is not None and wconf2 >= 0.85:
            is_me, wconf = is_me2, wconf2 - 0.15
    kind, kconf = kind_of(title, desc, hint)
    if news_of(title, v["channel_title"], v["duration_s"]):
        kind, kconf = "news", 0.7
    if is_me == 0 and kind == "match":
        kind = "other"
    level = level_of(title) or (level_of(desc[:300]) if kind == "match" else None)
    year = year_of(title, v["published_at"])
    comp_id = _competition(con, title, level, year) if kind == "match" else None
    upd = {}
    if v["kind_source"] not in ("manual", "ai"):
        upd.update(kind=kind, kind_source="rule", kind_conf=kconf)
    if (v["epee_source"] or "rule") == "rule":
        upd.update(is_epee_men=is_me, weapon_conf=wconf, epee_source="rule")
    else:
        is_me = v["is_epee_men"]
    if comp_id and (v["comp_source"] or "rule") == "rule":
        upd.update(competition_id=comp_id, comp_source="rule")
    if (v["meta_source"] or "rule") == "rule" and kind in ("match", "lesson", "tactics"):
        em = event_meta(title, desc)
        upd.update(event_year=em.get("year"), event_level=em.get("level") or (level if level != "JR" else None),
                   age_cat=em.get("age") or ("JUNIOR" if level == "JR" else None), countries=em.get("countries"),
                   meta_source="rule" if em else None, meta_conf=0.6 if em else None)
    lm = guess_lang(title, v["lang"], desc)
    if lm != v["lang_main"]:
        upd["lang_main"] = lm
    if upd:
        con.execute("UPDATE videos SET " + ",".join(f"{k}=?" for k in upd) + ", updated_at=datetime('now') WHERE id=?",
                    (*upd.values(), v["id"]))
    # bout from title (single-bout videos)
    has_bout = con.execute("SELECT 1 FROM bouts WHERE video_id=? AND source!='rule'", (v["id"],)).fetchone()
    if kind == "match" and is_me != 0 and not has_bout:
        delete_rule_bouts(con, v["id"])
    if kind == "match" and is_me != 0 and not has_bout \
            and not con.execute("SELECT 1 FROM bouts WHERE video_id=?", (v["id"],)).fetchone():
        sp = split_fencers(title)
        if sp:
            fa, ca = match_fencer(sp[0], con)
            fb, cb = match_fencer(sp[1], con)
            conf = round(min(0.8, 0.4 + 0.2 * bool(fa) + 0.2 * bool(fb)), 2)
            con.execute("INSERT INTO bouts(video_id,competition_id,round,fencer_a_id,fencer_b_id,fencer_a_raw,fencer_b_raw,source,confidence,evidence) "
                        "VALUES(?,?,?,?,?,?,?,'rule',?,?)",
                        (v["id"], comp_id, round_of(title), fa, fb, sp[0], sp[1], conf, f"title: {title[:200]}"))
    # lesson/tactics topic tags
    con.execute("DELETE FROM video_tags WHERE video_id=? AND source='rule'", (v["id"],))
    if kind in ("lesson", "tactics"):
        tl = f"{title} {desc[:600]}"
        for p, tag in LESSON_TOPICS:
            if re.search(p, tl, re.I):
                con.execute("INSERT OR IGNORE INTO video_tags(video_id,tag,source,confidence) VALUES(?,?,'rule',0.6)", (v["id"], tag))
    return {"kind": kind, "is_me": is_me}


def dedupe(con) -> int:
    """Mark re-uploads: same normalized title and duration within 3s → later one is duplicate."""
    n = 0
    rows = con.execute(
        "SELECT id, fingerprint, duration_s, duplicate_of FROM videos WHERE fingerprint IS NOT NULL AND length(fingerprint) > 12 "
        "ORDER BY fingerprint, (status='ok') DESC, (status='embed_blocked') DESC, (analysis_state='done') DESC, published_at, id").fetchall()
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["fingerprint"], []).append(r)
    for g in groups.values():
        clusters: list[list] = []          # best-first order is preserved inside each cluster
        for r in g:
            for c in clusters:
                if r["duration_s"] and c[0]["duration_s"] and abs(r["duration_s"] - c[0]["duration_s"]) <= 3:
                    c.append(r); break
            else:
                clusters.append([r])
        for c in clusters:
            canon = c[0]["id"]
            if c[0]["duplicate_of"] is not None:
                con.execute("UPDATE videos SET duplicate_of=NULL WHERE id=?", (canon,))
            for r in c[1:]:
                if r["duplicate_of"] != canon:
                    con.execute("UPDATE videos SET duplicate_of=? WHERE id=?", (canon, r["id"]))
                    n += 1
    return n


def refresh_fts(con, ids: list[int] | None = None) -> None:
    q = ("SELECT v.id, v.title, v.description, v.channel_title, v.summary_ja, "
         "(SELECT group_concat(COALESCE(fa.name, b.fencer_a_raw,'') || ' ' || COALESCE(fb.name, b.fencer_b_raw,'') || ' ' || COALESCE(fa.name_ja,'') || ' ' || COALESCE(fb.name_ja,''), ' ') "
         " FROM bouts b LEFT JOIN fencers fa ON fa.id=b.fencer_a_id LEFT JOIN fencers fb ON fb.id=b.fencer_b_id WHERE b.video_id=v.id) names "
         "FROM videos v")
    args: list = []
    if ids:
        q += " WHERE v.id IN (%s)" % ",".join("?" * len(ids))
        args = ids
        con.execute("DELETE FROM videos_fts WHERE rowid IN (%s)" % ",".join("?" * len(ids)), ids)
    else:
        con.execute("DELETE FROM videos_fts")
    for r in con.execute(q, args).fetchall():
        con.execute("INSERT INTO videos_fts(rowid,title,description,channel_title,summary_ja,names) VALUES(?,?,?,?,?,?)",
                    (r["id"], r["title"], (r["description"] or "")[:2000], r["channel_title"], r["summary_ja"], r["names"]))


def classify_all(only_new: bool = True) -> dict:
    con = db.get()
    q = "SELECT * FROM videos"
    if only_new:
        q += " WHERE kind_source IS NULL OR updated_at >= datetime('now','-2 days')"
    rows = con.execute(q).fetchall()
    stats: dict[str, int] = {}
    for v in rows:
        r = classify_video(con, v)
        k = f"{r['kind']}/{'ME' if r['is_me'] == 1 else ('no' if r['is_me'] == 0 else '?')}"
        stats[k] = stats.get(k, 0) + 1
    stats["duplicates_marked"] = dedupe(con)
    con.commit()
    from .fencers import materialize, merge_all
    stats.update(materialize(con))
    stats["provisional_merged"] = merge_all(con)
    refresh_fts(con)
    con.commit()
    return stats
