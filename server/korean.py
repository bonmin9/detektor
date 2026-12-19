"""한국어: 번역문에서 원문과 같은 수량 찾기 (Kiwi 형태소 분석)"""
import re

from german import de_values


# 한국어 숫자: "5천만" "160만" "이천 오십" "1,000" "2.5"
KO_DIGIT = {'영': 0, '공': 0, '일': 1, '이': 2, '삼': 3, '사': 4, '오': 5, '육': 6, '륙': 6,
            '칠': 7, '팔': 8, '구': 9}
KO_SMALL = {'십': 10, '백': 100, '천': 1000}
KO_BIG = {'만': 1e4, '억': 1e8, '조': 1e12}
KO_NUM_CHARS = set(KO_DIGIT) | set(KO_SMALL) | set(KO_BIG)


def is_num_tok(f, t):
    return (t == 'SN') or (t == 'NR' and f and all(c in KO_NUM_CHARS for c in f))


def ko_value(forms):
    """숫자 형태소들을 이어 붙여 값으로. 읽을 수 없으면 None."""
    s = ''.join(forms)
    total, section, cur = 0, 0, None
    i = 0
    while i < len(s):
        m = re.match(r'\d[\d,]*(\.\d+)?', s[i:])
        if m:
            cur = float(m.group().replace(',', ''))
            i += len(m.group())
            continue
        c = s[i]
        if c in KO_DIGIT:
            cur = KO_DIGIT[c]
        elif c in KO_SMALL:
            section += (1 if cur is None else cur) * KO_SMALL[c]
            cur = None
        elif c in KO_BIG:
            part = section + (cur or 0)
            total += (part if part else 1) * KO_BIG[c]
            section, cur = 0, None
        else:
            return None
        i += 1
    return total + section + (cur or 0)


def same_value(a, b):
    return abs(a - b) <= 1e-9 * max(1, abs(a), abs(b))


UNIT_WORDS = {'퍼센트', '프로', '포인트', '%p', '미터', '센티미터', '킬로미터', '밀리미터', '킬로그램', '그램',
              '톤', '리터', '달러', '유로', '원', '도', '배', '마리', '가구', '개국', '세', '시간', '분', '초',
              '헥타르', '제곱킬로미터', '제곱미터', '와트', '쌍', '급', '만', '억', '조', '천', '백', '기', '명',
              '단계', '층', '점', '건', '곳', '등급', '위', '회', '차례', '개월', '주'}


class Tok:
    """Kiwi Token과 같은 속성(form, tag, start, len)을 가진 보정용 토큰"""
    __slots__ = ('form', 'tag', 'start', 'len')

    def __init__(self, form, tag, start, len_):
        self.form, self.tag, self.start, self.len = form, tag, start, len_


def normalize(tokens):
    """Kiwi 오분석 보정: '12.8%가 감소'의 가를 동사 '가다'(가/VV + 어/EC)로 자르는 경우 → 주격 조사"""
    out = [Tok(t.form, t.tag, t.start, t.len) for t in tokens]
    res, i = [], 0
    while i < len(out):
        t = out[i]
        if (t.form == '가' and t.tag == 'VV' and res and
                (res[-1].tag in ('SW', 'NNB', 'SL', 'SN') or res[-1].form in UNIT_WORDS)):
            res.append(Tok('가', 'JKS', t.start, t.len))
            if i + 1 < len(out) and out[i + 1].tag == 'EC' and out[i + 1].start < t.start + t.len:
                i += 1                                   # 함께 잘린 '어'는 버림
            i += 1
            continue
        # '30%를'을 르/NNG + ᆯ/JKO로 자르는 경우 → 를/JKO
        if (t.form == '르' and i + 1 < len(out) and out[i + 1].form == 'ᆯ' and res
                and res[-1].tag in ('SW', 'SN', 'NNB', 'SL')):
            res.append(Tok('를', 'JKO', t.start, t.len))
            i += 2
            continue
        res.append(t)
        i += 1
    return res


def find_quantity(toks, q):
    """형태소 목록에서 수량의 시작·끝 위치를 찾는다.
    숫자는 값으로 비교한다: 독일어 600.000 = 한국어 60만, 50 Millionen = 5천만, 30 = 삼십.
    원문 수량이 퍼센트면 번역문에서도 숫자 뒤에 %·퍼센트·프로가 있어야 같은 수량으로 본다
    ("과거 5년 … 5% 줄어든"에서 '5년'과 짝지어지는 것을 막음)."""
    n = len(toks)
    if q[0] == 'frac':
        b, k = q[1], q[2]
        for i, (f, t) in enumerate(toks):
            if f == str(b) and t == 'SN' and i + 3 < n and toks[i + 1][0] == '분' and toks[i + 3][0] == str(k):
                return i, i + 4
        return None
    targets = de_values(q[1], q[3] if len(q) > 3 else 1)
    pct = len(q) > 2 and q[2] == 'pct'
    for i, (f, t) in enumerate(toks):
        if not is_num_tok(f, t) or (i > 0 and is_num_tok(*toks[i - 1])):
            continue                                     # 숫자 묶음의 시작에서만 본다
        j = i
        while j < n and is_num_tok(*toks[j]):
            j += 1
        v = ko_value([x[0] for x in toks[i:j]])
        if v is None or not any(same_value(v, x) for x in targets):
            continue
        # 범위 "15~20%", "7-8%": 두 번째 숫자까지를 수량으로 본다
        if j + 1 < n and toks[j][0] in ('~', '-', '–', '∼') and is_num_tok(*toks[j + 1]):
            j += 1
            while j < n and is_num_tok(*toks[j]):
                j += 1
        if pct and not (j < n and toks[j][0] in ('%', '퍼센트', '프로')):
            continue
        return i, j
    return None
