"""Lyrics languages: which ones AutoStrum aligns, with which model (and its license), and how the language of
a lyrics text is guessed. Standard library only (server.py, lyrics_prep.py and align.py all use it).

Alignment needs a wav2vec2 CTC model per language. WhisperX ships a default for many languages, but some of
those weights are licensed for non-commercial use only (CC BY-NC) or carry no license at all. AutoStrum's own
license is non-commercial too, but the author keeps the option of commercial licenses (docs/licensing.md), so
only models under permissive licenses are used: where WhisperX's default is not, ALIGN_MODELS names a
permissive replacement, and a language with no permissively licensed model is not offered. The table is the
single source of truth for docs/licensing.md's model list.

ASR (where the lines are, roughly) is Whisper (MIT weights), which covers all of these languages.
"""
from __future__ import annotations

import re
import unicodedata

# code -> (name shown in the UI, alignment model, license of that model's weights)
# model None = WhisperX's built-in default for the language (torchaudio WAV2VEC2_ASR_BASE_960H for English).
ALIGN_MODELS: dict[str, tuple[str, str | None, str]] = {
    "zh": ("中文", "jonatasgrosman/wav2vec2-large-xlsr-53-chinese-zh-cn", "Apache-2.0"),
    "en": ("English", None, "MIT (fairseq) / CC BY 4.0 (LibriSpeech)"),
    "ja": ("日本語", "jonatasgrosman/wav2vec2-large-xlsr-53-japanese", "Apache-2.0"),
    "ko": ("한국어", "kresnik/wav2vec2-large-xlsr-korean", "Apache-2.0"),
    # WhisperX's defaults for fr/de/es/it are torchaudio's VoxPopuli models (CC BY-NC 4.0): replaced
    "es": ("Español", "jonatasgrosman/wav2vec2-large-xlsr-53-spanish", "Apache-2.0"),
    "fr": ("Français", "jonatasgrosman/wav2vec2-large-xlsr-53-french", "Apache-2.0"),
    "de": ("Deutsch", "jonatasgrosman/wav2vec2-large-xlsr-53-german", "Apache-2.0"),
    "it": ("Italiano", "jonatasgrosman/wav2vec2-large-xlsr-53-italian", "Apache-2.0"),
    "pt": ("Português", "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese", "Apache-2.0"),
    "nl": ("Nederlands", "jonatasgrosman/wav2vec2-large-xlsr-53-dutch", "Apache-2.0"),
    "ru": ("Русский", "jonatasgrosman/wav2vec2-large-xlsr-53-russian", "Apache-2.0"),
    "pl": ("Polski", "jonatasgrosman/wav2vec2-large-xlsr-53-polish", "Apache-2.0"),
    "hu": ("Magyar", "jonatasgrosman/wav2vec2-large-xlsr-53-hungarian", "Apache-2.0"),
    "fi": ("Suomi", "jonatasgrosman/wav2vec2-large-xlsr-53-finnish", "Apache-2.0"),
    "el": ("Ελληνικά", "jonatasgrosman/wav2vec2-large-xlsr-53-greek", "Apache-2.0"),
    "ar": ("العربية", "jonatasgrosman/wav2vec2-large-xlsr-53-arabic", "Apache-2.0"),
    "fa": ("فارسی", "jonatasgrosman/wav2vec2-large-xlsr-53-persian", "Apache-2.0"),
    "uk": ("Українська", "Yehor/wav2vec2-xls-r-300m-uk-with-small-lm", "Apache-2.0"),
    "cs": ("Čeština", "comodoro/wav2vec2-xls-r-300m-cs-250", "Apache-2.0"),
    "ro": ("Română", "gigant/romanian-wav2vec2", "Apache-2.0"),
    "sv": ("Svenska", "KBLab/wav2vec2-large-voxrex-swedish", "CC0-1.0"),
    "no": ("Norsk", "NbAiLab/nb-wav2vec2-1b-bokmaal-v2", "Apache-2.0"),
    "id": ("Bahasa Indonesia", "cahya/wav2vec2-large-xlsr-indonesian", "Apache-2.0"),
    "tl": ("Tagalog", "Khalsuu/filipino-wav2vec2-l-xls-r-300m-official", "Apache-2.0"),
    "tr": ("Türkçe", "mpoyraz/wav2vec2-xls-r-300m-cv7-turkish", "CC BY 4.0 (attribution)"),
}

# Languages the text detector can name but AutoStrum does not align (no permissively licensed model checked):
# why, for the error message.
NOT_ALIGNED = {
    "vi": "WhisperX 的越南語對齊模型（nguyenvulebinh/wav2vec2-base-vi-vlsp2020）是 CC BY-NC 4.0，只限非商業使用",
    "da": "WhisperX 的丹麥語對齊模型（saattrupdan/wav2vec2-xls-r-300m-ftspeech）用 FTSpeech 的限制性授權",
    "he": "WhisperX 的希伯來語對齊模型（imvladikon/wav2vec2-xls-r-300m-hebrew）查不到授權",
    "hr": "WhisperX 的克羅埃西亞語對齊模型（classla/wav2vec2-xls-r-parlaspeech-hr）查不到授權",
    "hi": "WhisperX 的印地語對齊模型（theainerd/Wav2Vec2-large-xlsr-hindi）授權資訊互相矛盾，尚未確認",
    "th": "WhisperX 沒有泰語的對齊模型",
}

# scripts (character ranges) used by the detector
_RANGES = {
    "han": "㐀-䶿一-鿿豈-﫿",
    "kana": "぀-ヿ",
    "hangul": "가-힯ᄀ-ᇿ㄰-㆏",
    "latin": "A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ",
    "cyrillic": "Ѐ-ԯ",
    "greek": "Ͱ-Ͽἀ-῿",
    "hebrew": "֐-׿",
    "arabic": "؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿",
    "thai": "฀-๿",
}
SCRIPT_RE = {k: re.compile(f"[{v}]") for k, v in _RANGES.items()}

