"""detektor 서버

확장 프로그램이 문단 단위로 (독일어 원문, 한국어 번역)을 보내면
  1. 독일어에서 um/auf + 수량 구문을 찾고 (german.py, 평가 데이터와 같은 기준)
  2. 한국어 문단에서 같은 수량이 있는 문장을 찾아 짝짓고 (숫자 값 대조)
  3. NLLB 대조 조건화로 로그 우도비를 계산해 보정 기준(−0.535) 미만이면
  4. LLM이 확인하고 대안을 만든다. 둘 다 오역이라 하면 '의심'으로 돌려준다.
모든 판정은 logs/ 에 한 줄씩 남는다 (오류 분석용).

파일: german.py 독일어 분석 / korean.py 한국어 수량 찾기 / scorer.py NLLB 채점 / llm.py LLM 확인

요청 흐름 (비동기)
  POST /register           처음 한 번. 사용자 토큰을 발급 → 이후 요청에 'Authorization: Bearer <토큰>'
  POST /check              문단을 대기열에 넣고 바로 작업 ID를 돌려줌 (202)
  GET  /jobs/{작업 ID}     queued(대기 순번) → running → done(결과) / error
  모르는 토큰이면 401 → 확장 프로그램이 다시 등록함 (서버를 다시 켜면 토큰과 작업이 모두 사라지므로)
  판정은 작업자 스레드 하나가 대기열에서 하나씩 꺼내 처리 (GPU를 여러 요청이 동시에 쓰지 않도록)

실행 (이 폴더에서)
  pip install -r requirements.txt && python -m spacy download de_core_news_sm
  uvicorn server:app --port 8000
  확인: 브라우저에서 http://localhost:8000/health
환경변수 (.env)
  OPENAI_API_KEY, OPENAI_MODEL     LLM 확인용. 키가 없으면 NLLB 판정만 사용
  DETEKTOR_MODEL                   기본 facebook/nllb-200-distilled-1.3B
  DETEKTOR_THRESHOLD               기본 -0.535
  DETEKTOR_HALF=1                  CPU에서 bfloat16 (8GB 노트북은 켤 것, 기본 켜짐)
  DETEKTOR_MOCK=1                  모델 없이 흐름만 시험
  DETEKTOR_RATE                    사용자 한 명이 1분에 보낼 수 있는 문단 수 (기본 120)
"""
import hashlib, json, os, queue, secrets, threading, time
from collections import deque
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

load_dotenv()

import spacy                                    # noqa: E402
from kiwipiepy import Kiwi                      # noqa: E402

import scorer as sn                             # noqa: E402
from german import find_preps, SWAP             # noqa: E402
from korean import find_quantity, normalize     # noqa: E402

MODEL = os.getenv('DETEKTOR_MODEL', 'facebook/nllb-200-distilled-1.3B')
THRESHOLD = float(os.getenv('DETEKTOR_THRESHOLD', '-0.535'))
MOCK = os.getenv('DETEKTOR_MOCK') == '1'
RATE = int(os.getenv('DETEKTOR_RATE', '120'))
JOB_TTL = 600                                   # 끝난 작업 결과를 보관하는 시간 (초)
LOG_DIR = Path('logs')
LOG_DIR.mkdir(exist_ok=True)

app = FastAPI(title='detektor')


# 브라우저에서는 확장 프로그램이 보낸 요청만 받음 (파이썬 시험 스크립트처럼 브라우저 밖 요청은 상관없음)
app.add_middleware(CORSMiddleware, allow_origin_regex=r'^chrome-extension://[a-z]+$', allow_methods=['*'], allow_headers=['*'])

nlp = spacy.load('de_core_news_sm')
kiwi = Kiwi(num_workers=1)
sn.BATCH = 2
sn.HALF_ON_CPU = os.getenv('DETEKTOR_HALF', '1') == '1'
score = (sn.mock_scorer if MOCK else sn.make_scorer)(MODEL)
lock = threading.Lock()                         # 모델은 한 번에 한 요청만
cache = {}

