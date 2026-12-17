"""Controlled vocabularies shared by the AI prompts, the rule classifier and the UI."""

TRAITS = {
    "hand": {"label": "利き手", "values": {"L": "左", "R": "右"}},
    "grip": {"label": "グリップ", "values": {"french": "フレンチ", "belgian": "ベルギアン", "pistol": "ピストル（その他・型不明）", "other": "その他"}},
    "pommeling": {"label": "ポメリング", "values": {"yes": "あり", "no": "なし"}},
    "style": {"label": "タイプ", "values": {"attacker": "攻撃型", "defender": "守備型", "counter": "カウンター型", "mixed": "混合"}},
    "distance": {"label": "距離管理", "values": {"long": "遠間を保つ", "medium": "中間", "close": "近間を好む", "variable": "変化をつける"}},
    "height_rel": {"label": "身長（相手と比べて）", "values": {"much_taller": "かなり高い", "taller": "やや高い", "similar": "ほぼ同じ",
                                                              "shorter": "やや低い", "much_shorter": "かなり低い"}},
    "favorite_actions": {"label": "得意技・頻出技", "values": None},
    "attack_build": {"label": "攻撃の組み立て", "values": None},
    "adaptation": {"label": "相手への対応", "values": None},
}

ACTIONS = {
    "foot_touch": "足突き",
    "toe_touch": "つま先突き",
    "hand_touch": "手突き（手首・前腕）",
    "arm_touch": "腕突き",
    "body_touch": "胴突き",
    "mask_touch": "マスク突き",
    "lunge": "ランジ",
    "fleche": "フレッシュ",
    "advance_lunge": "マルシェ・ファント",
    "counter_attack": "カウンター（ストップ）",
    "parry_riposte": "パラード・リポスト",
    "prise_de_fer": "剣取り（プリーズ・ド・フェール）",
    "bind": "ビンド・リエ",
    "beat": "バットマン",
    "feint": "フェイント",
    "remise": "ルミーズ",
    "redoublement": "ルドゥブルマン",
    "counter_riposte": "コントル・リポスト",
    "second_intention": "セカンド・インテンション",
    "double": "ダブル（同時突き）",
    "corps_a_corps": "コール・ア・コール",
    "other": "その他",
}

TARGETS = {"foot": "足", "leg": "脚", "hand": "手", "arm": "腕", "body": "胴", "mask": "マスク", "unknown": "不明"}

LESSON_TOPICS = {
    "footwork": "フットワーク",
    "distance": "距離管理",
    "foot_touch": "足突き",
    "hand_touch": "手突き",
    "fleche": "フレッシュ",
    "lunge": "ランジ",
    "parry_riposte": "パラード・リポスト",
    "prise_de_fer": "剣取り",
    "counter": "カウンター",
    "feint": "フェイント",
    "vs_french": "フレンチ対策",
    "vs_lefty": "左利き対策",
    "bout_tactics": "試合展開・時間管理",
    "private_lesson": "個人レッスン",
    "partner_drill": "対人練習",
    "fitness": "フィジカル",
    "mental": "メンタル",
    "equipment": "用具",
}

KINDS = {"match": "試合", "lesson": "レッスン", "tactics": "戦術解説", "other": "その他", "unknown": "未分類", "club": "部内動画"}

LEVELS = {"OG": "五輪", "WCH": "世界選手権", "GP": "グランプリ", "WC": "ワールドカップ",
          "ZONAL": "大陸選手権・大陸大会", "OTHER_INTL": "その他の国際大会", "NATIONAL": "国内大会（全国）",
          "UNIV": "大学", "SCHOOL": "高校・中学", "LOCAL": "地域・クラブ", "JR": "ジュニア/カデ（旧分類）", "OTHER": "その他"}

AGES = {"SENIOR": "シニア", "JUNIOR": "ジュニア（U20）", "CADET": "カデ（U17）", "YOUTH": "ユース・小中学生", "VETERAN": "ベテラン"}

COUNTRIES = {"JPN": "日本", "FRA": "フランス", "ITA": "イタリア", "HUN": "ハンガリー", "SUI": "スイス", "UKR": "ウクライナ",
             "KOR": "韓国", "CHN": "中国", "USA": "アメリカ", "RUS": "ロシア", "AIN": "AIN（個人中立）", "GER": "ドイツ", "EST": "エストニア",
             "ISR": "イスラエル", "VEN": "ベネズエラ", "EGY": "エジプト", "KAZ": "カザフスタン", "POL": "ポーランド", "CZE": "チェコ",
             "ESP": "スペイン", "NOR": "ノルウェー", "GBR": "イギリス", "CAN": "カナダ", "BRA": "ブラジル", "HKG": "香港", "TPE": "台湾",
             "SGP": "シンガポール", "AUT": "オーストリア", "BLR": "ベラルーシ", "GEO": "ジョージア", "COL": "コロンビア", "ARG": "アルゼンチン",
             "NED": "オランダ", "SWE": "スウェーデン", "FIN": "フィンランド", "DEN": "デンマーク", "BEL": "ベルギー", "ROU": "ルーマニア",
             "SVK": "スロバキア", "CRO": "クロアチア", "SRB": "セルビア", "TUR": "トルコ", "IRQ": "イラク", "KUW": "クウェート", "QAT": "カタール",
             "TUN": "チュニジア", "MAR": "モロッコ", "SEN": "セネガル", "AUS": "オーストラリア", "NZL": "ニュージーランド", "MEX": "メキシコ",
             "CUB": "キューバ", "PER": "ペルー", "CHI": "チリ", "IND": "インド", "THA": "タイ", "VIE": "ベトナム", "PHI": "フィリピン",
             "MAS": "マレーシア", "INA": "インドネシア", "UZB": "ウズベキスタン", "KGZ": "キルギス", "IRI": "イラン", "LTU": "リトアニア",
             "LAT": "ラトビア", "GRE": "ギリシャ", "POR": "ポルトガル", "IRL": "アイルランド", "SLO": "スロベニア", "BUL": "ブルガリア",
             "MDA": "モルドバ", "ARM": "アルメニア", "AZE": "アゼルバイジャン", "LUX": "ルクセンブルク", "CYP": "キプロス", "MON": "モナコ"}

ROUNDS = ["F", "SF", "QF", "T16", "T32", "T64", "T128", "POOL", "TEAM", "BRONZE"]

SOURCES = {"official": "公式情報", "verified": "映像確認済み", "manual": "管理者入力", "ai": "AI推定", "rule": "タイトル解析"}

# languages for the 言語 filter (videos.lang_main); "none" = could not tell
LANGS = {"ja": "日本語", "en": "英語", "fr": "フランス語", "it": "イタリア語", "ru": "ロシア語", "zh": "中国語",
         "es": "スペイン語", "ko": "韓国語", "de": "ドイツ語", "pl": "ポーランド語", "pt": "ポルトガル語",
         "uk": "ウクライナ語", "hu": "ハンガリー語", "fi": "フィンランド語", "sv": "スウェーデン語", "nl": "オランダ語",
         "ro": "ルーマニア語", "cs": "チェコ語", "tr": "トルコ語", "el": "ギリシャ語", "he": "ヘブライ語",
         "ar": "アラビア語", "th": "タイ語", "none": "不明"}
