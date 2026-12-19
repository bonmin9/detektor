"""LLM 확인: NLLB가 의심한 문장을 다시 판정하고, 오역이면 최소한으로 고친 대안을 받는다"""
import json, time


SYSTEM = '당신은 독일어→한국어 번역을 검수하는 전문가입니다.'
BASE = """독일어 원문과 한국어 번역을 비교해, 번역이 원문의 의미를 바꾼 곳이 있는지 판정하세요.
- 조사, 전치사, 수량·숫자 표현까지 단어 하나하나 정밀하게 대조하세요.
- 어색한 표현, 문체, 구어체 군더더기, 사소한 생략은 오역이 아닙니다. 의미(사실 관계)가 달라진 경우만 오역입니다.
- 오역이면, 원래 번역에서 틀린 부분만 최소한으로 고친 문장을 제시하세요. 다른 부분은 그대로 두세요.
- 오역이 아니면 corrected에는 번역을 그대로 쓰세요.{hint}

JSON으로만 답하세요:
{{"verdict": "오역" 또는 "정상", "reason": "판단 근거 한 문장", "corrected": "고친 문장"}}

독일어: {de}
한국어: {ko}"""
HINT = '\n- 특히 수량 앞의 전치사 um(변화량: "~만큼" 늘다/줄다)과 auf(결과값: "~로" 늘다/줄다)가 한국어에 정확히 반영됐는지 확인하세요.'


def ask(client, model, prompt, retries=5):
    """JSON 응답 하나. 일시적 오류(속도 제한 등)는 잠시 기다렸다 다시 묻는다."""
    msgs = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}]
    for k in range(retries):
        try:
            r = client.chat.completions.create(model=model, messages=msgs, temperature=0,
                                               response_format={'type': 'json_object'})
            return json.loads(r.choices[0].message.content)
        except Exception as e:
            if k == retries - 1:
                return {'verdict': '오류', 'reason': str(e)[:300], 'corrected': ''}
            time.sleep(2 ** k)
