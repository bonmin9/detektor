# detektor

구글 페이지 번역이 독일어 **um / auf + 수량**을 잘못 옮긴 곳을 찾아 표시하는 크롬 확장 프로그램입니다.

| 원문 | 뜻 | 맞는 번역 | 흔한 오역 |
|---|---|---|---|
| Der Preis stieg **um** 20 Euro. | 변화량 | 가격이 20유로 **올랐다** | 가격이 20유로**로** 올랐다 |
| Der Preis stieg **auf** 20 Euro. | 결과값 | 가격이 20유로**로** 올랐다 | 가격이 20유로 올랐다 |

번역된 문장에서 의심되는 곳에 형광 표시를 하고, 마우스를 올리면 원문과 대안 번역을 보여 줍니다.

## 작동 방식

1. 확장 프로그램이 번역 전 독일어 원문을 저장해 두었다가, 번역이 끝나면 (원문, 번역) 쌍을 서버로 보냅니다.
2. 서버는 NLLB-200(distilled 1.3B)으로 같은 한국어 번역을 **원문**과 **um↔auf를 바꾼 원문**에 각각 조건으로 넣어 확률을 비교합니다(대조 조건화, Vamvas & Sennrich 2021).
3. 로그 우도비 `LLR = log P(번역 | 원문) − log P(번역 | 바꾼 원문)`가 기준값 **−0.535**보다 작으면 LLM(gpt-4o)이 한 번 더 확인하고 대안을 만듭니다.
4. 둘 다 오역이라고 하면 '의심'으로 표시합니다. '꼼꼼하게'를 켜면 LLR < 0인 문장도 LLM에 확인하고, 확신이 낮은 경우 약한 표시를 합니다.

기준값 −0.535는 정답 문장 388개의 LLR 분포에서 하위 5% 지점입니다(맞는 번역을 오역으로 잘못 알리는 비율 5%).

## 결과 (그룹 5겹 교차 검증)

실제 오역 비율을 4%로 가정해 정밀도와 1000문장당 오경보 수를 계산했습니다.

| 방법 | 재현율 | 정밀도 | 1000문장당 오경보 |
|---|---|---|---|
| NLLB만 (기준값 −0.535) | 0.85 | 0.41 | 49.5 |
| 기본 기준 → LLM 확인 | 0.75 | 0.57 | 22.3 |
| **NLLB 기준값 → LLM 확인 (최종)** | **0.693** | **0.85** | **4.9** |
| LLM만 | — | — | 228 |

- 최종 방법의 오경보율(맞는 번역을 오역으로 알리는 비율): 0.005
- LLM 대안 평가(268문장, 수량 표현 기준): 정확도 96.3% (um 98.2%, auf 93.3%)

## 폴더

```
colab_server.ipynb   Colab에서 서버를 켜는 노트북
server/              서버
  server.py          API 서버 (비동기 작업 대기열)
  german.py          독일어 um/auf + 수량 찾기
  korean.py          번역문에서 같은 수량 찾기
  scorer.py          NLLB 대조 조건화 채점
  llm.py             LLM 확인과 대안 생성
extension/           크롬 확장 프로그램
```

## 실행

### 1. 서버 (Colab, GPU)

1. `colab_server.ipynb`를 Colab에서 엽니다. 런타임 유형은 **T4 GPU**로 바꿉니다. CPU로는 매우 느립니다.
2. 왼쪽 열쇠 아이콘(보안 비밀)에 다음을 추가하고 노트북 액세스를 켭니다.
   - `OPENAI_API_KEY` (필수)
   - `OPENAI_MODEL` (선택, 기본 gpt-4o)
   - `NGROK_TOKEN` (선택. 없으면 Cloudflare 임시 주소를 씀)
3. 셀을 위에서부터 실행합니다. '주소 생성' 셀이 `https://….ngrok-free.app` 같은 주소를 출력합니다.

### 2. 확장 프로그램

1. 크롬에서 `chrome://extensions` → 개발자 모드 켜기 → **압축해제된 확장 프로그램을 로드합니다** → `extension/` 폴더 선택
2. 확장 프로그램 아이콘을 눌러 '서버 주소'에 1번에서 나온 주소를 넣고 **저장**, **연결 확인**
3. 독일어 페이지에서 우클릭 → **한국어로 번역**

Colab을 다시 켤 때마다 주소가 바뀌므로 2번의 주소도 다시 넣어야 합니다.

### 로컬에서 흐름만 시험하기 (모델 없이)

```bash
cd server
pip install -r requirements.txt
python -m spacy download de_core_news_sm
DETEKTOR_MOCK=1 uvicorn server:app --port 8000
```

모의 모드는 점수를 임의로 만들기 때문에 판정 결과에는 의미가 없습니다. 서버와 확장 프로그램이 연결되는지만 확인할 때 씁니다.

## 데이터

평가 데이터는 AI허브의 독일어–한국어 번역 말뭉치로 만들었습니다. AI허브 이용정책상 원본과 가공한 데이터 모두 재배포할 수 없어서 이 저장소에는 넣지 않았습니다. 서버는 데이터 없이 작동합니다.

> 이 연구는 과학기술정보통신부와 한국지능정보사회진흥원의 「지능정보산업 인프라 조성」 사업으로 구축된 AI허브 데이터를 활용했습니다.

## 참고 문헌

- Vamvas, J., & Sennrich, R. (2021). Contrastive Conditioning for Assessing Disambiguation in MT. *EMNLP*.
- Neyman, J., & Pearson, E. S. (1933). On the Problem of the Most Efficient Tests of Statistical Hypotheses. *Phil. Trans. Roy. Soc. A*, 231, 289–337.
- Dunning, T. (1993). Accurate Methods for the Statistics of Surprise and Coincidence. *Computational Linguistics*, 19(1), 61–74.
- NLLB Team (2022). No Language Left Behind: Scaling Human-Centered Machine Translation. arXiv:2207.04672.

---
2026년 2학기 독일어 데이터처리 PBL 과제