llm_client, llm_model = None, None
if os.getenv('OPENAI_API_KEY') and not MOCK:
    from openai import OpenAI
    from llm import BASE, HINT, ask
    llm_client, llm_model = OpenAI(), os.getenv('OPENAI_MODEL', 'gpt-4o')
print(f'[detektor] 모델 {MODEL}, 기준값 {THRESHOLD}, LLM {llm_model or "없음 (NLLB만 사용)"}')


class Block(BaseModel):
    id: str
    de: str
    ko: str


class CheckRequest(BaseModel):
    url: str = ''
    fine: bool = False          # 꼼꼼하게: 로그 우도비가 0보다 작으면 LLM에 확인, 확신 낮은 의심은 'weak'
    blocks: list[Block]


def log(rec):
    rec['time'] = datetime.now().isoformat(timespec='seconds')
    with open(LOG_DIR / f'{datetime.now():%Y%m%d}.jsonl', 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def flip_in_sentence(sent, tok):
    """문장 안에서 해당 um/auf 토큰만 바꾼 독일어 문장"""
    w = tok.text
    new = SWAP[w.lower()]
    if w[0].isupper():
        new = new[0].upper() + new[1:]
    rel = tok.idx - sent.start_char
    text = sent.text
    return text[:rel] + new + text[rel + len(w):]


def korean_sentences(ko):
    """(문장, 문단 안 시작 위치, 형태소 (form, tag) 목록, 보정된 토큰)"""
    out = []
    for s in kiwi.split_into_sents(ko, return_tokens=True):
        toks = normalize(s.tokens)
        out.append({'text': s.text, 'start': s.start, 'toks': toks,
                    'ft': [(t.form, t.tag) for t in toks]})
    return out


def align(q, de_idx, n_de, ko_sents):
    """독일어 수량과 같은 값이 있는 한국어 문장. 여럿이면 문단 안 위치가 가까운 쪽."""
    cands = []
    for k, s in enumerate(ko_sents):
        pos = find_quantity(s['ft'], q)
        if pos:
            cands.append((k, pos))
    if not cands:
        return None, None
    target = de_idx / max(1, n_de) * len(ko_sents)
    return min(cands, key=lambda c: abs(c[0] - target))


def judge(de_sent, flipped, ko_sent):
    key = hashlib.md5(f'{de_sent}\t{ko_sent}'.encode()).hexdigest()
    if key in cache:
        return cache[key]
    with lock:
        a, b = score([de_sent, flipped], [ko_sent, ko_sent])
    llr = a['sum'] - b['sum']
    loc = sn.locate(a['tok'], b['tok'])
    res = {'llr': round(llr, 3), 'loc': loc}
    cache[key] = res
    return res


def llm_confirm(de_sent, ko_sent):
    if llm_client is None:
        return None
    ans = ask(llm_client, llm_model, BASE.format(hint=HINT, de=de_sent, ko=ko_sent))
    return {'verdict': ans.get('verdict', ''), 'reason': ans.get('reason', ''), 'corrected': ans.get('corrected', '')}


def pp_text(f):
    """원문에 표시할 독일어 구절: 문장에서 그대로 잘라 낸 연속된 글자 (전치사부터 수량까지).
    분석기가 이은 구절(f['pp'])은 원문 글자와 어긋날 수 있어 쓰지 않는다. 너무 길면 전치사 + 세 단어."""
    tok = f['tok']
    sub = [t for t in tok.subtree] if tok.tag_ != 'PTKVZ' else list(tok.doc[tok.i: tok.i + 5])
    sub = [t for t in sub if t.i >= tok.i and (not t.is_punct or t.text in ('%', '°'))] or [tok]
    text = tok.doc.text
    start, end = tok.idx, max(t.idx + len(t.text) for t in sub)
    if end - start > 40:
        last = tok.doc[min(tok.i + 3, len(tok.doc) - 1)]
        end = last.idx + len(last.text)
    return text[start:end]


def highlight_span(ko, q_char, loc):
    """번역문에 표시할 범위: 수량이 든 어절 (예: '3분의 1로').
    수량 뒤에 조사가 붙지 않았고('3분의 1 가량') NLLB가 짚은 토큰이 바로 다음 어절에 있으면 그 어절까지 넓힘.
    조사가 붙어 있으면('3분의 1로') 거기서 끝냄. 뒤의 동사('줄었다')까지 칠하지 않도록.
    짚은 토큰이 수량보다 앞이거나 멀리 떨어져 있으면 쓰지 않음. 앞쪽 토큰까지 잇다 보면
    '그룹의 지난 분기 수익은 3분의 1로'처럼 문장 앞부분이 통째로 칠해지기 때문.
    NLLB 토큰은 어절 중간에서 끊길 수 있어서('가량' → '가'), 마지막에 어절 끝까지 넓힘."""
    s, e = q_char
    if loc[0] is not None and loc[0] >= e and (e == len(ko) or ko[e].isspace()):
        nxt = e + 1                                  # 다음 어절의 시작
        end = nxt
        while end < len(ko) and not ko[end].isspace():
            end += 1
        if loc[0] < end:                             # 짚은 토큰이 바로 다음 어절 안
            e = loc[1]
    while s > 0 and not ko[s - 1].isspace() and ko[s - 1] not in '(["“‘':
        s -= 1
    while e < len(ko) and not ko[e].isspace() and ko[e] not in '.,!?;:)]"\'”’…':
        e += 1
    return s, e


@app.get('/health')
def health():
    try:
        import torch
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    except ImportError:
        device = 'mock'
    return {'ok': True, 'model': MODEL, 'threshold': THRESHOLD, 'llm': llm_model, 'mock': MOCK, 'cache': len(cache),
            'device': device, 'users': len(users), 'queue': jobs_q.qsize()}


def run_check(req: CheckRequest):
    t0 = time.time()
    results = []
    for blk in req.blocks:
        items = []
        doc = nlp(blk.de)
        sents = list(doc.sents)
        ko_sents = korean_sentences(blk.ko)
        for f in find_preps(doc):
            rec = {'url': req.url, 'block': blk.id, 'prep': f['prep'], 'pp': f['pp']}
            if f['exclude']:
                continue                                    # 다루지 않는 경우 (시각, 날짜, 증감 아님 …)
            sent = f['tok'].sent
            de_sent = sent.text
            k, pos = align(f['qty'], sents.index(sent), len(sents), ko_sents)
            if k is None:
                rec.update(status='unaligned', de=de_sent, ko=blk.ko)
                log(rec)
                items.append({'status': 'unaligned', 'de': de_sent})
                continue
            ks = ko_sents[k]
            flipped = flip_in_sentence(sent, f['tok'])
            j = judge(de_sent, flipped, ks['text'])
            q_char = (ks['toks'][pos[0]].start - ks['start'], ks['toks'][pos[1] - 1].start + ks['toks'][pos[1] - 1].len - ks['start'])
            hs, he = highlight_span(ks['text'], q_char, j['loc'])
            item = {'status': 'ok', 'de': de_sent, 'ko': ks['text'], 'prep': f['prep'], 'pp': pp_text(f), 'llr': j['llr'],
                    'highlight': ks['text'][hs:he]}
            strong = j['llr'] < THRESHOLD                       # 보정 기준 (기본 모드)
            weak = req.fine and not strong and j['llr'] < 0      # 꼼꼼하게에서만: 기본 기준(0)과 보정 기준 사이
            if strong or weak:
                llm = llm_confirm(de_sent, ks['text'])
                item['llm'] = llm
                if (llm is None and strong) or (llm is not None and '오역' in llm['verdict']):
                    item['status'] = 'suspect' if strong else 'weak'
                    item['alternative'] = (llm or {}).get('corrected', '')
                    item['reason'] = (llm or {}).get('reason', 'NLLB 판정 (LLM 미사용)')
                else:
                    item['status'] = 'llm_pass'                # NLLB는 의심했지만 LLM이 정상이라 함
            rec.update({k2: v for k2, v in item.items()}, flipped=flipped, fine=req.fine)
            log(rec)
            items.append(item)
        results.append({'id': blk.id, 'items': items})
    return {'results': results, 'seconds': round(time.time() - t0, 2)}


# ---------------------------------------------------------------- 사용자 토큰
users = {}                                      # 토큰 → {'created', 'recent': 최근 1분 동안 보낸 문단 시각}
jobs = {}                                       # 작업 ID → {'token', 'status', 'created', 'req', 'result', 'error'}
jobs_q = queue.Queue()
state_lock = threading.Lock()


@app.post('/register')
def register():
    token = secrets.token_urlsafe(24)
    with state_lock:
        users[token] = {'created': time.time(), 'recent': deque()}
    return {'token': token}


def current_user(authorization: str = Header('')):
    token = authorization.removeprefix('Bearer ').strip()
    if token not in users:
        raise HTTPException(401, {'code': 'unknown_token', 'message': '등록되지 않은 토큰 (다시 등록 필요)'})
    return token


# ---------------------------------------------------------------- 비동기 작업
def worker():
    while True:
        jid = jobs_q.get()
        job = jobs.get(jid)
        if job is None:
            continue
        job['status'], job['started'] = 'running', time.time()
        try:
            job['result'] = run_check(job.pop('req'))
            job['result']['waited'] = round(job['started'] - job['created'], 2)
            job['status'] = 'done'
        except Exception as e:                      # 판정 중 오류는 작업에만 기록하고 서버는 계속 돌림
            job['status'], job['error'] = 'error', f'{type(e).__name__}: {e}'
            print(f'[detektor] 작업 {jid} 오류: {job["error"]}')
        job['finished'] = time.time()


threading.Thread(target=worker, daemon=True).start()


def cleanup():
    now = time.time()
    with state_lock:
        for jid in [j for j, v in jobs.items() if v.get('finished') and now - v['finished'] > JOB_TTL]:
            del jobs[jid]


def queue_position(jid):
    """대기 중인 작업 가운데 몇 번째인지 (1부터)"""
    me = jobs[jid]['created']
    return sum(1 for v in list(jobs.values()) if v['status'] == 'queued' and v['created'] <= me)


@app.post('/check', status_code=202)
def check(req: CheckRequest, token: str = Depends(current_user)):
    cleanup()
    now = time.time()
    with state_lock:
        recent = users[token]['recent']
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) + len(req.blocks) > RATE:
            raise HTTPException(429, {'code': 'rate_limited', 'message': f'1분에 문단 {RATE}개까지 보낼 수 있음'})
        recent.extend([now] * len(req.blocks))
        jid = secrets.token_urlsafe(12)
        jobs[jid] = {'token': token, 'status': 'queued', 'created': now, 'req': req}
    jobs_q.put(jid)
    return {'job_id': jid, 'status': 'queued', 'position': queue_position(jid)}


