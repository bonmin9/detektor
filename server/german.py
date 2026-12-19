"""독일어: um/auf + 수량 + 증감 표현 찾기 (spaCy 의존 구문 분석)"""
import re


# 증감 동사(표제어, 분리동사는 전철을 붙인 형태)와 증감 명사
CHANGE_VERBS = {
    'steigen', 'ansteigen', 'wachsen', 'anwachsen', 'zunehmen', 'zulegen', 'klettern', 'erhöhen',
    'steigern', 'anheben', 'vergrößern', 'verteuern', 'verdoppeln', 'ausweiten',
    'fallen', 'abfallen', 'sinken', 'absinken', 'schrumpfen', 'zurückgehen', 'abnehmen', 'senken',
    'reduzieren', 'verringern', 'vermindern', 'verkleinern', 'kürzen', 'einbrechen', 'verbilligen',
    'herabsetzen', 'herunterfahren',
}
CHANGE_NOUNS = {
    'rückgang', 'anstieg', 'zuwachs', 'abnahme', 'zunahme', 'erhöhung', 'senkung', 'steigerung',
    'verringerung', 'reduktion', 'reduzierung', 'wachstum', 'kürzung', 'einbruch',
}
FRAC = {'hälfte': 2, 'drittel': 3, 'viertel': 4, 'fünftel': 5, 'sechstel': 6, 'achtel': 8, 'zehntel': 10}
NUMW = {'ein': 1, 'eine': 1, 'einen': 1, 'einem': 1, 'einer': 1, 'zwei': 2, 'drei': 3, 'vier': 4,
        'fünf': 5, 'sechs': 6, 'sieben': 7, 'acht': 8, 'neun': 9, 'zehn': 10, 'zwölf': 12,
        'zwanzig': 20, 'dreißig': 30, 'vierzig': 40, 'fünfzig': 50, 'hundert': 100, 'null': 0}
# 숫자 뒤에 오는 배수 단어: "50 Millionen Won" → 50 × 1,000,000
MULT = {'tausend': 1e3, 'million': 1e6, 'millionen': 1e6, 'mio': 1e6, 'mio.': 1e6,
        'milliarde': 1e9, 'milliarden': 1e9, 'mrd': 1e9, 'mrd.': 1e9, 'billion': 1e12, 'billionen': 1e12}
MONTHS = {'januar', 'jänner', 'februar', 'märz', 'april', 'mai', 'juni', 'juli', 'august', 'september',
          'oktober', 'november', 'dezember'}


def verb_lemma(v, skip=None):
    """동사 표제어. 분리전철(PTKVZ)이 있으면 붙인다 (ging … zurück → zurückgehen)."""
    svp = [c for c in v.children if c.tag_ == 'PTKVZ' and c is not skip]
    return ((svp[0].text.lower() + v.lemma_) if svp else v.lemma_).lower()


def head_lemma(tok):
    """전치사의 지배어 표제어.
    작은 모델은 전치사구를 동사 대신 앞의 명사에 붙이는 경우가 있어
    (den Verlust um 60 Prozent verringern → Verlust), 지배어가 증감 명사가 아닌 일반 명사이면
    그 명사가 걸린 동사까지 한 단계 올라가 확인한다."""
    h = tok.head
    if h.pos_ in ('VERB', 'AUX'):
        return verb_lemma(h, skip=tok)
    lem = h.lemma_.lower()
    if lem not in CHANGE_NOUNS and h.pos_ in ('NOUN', 'PROPN') and h.head.pos_ in ('VERB', 'AUX'):
        up = verb_lemma(h.head, skip=tok)
        if up in CHANGE_VERBS:
            return up
    return lem


