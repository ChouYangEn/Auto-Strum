"""Multilingual lyrics: language detection, tokenisation, word boundaries, vocabulary fallback, model choice
(licenses), extracting one language from a multilingual description. No models, about a second.

    python tests/lang_unit.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karastrum import languages as L  # noqa: E402
from karastrum.align import (AlignModel, _build_sequence, detect_language, norm_unit, parse_lyrics,  # noqa: E402
                             token_breaks, tokenize_line, word_breaks, UNIT_RE)
from karastrum.lyrics_prep import extract_language  # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        fails.append(name)


# ---- detection
CASES = {
    "zh": "清晨的風吹過山岡\n陽光灑在小路上",
    "en": "Amazing grace how sweet the sound\nthat saved a wretch like me",
    "es": "Cuán grande es Él, mi Dios y mi Señor\ntu amor por mí",
    "fr": "Je te loue mon Dieu, tu es mon roi\nseigneur de ma vie",
    "de": "Ich lobe dich, mein Herr und Gott\ndu bist mein Licht",
    "pt": "Eu te louvo meu Senhor, não há outro como tu",
    "it": "Ti lodo mio Signore, sei il mio re e non ti lascio",
    "ko": "주님 사랑해요\n나의 구원자",
    "ja": "主よ あなたを愛します",
    "ru": "Господи, ты мой свет",
    "uk": "Господи, ти моє світло і їжа",
    "el": "Κύριε ελέησον, δόξα σοι",
    "ar": "الحمد لله رب العالمين",
    "vi": "Xin Chúa thương xót chúng con, đời đời",
    "id": "Kudus kudus kudus Tuhan Allah yang maha kuasa dan aku",
}
for want, text in CASES.items():
    got = L.detect(text)
    check(f"detect {want}", got == want, got)
check("detect: mostly Chinese with a little English stays zh", L.detect("哈利路亞 Hallelujah 讚美主\n我要歌頌你的名") == "zh")
check("detect: no letters -> en", L.detect("123 !!!") == "en")
check("detect_language joins lines with newlines (words do not merge)",
      detect_language(parse_lyrics("mi Dios\ntu amor\ny el señor")) == "es")

# ---- model table / licenses
check("fr/de/es/it do not use the CC BY-NC VoxPopuli defaults", all(
    L.align_model(c).startswith("jonatasgrosman/") for c in ("fr", "de", "es", "it")))
check("every aligned language names a license", all(v[2] for v in L.ALIGN_MODELS.values()))
check("no non-commercial license in the table", not any("NC" in v[2].upper().replace("NONCOMMERCIAL", "NC")
                                                          for v in L.ALIGN_MODELS.values()))
for code in ("vi", "da", "he", "hr", "th", "xx"):
    try:
        L.align_model(code)
        check(f"{code} refused", False)
    except ValueError as e:
        check(f"{code} refused with a reason", "不支援" in str(e))
check("en keeps the WhisperX default (MIT)", L.align_model("en") is None)
check("choices: code + name, valid", all(L.valid(c["code"]) and c["name"] for c in L.choices()))

# ---- tokenisation: display texts concatenate back to the line, one unit per word / CJK character
LINES = ["Cuán grande es Él, mi Dios", "Привет, мир!", "שָׁלוֹם עֲלֵיכֶם", "مرحبا، كيف حالك؟", "Xin chào bạn ơi",
         "Κύριε; ελέησον", "주님 사랑해요", "Halle-lujah, it's you’re", "我愛你 Jesus"]
WANT = [["Cuán", "grande", "es", "Él", "mi", "Dios"], ["Привет", "мир"], ["שָׁלוֹם", "עֲלֵיכֶם"],
        ["مرحبا", "كيف", "حالك"], ["Xin", "chào", "bạn", "ơi"], ["Κύριε", "ελέησον"], ["주", "님", "사", "랑", "해", "요"],
        ["Halle-lujah", "it's", "you’re"], ["我", "愛", "你", "Jesus"]]
for line, want in zip(LINES, WANT):
    units = [m.group(0) for m in UNIT_RE.finditer(line)]
    check(f"units: {line}", units == want, repr(units))
    check(f"display round trip: {line}", "".join(d for d, _ in tokenize_line(line)) == line)
check("norm_unit: NFC + lower + apostrophe", norm_unit("ÉL’", "es") == "él'")

# ---- word boundaries (the CTC word separator)
lines = parse_lyrics("주님 사랑해요\nhello world 你好\n我愛你")
flat = [(li, ti, d, u) for li, l in enumerate(lines) for ti, (d, u) in enumerate(l["tokens"])]
br = dict(zip([f"{li}:{u}" for li, _, _, u in flat], token_breaks(flat)))
check("breaks: Korean syllables of one word stay together", br["0:님"] is False and br["0:랑"] is False)
check("breaks: Korean word boundary at the space", br["0:사"] is True)
check("breaks: Latin words and new lines", br["1:hello"] and br["1:world"] and br["1:你"])
check("breaks: Chinese characters", br["1:好"] is False and br["2:愛"] is False)
check("word_breaks on ASR text", word_breaks("주님 사랑", [(0, 1), (1, 2), (3, 4), (4, 5)]) == [False, False, True, False])

# ---- vocabulary fallback and sequences (a fake model: no torch needed)
m = AlignModel.__new__(AlignModel)
m.dictionary = {c: i for i, c in enumerate("|abcdefghijklmnopqrstuvwxyz'")}
m.dictionary.update({"ᄀ": 40, "ᅡ": 41})  # jamo ㄱ + ㅏ
m.sep = 0
m.blank = 99
check("unit_ids: accented letter falls back to its base letter", m.unit_ids("café", "fr") == [3, 1, 6, 5])
check("unit_ids: Hangul syllable falls back to jamo", m.unit_ids("가", "ko") == [40, 41])
check("unit_ids: nothing known -> wildcard", m.unit_ids("ж", "ru") == [-1])
seq, own = _build_sequence(m, ["ab", "c", "d"], "en", [True, False, True])
check("sequence: separator only at word breaks", seq == [1, 2, 3, 0, 4] and own == [0, 0, 1, -1, 2], repr((seq, own)))
seq, _ = _build_sequence(m, ["ab", "c"], "en")
check("sequence: default separates every token (old behaviour)", seq == [1, 2, 0, 3])
seq, _ = _build_sequence(m, ["ab", "c"], "zh", [True, True])
check("sequence: never a separator for zh / ja", 0 not in seq)

# ---- one language out of a multilingual description
desc = "主啊我愛你\n你是我的神\n我要讚美你\n\n주님 사랑해요\n나의 구원자\n\nLord I love you\nYou are my God\n"
check("extract auto: Chinese first (>= 3 lines)", extract_language(desc)[0] == "zh")
lang, st = extract_language(desc, "ko")
check("extract ko", lang == "ko" and [l for s in st for l in s["lines"]] == ["주님 사랑해요", "나의 구원자"])
lang, st = extract_language(desc, "en")
check("extract en", [l for s in st for l in s["lines"]] == ["Lord I love you", "You are my God"])
es = ("Señor mi Dios, al contemplar los cielos\nel firmamento y las estrellas mil\n\n"
      "Lord my God when I in awesome wonder\nconsider all the worlds thy hands have made\n")
lang, st = extract_language(es)
got = [l for s in st for l in s["lines"]]
check("extract auto: Spanish lyrics + English translation -> es, translation dropped",
      lang == "es" and got == ["Señor mi Dios, al contemplar los cielos", "el firmamento y las estrellas mil"], repr((lang, got)))
lang, st = extract_language("Господи помилуй\nСлава тебе Боже\nHallelujah amen\n")
check("extract auto: Cyrillic", lang == "ru" and len(st[0]["lines"]) == 2, repr((lang, st)))

print()
print("ALL PASS" if not fails else f"{len(fails)} FAIL: " + ", ".join(fails))
sys.exit(1 if fails else 0)