@app.get('/jobs/{jid}')
def job_status(jid: str, token: str = Depends(current_user)):
    job = jobs.get(jid)
    if job is None or job['token'] != token:        # 다른 사람의 작업은 없는 것처럼
        raise HTTPException(404, {'code': 'unknown_job', 'message': '없는 작업 (끝난 지 오래되었거나 서버가 다시 켜짐)'})
    out = {'job_id': jid, 'status': job['status']}
    if job['status'] == 'queued':
        out['position'] = queue_position(jid)
    elif job['status'] == 'done':
        out['result'] = job['result']
    elif job['status'] == 'error':
        out['error'] = job['error']
    return out


class Pair(BaseModel):
    de: str
    ko: str


@app.post('/debug')
def debug(p: Pair):
    """문장 하나를 넣어 중간 결과를 모두 보기 (테스트용, 대기열 없이 바로 판정)"""
    r = run_check(CheckRequest(url='debug', blocks=[Block(id='debug', de=p.de, ko=p.ko)]))
    doc = nlp(p.de)
    r['found'] = [{'prep': f['prep'], 'pp': f['pp'], 'qty': f['qty'], 'head': f['head'], 'exclude': f['exclude']}
                  for f in find_preps(doc)]
    r['ko_sentences'] = [s['text'] for s in korean_sentences(p.ko)]
    return r
