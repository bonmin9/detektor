// detektor: 번역 전 독일어 원문을 문단별로 저장해 두었다가, 구글 페이지 번역이 끝나면
// (원문, 번역) 쌍을 서버로 보내고 '의심' 판정이 나온 곳에 하이라이트와 대안을 표시한다.
// 개발자 도구 콘솔에서 [detektor] 로그와 window.__detektor 로 상태를 확인할 수 있다.
(() => {
  const BLOCK = 'p,li,td,th,h1,h2,h3,h4,h5,h6,blockquote,figcaption,dt,dd,caption,div';
  const HAN = /[가-힣]/;
  const PREP = /\b(um|auf|ums|aufs)\b/i;
  const QTY = /\d|drittel|viertel|fünftel|zehntel|hälfte|prozent/i;
  const DEBOUNCE = 1500;
  // 보이지 않는 문자: 줄바꿈 위치 표시(soft hyphen), 폭 없는 공백 등. 서버로 보낼 때 지우고, 찾을 때 무시한다.
  const INVISIBLE = /[\u00ad\u200b-\u200d\u2060\ufeff]/g;
  const norm = (s) => (s || '').replace(INVISIBLE, '').replace(/\s+/g, ' ').trim();
  const SKIP = /[\s\u00ad\u200b-\u200d\u2060\ufeff]/;
  const log = (...a) => console.log('[detektor]', ...a);

  const state = { originals: new Map(), sent: new Set(), marks: [], errors: [], enabled: true, started: false, logged: -1 };
  window.__detektor = state;
  let nextId = 0;

  // ---------------------------------------------------------------- 1. 원문 저장
  function snapshot(root) {
    if (isTranslated()) return;
    const blocks = new Set();
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const b = n.parentElement && n.parentElement.closest(BLOCK);
      if (b) blocks.add(b);
    }
    for (const b of blocks) remember(b);
    if (state.originals.size !== state.logged) {
      state.logged = state.originals.size;
      log(`원문 저장: 후보 문단 ${state.originals.size}개`);
    }
  }

  // 문단 하나의 원문을 저장하거나 갱신한다. 번역 전에는 글자가 바뀔 때마다 다시 읽어서,
  // Gemini 답변처럼 글자가 이어서 나타나는 페이지에서도 끝까지 저장한다.
  function remember(b) {
    const text = norm(b.innerText);
    if (!text || HAN.test(text)) return; // 한국어가 섞였으면 원문으로 보지 않음 (번역 중이거나 한국어 문단)
    if (!PREP.test(text) || !QTY.test(text)) return;
    // 안쪽에 다른 후보 문단이 있으면 바깥 문단은 건너뜀 (중복 방지)
    if ([...b.querySelectorAll(BLOCK)].some((c) => c !== b && PREP.test(c.innerText || ''))) return;
    if (!b.dataset.dkId) {
      b.dataset.dkId = `dk${nextId++}`;
      log(`원문 후보 추가 (${state.originals.size + 1}개째):`, text.slice(0, 60));
    }
    if (!state.sent.has(b.dataset.dkId)) state.originals.set(b.dataset.dkId, text);
  }

  // ---------------------------------------------------------------- 2. 번역 감지
  // 크롬 번역이 붙이는 표시로 판단한다. 언어 표시(lang)가 ko로 바뀐 경우도 보되,
  // 처음부터 ko였던 페이지(Gemini처럼 화면이 한국어인 사이트)는 번역된 것으로 보지 않는다.
  const ORIG_LANG = (document.documentElement.lang || '').toLowerCase();
  function isTranslated() {
    const h = document.documentElement;
    const lang = (h.lang || '').toLowerCase();
    return /translated-(ltr|rtl)/.test(h.className) || (lang.startsWith('ko') && !ORIG_LANG.startsWith('ko'));
  }

  let timer = null;
  const observer = new MutationObserver((muts) => {
    if (tipTarget && !tipTarget.isConnected) hideTip(); // 번역이 바뀌어 표시가 사라지면 설명 상자도 닫음
    // 번역이 시작되면 원문 표시를 바로 걷어 냄. 남겨 두면 구글이 그 <span> 안에 번역문을 넣어
    // 원문 구절 표시가 번역문 위에 남고, 구절이 따로 떨어져 번역될 수도 있음
    if (isTranslated()) unwrap(document, '[data-dk-for$="-de"]');
    if (state.enabled && !isTranslated()) {
      // 새로 생긴 요소와, 글자가 바뀌거나 이어 붙은 문단을 다시 읽음
      const touched = new Set();
      for (const m of muts) {
        const t = m.type === 'characterData' ? m.target.parentElement : m.target;
        const b = t && t.closest && t.closest(BLOCK);
        if (b) touched.add(b);
        for (const n of m.addedNodes) if (n.nodeType === 1) snapshot(n);
      }
      for (const b of touched) remember(b);
    }
    clearTimeout(timer);
    timer = setTimeout(() => { collect(); applyMarks(); }, DEBOUNCE); // 잠잠해지면 수집하고 표시를 다시 그림
  });

  // ---------------------------------------------------------------- 3. 수집·전송
  function collect() {
    if (!state.enabled) return;
    const blocks = [];
    for (const [id, de] of state.originals) {
      if (state.sent.has(id)) continue;
      const el = document.querySelector(`[data-dk-id="${id}"]`);
      if (!el) continue;
      const ko = norm(el.innerText);
      if (!HAN.test(ko)) continue; // 아직 번역 안 됨
      blocks.push({ id, de, ko });
      state.sent.add(id);
    }
    if (!blocks.length) return;
    log(`서버로 ${blocks.length}개 문단 전송`);
    chrome.runtime.sendMessage({ type: 'check', payload: { url: location.href, blocks } }, (res) => {
      if (!res || !res.ok) {
        const err = res ? res.error : chrome.runtime.lastError?.message;
        state.errors.push(err);
        log('서버 오류:', err, '→ 확장 프로그램 아이콘을 눌러 서버 주소를 확인하세요');
        for (const b of blocks) state.sent.delete(b.id); // 다음에 다시 시도
        return;
      }
      log(`응답 (${res.data.seconds}초)`, res.data.results);
      for (const r of res.data.results)
        r.items.forEach((it, k) => {
          if (it.status === 'suspect' || it.status === 'weak') state.marks.push({ id: r.id, key: `${r.id}-${k}`, it });
        });
      applyMarks();
      chrome.runtime.sendMessage({ type: 'badge', count: state.marks.length });
    });
  }

  // ---------------------------------------------------------------- 4. 표시
  // 구글 번역의 '원본 보기'와 '번역'을 오갈 때 구글이 글자를 다시 그리므로, 그때마다 표시를 다시 그린다.
  // 지금 문단이 한국어면 번역문의 하이라이트 위치, 독일어면 원문의 um/auf 구절에 표시한다.
  function applyMarks() {
    if (!state.enabled) return;
    for (const { id, key, it } of state.marks) {
      const el = document.querySelector(`[data-dk-id="${id}"]`);
      if (!el) continue;
      const lang = HAN.test(el.innerText) ? 'ko' : 'de';
      const tag = `${key}-${lang}`;
      unwrap(el, `[data-dk-for^="${key}-"]:not([data-dk-for="${tag}"])`); // 다른 언어에서 그린 표시가 남아 있으면 걷어 냄
      if (el.querySelector(`[data-dk-for="${tag}"]`)) continue; // 이미 표시됨
      const needle = lang === 'ko' ? it.highlight : it.pp;
      const spans = wrapText(el, needle);
      const weak = it.status === 'weak';
      if (!spans.length) {
        // 위치를 못 찾으면 표시하지 않음 (같은 문단·언어에서 로그는 한 번만)
        if (el.dataset.dkMiss !== tag) { el.dataset.dkMiss = tag; log(`표시 위치를 못 찾음 (${lang}):`, needle); }
        continue;
      }
      for (const t of spans) {
        t.dataset.dkFor = tag;
        t.classList.add(weak ? 'dk-weak' : 'dk-mark');
        t.addEventListener('mouseenter', () => showTip(spans[0], it));
        t.addEventListener('mouseleave', hideTip);
      }
    }
  }

  // 문단 안에서 하이라이트 문자열을 찾아 <span>으로 감싼다.
  // 띄어쓰기 차이는 무시하고, 번역이 끼워 넣은 태그 때문에 여러 텍스트 조각에 걸쳐도 조각별로 감싼다.
  function wrapText(el, needle) {
    if (!needle) return [];
    const key = [...needle].filter((c) => !SKIP.test(c)).join('');
    const pos = []; // 공백 뺀 글자마다 [텍스트 노드, 원래 위치]
    let flat = '';
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      for (let i = 0; i < n.data.length; i++) if (!SKIP.test(n.data[i])) { pos.push([n, i]); flat += n.data[i]; }
    }
    const k = flat.indexOf(key);
    if (k < 0) return [];
    // 노드별로 [시작, 끝] 범위 모으기
    const ranges = new Map();
    for (const [n, i] of pos.slice(k, k + key.length)) {
      const r = ranges.get(n);
      ranges.set(n, r ? [r[0], i + 1] : [i, i + 1]);
    }
    const spans = [];
    for (const [n, [s, e]] of ranges) {
      const mid = n.splitText(s);
      mid.splitText(e - s);
      const span = document.createElement('span');
      mid.parentNode.replaceChild(span, mid);
      span.appendChild(mid);
      spans.push(span);
    }
    return spans;
  }

  let tip = null, tipTarget = null;
  function showTip(target, it) {
    hideTip();
    tip = document.createElement('div');
    tip.className = 'dk-tip notranslate';
    tip.setAttribute('translate', 'no'); // 구글 페이지 번역이 설명 상자를 다시 번역하지 않도록
    const meaning = it.prep === 'um' ? 'um: 변화량 (~만큼 늘다/줄다)' : 'auf: 결과값 (~로 늘다/줄다)';
    const head = it.status === 'weak'
      ? '번역 확인 권장 <span class="dk-weak dk-chip">확신 낮음</span>'
      : '번역 확인 권장';
    tip.innerHTML = `<b>${head}</b><div class="dk-row">${esc(meaning)}</div>` +
      (it.alternative ? `<div class="dk-row"><b>대안</b> ${esc(it.alternative)}</div>` : '') +
      (it.reason ? `<div class="dk-row dk-muted">${esc(it.reason)}</div>` : '') +
      `<div class="dk-row dk-muted">원문: ${esc(it.de)}</div>`;
    document.body.appendChild(tip);
    tipTarget = target;
    const r = target.getBoundingClientRect();
    tip.style.left = `${Math.min(window.scrollX + r.left, window.scrollX + document.documentElement.clientWidth - 380)}px`;
    tip.style.top = `${window.scrollY + r.bottom + 6}px`;
  }
  function hideTip() { if (tip) { tip.remove(); tip = null; tipTarget = null; } }
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // ---------------------------------------------------------------- 켜기/끄기
  // 끄면 표시를 모두 걷어 내고 서버로 보내지 않는다. 다시 켜면 기억해 둔 판정 결과로 다시 표시한다.
  // 표시용 <span>을 걷어 내고 글자만 남긴다
  function unwrap(root, sel) {
    for (const s of root.querySelectorAll(sel)) {
      const parent = s.parentNode;
      while (s.firstChild) parent.insertBefore(s.firstChild, s);
      parent.removeChild(s);
      parent.normalize();
    }
  }

  function clearMarks() {
    hideTip();
    unwrap(document, '[data-dk-for]');
  }

  function start() {
    state.started = true;
    snapshot(document.body);
    if (!state.originals.size && isTranslated()) log('이미 번역된 상태라 원문을 저장하지 못함 → 원본 보기 후 새로고침하세요');
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'lang'] });
    observer.observe(document.body, { subtree: true, childList: true, characterData: true });
    if (isTranslated()) collect();
  }

  // '꼼꼼하게'를 바꾸면 이미 판정한 문단에는 적용되지 않으므로 새로고침 안내를 띄움
  // (× 를 누르거나, 10초가 지나거나, 새로고침하면 사라짐. 아래 테두리의 막대가 남은 시간을 보여 줌)
  function showReloadNotice() {
    if (document.getElementById('dk-banner')) return;
    const bar = document.createElement('div');
    bar.id = 'dk-banner';
    bar.className = 'dk-banner notranslate';
    bar.setAttribute('translate', 'no');
    bar.setAttribute('role', 'status');
    bar.innerHTML = '<span class="dk-logo">detektor</span><span>새로고침 후 다시 번역해주세요.</span>' +
      '<button type="button" aria-label="닫기">×</button><div class="dk-progress"></div>';
    bar.querySelector('button').addEventListener('click', () => bar.remove());
    bar.querySelector('.dk-progress').addEventListener('animationend', () => bar.remove()); // 막대가 다 차면 닫힘
    document.body.appendChild(bar);
  }

  chrome.storage.onChanged.addListener((changes) => {
    if (changes.fine && state.enabled && changes.fine.oldValue !== changes.fine.newValue) showReloadNotice();
    if (!changes.enabled) return;
    state.enabled = changes.enabled.newValue !== false;
    log(state.enabled ? '켜짐' : '꺼짐');
    if (!state.enabled) {
      clearMarks();
      chrome.runtime.sendMessage({ type: 'badge', count: 0 });
    } else if (!state.started) {
      start();
    } else {
      collect();
      applyMarks();
      chrome.runtime.sendMessage({ type: 'badge', count: state.marks.length });
    }
  });

  // ---------------------------------------------------------------- 시작
  chrome.storage.local.get({ enabled: true }).then((s) => {
    state.enabled = s.enabled;
    if (state.enabled) start();
    else log('꺼져 있음 (확장 프로그램 아이콘에서 켤 수 있음)');
  });
})();
