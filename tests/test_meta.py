import pytest

from mangaviewer.meta import apply_rule, compile_rule, parse_comicinfo, parse_name

CASES = [
    ("[오다 에이치로] 원피스 01권", set(), ("오다 에이치로", "원피스", 1)),
    ("[오다 에이치로] 원피스 제101권 [완결]", set(), ("오다 에이치로", "원피스", 101)),
    ("원피스 01권 (오다 에이치로)", set(), ("오다 에이치로", "원피스", 1)),
    ("원피스 v01 [고화질]", set(), ("", "원피스", 1)),
    ("원피스_01", set(), ("", "원피스", 1)),
    ("원피스 - 오다 에이치로 05", {"오다 에이치로"}, ("오다 에이치로", "원피스", 5)),
    ("오다 에이치로 - 원피스 05권", {"오다 에이치로"}, ("오다 에이치로", "원피스", 5)),
    ("원피스 - 동쪽 바다 편 01권", set(), ("", "원피스 - 동쪽 바다 편", 1)),
    ("[尾田栄一郎] ONE PIECE 第01巻", set(), ("尾田栄一郎", "ONE PIECE", 1)),
    ("ONE PIECE v01 (Oda Eiichiro) [Digital]", set(), ("Oda Eiichiro", "ONE PIECE", 1)),
    ("[サークル名 (作者名)] 同人誌タイトル (C99) [DL版]", set(), ("作者名", "同人誌タイトル", None)),
    ("[완결][우라사와 나오키] 20세기 소년 01-22권", set(), ("우라사와 나오키", "20세기 소년", 1)),
    ("나 혼자만 레벨업 1화", set(), ("", "나 혼자만 레벨업", 1)),
    ("슬램덩크 신장판 (1)", set(), ("", "슬램덩크 신장판", 1)),
    ("드래곤볼 완전판 상", set(), ("", "드래곤볼 완전판", 1)),
    ("Vol.03 진격의 거인", set(), ("", "진격의 거인", 3)),
    ("이사야마 하지메 진격의 거인 03", {"이사야마 하지메"}, ("이사야마 하지메", "진격의 거인", 3)),
    ("3월의 라이온 01권", set(), ("", "3월의 라이온", 1)),
    ("[2019] 귀멸의 칼날 23권 [완결]", set(), ("", "귀멸의 칼날", 23)),
    ("Berserk Chapter 375", set(), ("", "Berserk", 375)),
]


@pytest.mark.parametrize("name,known,expected", CASES)
def test_parse_name(name, known, expected):
    r = parse_name(name, frozenset(known))
    vol = int(r["volume"]) if r["volume"] is not None else None
    assert (r["author"], r["work"], vol) == expected


def test_rule():
    rx = compile_rule("[{무시}] {작가} - {작품} vol{권}")
    assert apply_rule(rx, "[스캔] 토리야마 아키라 - 드래곤볼 vol 12") == \
        {"author": "토리야마 아키라", "work": "드래곤볼", "volume": 12.0}
    assert apply_rule(rx, "규칙과 다른 이름") is None


def test_comicinfo():
    xml = b"<ComicInfo><Series>Bleach</Series><Volume>3</Volume><Writer>Kubo Tite, X</Writer></ComicInfo>"
    assert parse_comicinfo(xml) == {"author": "Kubo Tite", "work": "Bleach", "volume": 3.0}
