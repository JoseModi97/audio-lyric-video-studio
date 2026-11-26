"""Case conversions shared by the caption and reference lyric editors."""

import re
from unicodedata import category


_SENTENCE_BREAK = re.compile(r"(?<=[\r\n\u2028\u2029。！？؟])|(?<=[.!?…])(?=[\s\"'’”»\)\]])")


def capitalize_first(text: str) -> str:
    for index, letter in enumerate(text):
        if letter.lower() != letter.upper():
            return text[:index] + letter.title() + text[index + 1:]
    return text


def sentence_case(text: str) -> str:
    return "".join(capitalize_first(part) for part in _SENTENCE_BREAK.split(text.lower()))


def capitalize_words(text: str) -> str:
    letters = []
    word_start = True
    for letter in text.lower():
        if letter.isalnum():
            letters.append(letter.title() if word_start else letter)
            word_start = False
        else:
            letters.append(letter)
            if letter not in "'’" and not category(letter).startswith("M"):
                word_start = True
    return "".join(letters)


CASE_OPTIONS = (
    ("Sentence case", sentence_case),
    ("Capitalize Each Word", capitalize_words),
    ("Capitalize first letter", capitalize_first),
    ("UPPERCASE", str.upper),
    ("lowercase", str.lower),
)
