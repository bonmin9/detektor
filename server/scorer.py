"""NLLB 대조 조건화: 같은 한국어 문장을 독일어 원문과 um↔auf를 바꾼 원문에 각각 조건으로 넣어 토큰별 로그확률을 구한다"""
import random

BATCH = 16
HALF_ON_CPU = False


def make_scorer(name):
    """(독일어 목록, 한국어 목록) → 문장별 {'sum', 'mean', 'ntok', 'tok': [(시작, 끝, 로그확률), ...]}"""
    import torch
    from transformers import AutoTokenizer, AutoModelForSeq2SeqLM
    dev = 'cuda' if torch.cuda.is_available() else 'cpu'
    dtype = torch.float16 if dev == 'cuda' else (torch.bfloat16 if HALF_ON_CPU else torch.float32)
    tok = AutoTokenizer.from_pretrained(name, src_lang='deu_Latn', tgt_lang='kor_Hang')
    model = AutoModelForSeq2SeqLM.from_pretrained(name, torch_dtype=dtype, low_cpu_mem_usage=True).to(dev).eval()
    print(f'모델 {name} ({dev}, {str(dtype).split(".")[-1]})')

    def offsets_for(ko, label_ids):
        """레이블 토큰마다 한국어 문자열에서의 (시작, 끝). 맞출 수 없으면 None."""
        enc = tok(ko, add_special_tokens=False, return_offsets_mapping=True)
        ids, offs = enc['input_ids'], enc['offset_mapping']
        for k in range(0, 3):                                  # 앞의 언어 코드 토큰 수만큼 밀려 있음
            if label_ids[k:k + len(ids)] == ids:
                out = [None] * len(label_ids)
                for j, o in enumerate(offs):
                    out[k + j] = tuple(o)
                return out
        return None

    @torch.no_grad()
    def score(de_list, ko_list):
        res = []
        for i in range(0, len(de_list), BATCH):
            de_b, ko_b = de_list[i:i + BATCH], ko_list[i:i + BATCH]
            enc = tok(de_b, text_target=ko_b, padding=True, truncation=True, max_length=256,
                      return_tensors='pt').to(dev)
            labels = enc['labels']
            labels[labels == tok.pad_token_id] = -100
            logits = model(**enc).logits.float()
            lp = torch.log_softmax(logits, -1)
            mask = labels != -100
            tlp = (lp.gather(-1, labels.clamp(min=0).unsqueeze(-1)).squeeze(-1) * mask).cpu()
            for b in range(len(de_b)):
                m = mask[b].cpu()
                lab = labels[b][m].tolist()
                vals = tlp[b][m].tolist()
                offs = offsets_for(ko_b[b], lab) or [None] * len(lab)
                res.append({'sum': sum(vals), 'mean': sum(vals) / len(vals), 'ntok': len(vals),
                            'tok': [(o[0], o[1], v) if o else (None, None, v) for o, v in zip(offs, vals)]})
            done = min(i + BATCH, len(de_list))
            if dev == 'cpu' and (done // BATCH) % 10 == 0:
                print(f'  {done}/{len(de_list)}', flush=True)
        return res
    return score


def mock_scorer(name):
    rng = random.Random(0)

    def score(de_list, ko_list):
        out = []
        for ko in ko_list:
            n = max(1, len(ko) // 2)
            vals = [-rng.random() for _ in range(n)]
            out.append({'sum': sum(vals), 'mean': sum(vals) / n, 'ntok': n,
                        'tok': [(2 * j, 2 * j + 2, v) for j, v in enumerate(vals)]})
        return out
    return score


def locate(t_orig, t_flip):
    """토큰별 (원문 − 대조) 차이가 가장 작은 토큰의 (시작, 끝). 위치를 모르면 (None, None)."""
    best = None
    for (s, e, a), (_, _, b) in zip(t_orig, t_flip):
        if s is None or e is None or e <= s:
            continue
        d = a - b
        if best is None or d < best[0]:
            best = (d, s, e)
    return (best[1], best[2]) if best else (None, None)
