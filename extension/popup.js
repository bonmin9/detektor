const $ = (id) => document.getElementById(id);
const show = (t) => { $('status').textContent = t; };

// '꼼꼼하게'는 detektor가 꺼져 있으면 흐리게 표시
const paint = () => {
  for (const id of ['nameFine', 'switchFine']) $(id).classList.toggle('off', !$('enabled').checked);
};

// 물음표 버튼: 설명 창 열고 닫기 (바깥을 누르거나 Esc로도 닫힘)
const setHelp = (open) => { $('helpPop').hidden = !open; $('helpBtn').setAttribute('aria-expanded', String(open)); };
$('helpBtn').addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); setHelp($('helpPop').hidden); });
$('helpClose').addEventListener('click', () => setHelp(false));
document.addEventListener('click', (e) => { if (!$('helpPop').hidden && !$('helpPop').contains(e.target)) setHelp(false); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setHelp(false); });

chrome.storage.local.get({ server: 'http://localhost:8000', fine: false, enabled: true }).then((s) => {
  $('enabled').checked = s.enabled;
  $('fine').checked = s.fine;
  $('server').value = s.server;
  paint();
});

// 토글은 저장 버튼 없이 바로 적용
$('enabled').addEventListener('change', async () => {
  await chrome.storage.local.set({ enabled: $('enabled').checked });
  paint();
});

$('fine').addEventListener('change', async () => {
  await chrome.storage.local.set({ fine: $('fine').checked });
});

// 개발용: 임시 서버 주소
$('save').addEventListener('click', async () => {
  const server = $('server').value.trim().replace(/\/+$/, '');
  if (!/^https?:\/\//.test(server)) return show('주소는 http:// 또는 https:// 로 시작해야 합니다.');
  await chrome.storage.local.set({ server });
  show('서버 설정을 저장했습니다. 번역할 페이지를 새로고침하세요.');
});

$('test').addEventListener('click', async () => {
  const server = $('server').value.trim().replace(/\/+$/, '');
  show('확인 중…');
  try {
    const r = await fetch(`${server}/health`, { headers: { 'ngrok-skip-browser-warning': '1' } });
    const h = await r.json();
    show(`연결됨 · ${h.model.split('/').pop()} · ${h.device} · LLM ${h.llm || '없음'} · 대기 ${h.queue}건`);
  } catch (e) {
    show(`연결 실패: ${e}\n서버가 켜져 있는지, 주소가 맞는지 확인하세요.`);
  }
});