def quantity(sub, prep_i=None):
    """전치사구 토큰들에서 수량을 정규화: ['frac', 분모, 분자] 또는 ['num', '30', 'pct'|'', 배수]
    prep_i: 전치사의 토큰 위치. 'von 19 auf 18'처럼 앞에 다른 숫자가 있으면 전치사 뒤 숫자를 쓴다."""
    if prep_i is not None and any(t.i > prep_i for t in sub):
        after = [t for t in sub if t.i > prep_i]
        if any(t.tag_ == 'CARD' or t.lemma_.lower() in FRAC for t in after):
            sub = after
    fr = [t for t in sub if t.lemma_.lower() in FRAC]
    if fr:
        num = next((NUMW[t.text.lower()] for t in sub if t.text.lower() in NUMW), 1)
        return ['frac', FRAC[fr[0].lemma_.lower()], num]
    # 숫자: CARD 태그, 또는 문장 끝 숫자가 마침표와 붙어 다른 태그를 받은 경우('700.')
    cards = [t for t in sub if t.tag_ == 'CARD' or re.fullmatch(r'\d[\d.,]*', t.text)
             or t.text.lower() == 'null']
    if cards:
        c = cards[0].text.lower().rstrip('.')
        pct = any(t.text.lower() in ('%', 'prozent', 'prozentpunkte', 'prozentpunkt') for t in sub)
        nxt = [t for t in sub if t.i == cards[0].i + 1]
        mult = MULT.get(nxt[0].text.lower(), 1) if nxt else 1
        return ['num', str(NUMW.get(c, c)), 'pct' if pct else '', mult]
    return None


def pp_tokens(tok):
    """전치사구 토큰. 'stieg auf 700'처럼 auf가 분리전철(PTKVZ)로 태깅된 경우는
    바로 뒤의 수량 표현(최대 4토큰, 문장부호 전까지)을 전치사구로 본다."""
    if tok.tag_ != 'PTKVZ':
        return list(tok.subtree)
    out = [tok]
    for t in tok.doc[tok.i + 1: tok.i + 5]:
        if t.is_punct:
            break
        out.append(t)
    return out


def de_values(s, mult=1):
    """독일어 숫자 문자열의 가능한 값들. '2.000' → {2000}, '2,5' → {2.5},
    '4,000'(영어식 표기가 섞인 경우) → {4000, 4.0}처럼 둘 다 가능하면 둘 다 돌려준다."""
    s = str(s).strip().rstrip('.')
    if s.lower() in NUMW:
        return {NUMW[s.lower()] * mult}
    vals = set()
    if re.fullmatch(r'\d+', s):
        vals.add(int(s))
    if re.fullmatch(r'\d{1,3}([.,]\d{3})+', s):               # 천 단위 구분
        vals.add(int(re.sub(r'[.,]', '', s)))
    if re.fullmatch(r'\d+[.,]\d+', s):                         # 소수점
        vals.add(float(s.replace(',', '.')))
    return {v * mult for v in vals}


def find_preps(doc):
    """um/auf + 수량 전치사구를 찾는다. exclude가 None이면 판정 대상 (시각·날짜·증감 아님 등은 제외 사유)."""
    out = []
    for tok in doc:
        word = tok.lemma_.lower() if tok.tag_ in ('APPR', 'APPRART') else tok.text.lower()
        if word not in ('um', 'auf'):
            continue
        if tok.tag_ == 'PTKVZ':
            nxt = tok.doc[tok.i + 1] if tok.i + 1 < len(tok.doc) else None
            if not nxt or not (nxt.tag_ == 'CARD' or nxt.text.lower() in NUMW or nxt.text.lower() in
                               ('die', 'das', 'ein', 'eine', 'etwa', 'rund', 'über', 'fast', 'knapp', 'mehr')):
                continue
        elif tok.tag_ not in ('APPR', 'APPRART'):
            continue
        sub = pp_tokens(tok)
        q = quantity(sub, tok.i)
        if not q:
            continue
        head = head_lemma(tok) if tok.tag_ != 'PTKVZ' else tok.head.lemma_.lower()
        words = [t.text.lower() for t in sub]
        why = None
        if 'uhr' in words:
            why = '시각'
        elif MONTHS & set(words):
            why = '날짜'
        elif word == 'um' and q[0] == 'num' and len(sub) > 1 and sub[1].text.lower() == 'die':
            why = '근사(um die)'
        elif q[0] == 'frac' and q[1] == 2 and q[2] == 1:
            why = '절반'
        elif any(w.endswith(('fach', 'fache', 'fachen')) for w in words):
            why = '배수'
        elif head not in CHANGE_VERBS and head not in CHANGE_NOUNS:
            why = '증감 표현 아님'
        out.append({'tok': tok, 'prep': word, 'head': head, 'qty': q,
                    'pp': ' '.join(t.text for t in sub), 'exclude': why})
    return out


SWAP = {'um': 'auf', 'auf': 'um', 'ums': 'aufs', 'aufs': 'ums'}
