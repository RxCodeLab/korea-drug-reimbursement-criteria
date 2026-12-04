import re

_PUNCTUATION_MAP = str.maketrans({
    "∶": ":", "：": ":",
    "［": "[", "］": "]",
    "（": "(", "）": ")",
})


def normalize_punctuation(text: str) -> str:
    """전각·유사 구분 기호를 ASCII로 맞춘다. 항목 경계 판정은 이 결과만 본다."""
    return text.translate(_PUNCTUATION_MAP)


def body_key(text):
    return re.sub(r"(?<=\d)(\s*[.,]\s*|\s+)(?=\d)|\s+",
                  lambda match: re.sub(r"\s+", " ", match[1]) if match[1] else "",
                  text)