# Latin-script languages: frequent short words (lyrics are short, so a few hits decide) and telltale letters
_STOP = {
    "en": "the and you i to of a in is my me it your we for on with be all love lord will that this are our",
    "es": "el la los las y de que en mi tu te es un una por con se no yo al del eres señor amor nos su",
    "pt": "o os as e de que em meu minha tu te é um uma por com se não eu do da és senhor nos teu",
    "fr": "le la les et de que je tu il un une est pour dans mon ma ton ta toi moi nous vous seigneur qui",
    "de": "der die das und ich du ist nicht ein eine mit mein dein wir den dem zu auf herr dich mich",
    "it": "il la le e di che io tu un una per con mio mia sei non ti mi noi signore del",
    "nl": "de het een en ik je jij is van niet mijn wij zijn in op met heer god dat",
    "pl": "i w nie jest na się że ty ja mój moja to jak z do panie",
    "hu": "a az és én te nem hogy van egy uram vagy mint",
    "fi": "ja on en se ei minä sinä me herra kun niin",
    "sv": "och att det är jag du som på för med min din herre inte",
    "id": "yang dan di aku kau engkau ku dalam ini itu tuhan untuk dengan tak ada kami",
    "tl": "ang ng sa mga ko mo ka at ikaw ako ay panginoon para kay",
    "tr": "ve bir bu ben sen için ile çok ne rab seni beni",
}
STOPWORDS = {k: frozenset(v.split()) for k, v in _STOP.items()}
_HINTS = {
    "es": "ñ¿¡",
    "pt": "ãõ",
    "fr": "œèùûîâ",
    "de": "ßäöü",
    "pl": "ąęłńśźż",
    "hu": "őű",
    "tr": "ğış",
}
_VIET = re.compile(r"[ăđơưĂĐƠƯạ-ỹẠ-Ỹ]")


def valid(code: str) -> bool:
    """A language AutoStrum aligns ("auto" is handled by the callers)."""
    return code in ALIGN_MODELS


def name(code: str) -> str:
    return ALIGN_MODELS.get(code, (code,))[0]


def align_model(code: str) -> str | None:
    """Alignment model of a language (None = WhisperX's default); ValueError for a language not aligned."""
    if code in ALIGN_MODELS:
        return ALIGN_MODELS[code][1]
    why = NOT_ALIGNED.get(code, "沒有授權可用的對齊模型")
    raise ValueError(f"不支援「{code}」語的逐字對齊：{why}。可以用 --lang 指定其他語言")


def choices() -> list[dict]:
    """[{"code","name"}] for the language picker (UI order: the table's order)."""
    return [{"code": c, "name": v[0]} for c, v in ALIGN_MODELS.items()]


def script_counts(text: str) -> dict:
    return {k: len(r.findall(text)) for k, r in SCRIPT_RE.items()}


def latin_language(text: str, min_hits: int = 2) -> str | None:
    """Best Latin-script language by stop words and letters; None when nothing stands out (too few hits)."""
    low = unicodedata.normalize("NFC", text).lower()
    words = re.findall(r"[a-zà-ɏḁ-ỿ']+", low)
    score = {k: sum(1 for w in words if w in sw) for k, sw in STOPWORDS.items()}
    for k, chars in _HINTS.items():
        score[k] = score.get(k, 0) + 2 * sum(low.count(c) for c in chars)
    best = max(score, key=lambda k: (score[k], k == "en"))
    return best if score[best] >= min_hits else None


def detect(text: str) -> str:
    """Language code of a lyrics text, from its characters (no model): zh / ja / ko by CJK script as before,
    other scripts by their alphabet, Latin-script languages by stop words (default en)."""
    c = script_counts(text)
    cjk = c["han"] + c["kana"] + c["hangul"]
    latin = c["latin"]
    if cjk:
        if c["kana"]:
            return "ja"
        if c["hangul"]:
            return "ko"
        if cjk >= latin / 4:
            return "zh"
    others = {k: c[k] for k in ("cyrillic", "greek", "hebrew", "arabic", "thai")}
    k = max(others, key=others.get)
    if others[k] and others[k] >= latin / 4:
        if k == "cyrillic":
            return "uk" if re.search(r"[іїєґІЇЄҐ]", text) else "ru"
        if k == "arabic":
            return "fa" if re.search(r"[پچژگکی]", text) else "ar"
        return {"greek": "el", "hebrew": "he", "thai": "th"}[k]
    if latin and len(_VIET.findall(text)) >= max(3, 0.03 * latin):
        return "vi"
    return latin_language(text) or "en"


def line_script(line: str) -> str | None:
    """The script a single line is written in (for picking one language out of a multilingual description):
    "ja" kana, "ko" hangul, "zh" Han (with little Latin), else the dominant alphabet; None = no letters."""
    c = script_counts(line)
    if c["hangul"]:
        return "ko"
    if c["kana"]:
        return "ja"
    if c["han"] and c["latin"] <= c["han"] * 0.3:
        return "zh"
    rest = {k: c[k] for k in ("latin", "cyrillic", "greek", "hebrew", "arabic", "thai")}
    k = max(rest, key=rest.get)
    if not rest[k] or c["han"]:
        return None
    return k


def script_of(code: str) -> str:
    """The line_script() value of a language's lines."""
    if code in ("zh", "ja", "ko"):
        return code
    if code in ("ru", "uk"):
        return "cyrillic"
    return {"el": "greek", "he": "hebrew", "ar": "arabic", "fa": "arabic", "th": "thai"}.get(code, "latin")
