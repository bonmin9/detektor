// 서버 호출은 확장 프로그램 쪽에서 한다 (웹페이지의 보안 정책에 막히지 않도록)
// 흐름: 처음 한 번 /register 로 사용자 토큰을 받아 저장 → /check 로 작업을 맡기고 작업 ID를 받음
//       → /jobs/{ID} 를 간격을 늘려 가며 확인하다가 끝나면 결과를 페이지에 넘김
const DEFAULT_SERVER = 'http://localhost:8000';
const POLL_FIRST = 500;      // 첫 확인까지 (ms)
const POLL_MAX = 4000;       // 확인 간격 상한 (ms)
const JOB_TIMEOUT = 180000;  // 이 시간 안에 안 끝나면 실패로 처리 (ms)

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function settings() {
  const s = await chrome.storage.local.get({ server: DEFAULT_SERVER, fine: false });
  return { server: s.server.replace(/\/+$/, ''), fine: s.fine };
}

// 토큰은 서버 주소별로 저장 (임시 서버 주소가 바뀌면 새로 등록)
async function getToken(server, renew = false) {
  const { tokens = {} } = await chrome.storage.local.get('tokens');
  if (tokens[server] && !renew) return tokens[server];
  const r = await fetch(`${server}/register`, { method: 'POST', headers: { 'ngrok-skip-browser-warning': '1' } });
  if (!r.ok) throw new Error(`등록 실패 ${r.status}: ${await r.text()}`);
  tokens[server] = (await r.json()).token;
  await chrome.storage.local.set({ tokens });
  return tokens[server];
}

// 토큰을 붙여 요청. 서버가 토큰을 모르면 (서버를 다시 켠 경우) 다시 등록하고 한 번 더 보냄
async function call(server, path, init = {}) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const token = await getToken(server, attempt > 0);
    const r = await fetch(`${server}${path}`, {
      ...init,
      // ngrok 무료 주소의 안내 페이지를 건너뛰는 헤더
      headers: { ...init.headers, Authorization: `Bearer ${token}`, 'ngrok-skip-browser-warning': '1' },
    });
    if (r.status === 401 && attempt === 0) continue;
    if (!r.ok) {
      const err = new Error(`서버 응답 ${r.status}: ${await r.text()}`);
      err.status = r.status;
      throw err;
    }
    return r.json();
  }
}

async function check(payload) {
  const { server, fine } = await settings();
  const body = JSON.stringify({ ...payload, fine });
  const t0 = Date.now();
  let job;
  for (let tries = 0; ; tries++) {
    try {
      job = await call(server, '/check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
      break;
    } catch (e) {
      if (e.status !== 429 || tries >= 2) throw e;
      await sleep(15000); // 1분 한도를 넘김: 잠시 뒤 다시
    }
  }
  let wait = POLL_FIRST;
  while (Date.now() - t0 < JOB_TIMEOUT) {
    await sleep(wait);
    await chrome.storage.local.get('server'); // 확장 프로그램 API를 불러 서비스 워커가 잠들지 않게 함
    let st;
    try {
      st = await call(server, `/jobs/${job.job_id}`);
    } catch (e) {
      if (e.status === 401 || e.status === 404) throw new Error('서버가 다시 켜져 작업이 사라졌습니다. 페이지를 새로고침하세요.');
      throw e;
    }
    if (st.status === 'done') return { ...st.result, seconds: Math.round((Date.now() - t0) / 100) / 10 };
    if (st.status === 'error') throw new Error(`서버 판정 오류: ${st.error}`);
    wait = Math.min(POLL_MAX, Math.round(wait * 1.5));
  }
  throw new Error('서버 응답이 너무 늦습니다 (3분 초과)');
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === 'check') {
    check(msg.payload)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((e) => sendResponse({ ok: false, error: String(e.message || e) }));
    return true; // 비동기 응답
  }
  if (msg.type === 'badge' && sender.tab) {
    chrome.action.setBadgeText({ tabId: sender.tab.id, text: msg.count ? String(msg.count) : '' });
    chrome.action.setBadgeBackgroundColor({ tabId: sender.tab.id, color: '#0F429D' });
  }
});
