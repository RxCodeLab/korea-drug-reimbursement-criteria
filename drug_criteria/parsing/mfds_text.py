import hashlib
import html
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from html.parser import HTMLParser

from drug_criteria.contracts.criteria_constants import WHITESPACE


_BLOCK_TAGS = frozenset({
    "p", "div", "br", "li", "tr", "td", "th",
    "table", "thead", "tbody", "tfoot", "ul", "ol", "section",
})


class _TextCollector(HTMLParser):
    """HTML/엔티티가 섞인 조각에서 사람이 읽는 텍스트만 뽑아낸다.

    `HTMLParser(convert_charrefs=True)`는 원문을 한 번만 훑으면서 진짜 태그(`<sub>`,
    `<span style="...">`, `<tr>` 등)와 엔티티(`&nbsp;`, `&lt;`, `&#8226;` 등)를 동시에,
    그리고 서로 다른 규칙으로 처리한다: 태그는 토크나이저가 `<이름 ...>` 구문을 인식해야만
    태그로 잡히고, 그 바깥의 텍스트 구간 안에서만 엔티티를 유니코드 문자로 푼다. 그 결과
    `&lt;sub&gt;`처럼 이스케이프된 텍스트가 풀려서 `<sub>`라는 문자열이 되어도 이미 태그
    인식이 끝난 뒤이므로 다시 태그로 오인되지 않고, `CrCl < 30`처럼 애초에 태그 모양이 아닌
    `<`/`>`는 그대로 텍스트로 남는다. 그래서 별도의 "엔티티 해제 후 재-태그제거" 단계가 필요
    없고, 부등식이 살아남는다(실측 사례: `test_normalize_ee_keeps_inequalities_in_xml_and_html`,
    `test_parse_history_keeps_clinical_inequalities_inside_cdata`).

    `B<sub>1</sub>` 같은 인라인 서식은 내용만 남기고 공백 없이 붙여야 하므로(`B1`) 아무 것도
    끼워 넣지 않는다. 반면 `<tr>`/`<td>` 같은 블록/표 요소는 내용이 그냥 붙으면 읽을 수 없으므로
    `_BLOCK_TAGS` 시작·끝에서만 구분 공백을 하나 넣는다.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def _boundary(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._boundary(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._boundary(tag)

    def handle_endtag(self, tag: str) -> None:
        self._boundary(tag)


def _html_text(fragment: str) -> str:
    collector = _TextCollector()
    collector.feed(fragment)
    collector.close()
    return "".join(collector.parts)


def _is_xml_shaped(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("<?xml") or stripped.startswith("<DOC")


def _xml_ee_parts(elem: ET.Element) -> Iterable[str]:
    """`SECTION`/`ARTICLE` 의 title 속성과 본문 텍스트(CDATA 포함)를 문서 순서로 낸다.

    최상위 `DOC title`(실측 항상 "효능효과")은 문서 종류 라벨일 뿐 적응증 본문이 아니어서 제외한다
    (이 함수는 자식부터 호출되므로 DOC 자체에서는 호출되지 않는다; normalize_ee가 root의
    자식부터 순회한다). `ARTICLE`(그리고 내용이 있는 `SECTION`) title은 진짜 항목 제목이라 포함한다.

    title도 본문 텍스트/tail도 여기서는 마크업·엔티티를 전혀 건드리지 않고 있는 그대로 낸다.
    ET가 속성값을 파싱하면서 `&lt;sub&gt;` 같은 이스케이프는 이미 리터럴 `<sub>` 문자로 풀어 주지만,
    CDATA 안의 `&nbsp;`나 진짜 `<span>` 태그는 XML 파서가 손대지 않은 채(entity 참조가 아니라
    리터럴 텍스트로) 그대로 넘어온다. 두 경우 모두 태그 제거와 엔티티 해제는 normalize_ee가
    전체를 합친 뒤 `_html_text`로 한 번에 처리한다(빈 title("")은 건너뛴다).
    """
    if elem.tag in ("SECTION", "ARTICLE"):
        title = (elem.get("title") or "").strip()
        if title:
            yield title
    if elem.text:
        yield elem.text
    for child in elem:
        yield from _xml_ee_parts(child)
        if child.tail:
            yield child.tail


def normalize_ee(raw: object) -> str:
    """효능효과 원문을 사람이 읽는 텍스트로 정규화한다.

    API가 주는 EE_DOC_DATA는 이스케이프 깊이가 균일하지 않다: 이미 유효한 XML로 온 경우
    (ARTICLE title 안의 &lt;sub&gt;는 XML 속성값 안에서 정상적으로 이스케이프된 상태) 그대로
    파싱해야 하고, 문서 전체가 한 번 더 HTML 이스케이프된 채로 온 경우 unescape 한 번을 거쳐야
    파싱된다. 그래서 원문 그대로 먼저 파싱을 시도하고, 실패할 때만 unescape 후 재시도한다.
    이 순서를 뒤집어 무조건 먼저 unescape 하면, 이미 유효한 XML의 속성값 안 &lt;sub&gt;가 진짜
    <sub> 태그로 풀려 속성값 안에서 태그가 열린 것처럼 보여 XML이 깨진다(실측 사례:
    투엑스비듀얼정 202003660).

    XML/HTML 어느 경로로 파싱하든, 조립한 본문은 마지막에 반드시 `_html_text`를 한 번만 거친다.
    `_html_text`는 `HTMLParser(convert_charrefs=True)`를 쓰므로 실제 태그(`<sub>`, `<span ...>`,
    `<tr>` 등)와 엔티티(`&nbsp;`, `&lt;`, `&#8226;` 등)를 같은 스캔에서 구분해 처리한다: 태그는
    토크나이저가 `<이름 ...>` 구문을 직접 인식할 때만 태그로 잡히고, 엔티티는 그 바깥 텍스트
    구간 안에서만 유니코드 문자로 풀린다. 그래서 `&lt;sub&gt;`가 풀려 만들어진 리터럴 `<sub>`
    문자열은(이미 태그 인식이 끝난 뒤의 결과이므로) 다시 태그로 오인되지 않고, `CrCl < 30`처럼
    애초에 태그 모양이 아닌 `<`/`>`는 그대로 텍스트로 남는다(부등식 보존 테스트 두 개가 이를
    잠근다). '태그 제거 후 엔티티 해제'나 '엔티티 해제 후 태그 제거'처럼 두 단계로 나누면 이
    프로퍼티가 깨지므로(둘 중 어느 순서든 위 문제가 재발한다) 일부러 한 파서 통과로 합쳤다.
    """
    text = str(raw or "")
    once = html.unescape(text)
    for candidate in (text, once) if once != text else (text,):
        if not _is_xml_shaped(candidate):
            continue
        try:
            parsed = ET.fromstring(candidate)
        except ET.ParseError:
            continue
        joined = " ".join(part for part in _xml_ee_parts(parsed) if part)
        return WHITESPACE.sub(" ", _html_text(joined)).strip()
    return WHITESPACE.sub(" ", _html_text(once)).strip()


NORMALIZER_VERSION = 3


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
