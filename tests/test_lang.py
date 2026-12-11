from epee_lab.classify.lang import guess_lang


def test_script_beats_youtube_setting():
    assert guess_lang("フェンシング男子エペ 決勝", "en") == "ja"
    assert guess_lang("Чемпионат России шпага", None) == "ru"
    assert guess_lang("펜싱 에페", "en") == "ko"


def test_youtube_lang_then_words():
    assert guess_lang("Men's Epee Final", "fr-FR") == "fr"
    assert guess_lang("Finale Master Spada cat.1", None) == "it"
    assert guess_lang("Coupe du monde Berne", None) == "fr"
    assert guess_lang("ABC vs DEF", None) is None
