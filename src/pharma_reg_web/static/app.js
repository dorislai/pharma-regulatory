// 法規比對頁面的前端程式。同一份程式用在兩個地方：自己電腦上的測試頁面（local），
// 和放到網路上的線上示範網站（hosted）。是哪一種由後端告訴它；兩邊不同的地方都標了「本機」或「線上示範」。
//
// 一次只顯示一個畫面：首頁（丟文件）→ 丟進去之後（六個步驟）→ 文件編輯器（審查意見像留言一樣標在文件上）
// → 確認定稿、歸檔。比對報告隨時可以從編輯器打開。另外有「檔案空間」「設定」，本機還有「之前的比對」。
// 檔案空間（資料夾、文件、每一個系統版本）存在瀏覽器的 IndexedDB 裡，不送到伺服器：線上示範網站的伺服器仍然不存任何東西。
//
// 這個檔案只做畫面：它透過 /api/ 底下的介面向後端要資料、送出請求，自己不做任何比對或檢查。
// 報告最上面那句結論是用報告裡的數字組出來的，沒有另外叫模型寫。
// 所有顯示在畫面上的文字（包含報告裡的引述）都是用 textContent 放進去的，不會被當成 HTML 執行。
// 不載入任何外部網站的資源。唯一的程式庫是顯示 Word 用的 docx-preview 與 JSZip：固定版本、跟著專案放在 static/vendor/，
// 只有打開 Word 文件時才從這個網站自己載入（說明在 static/vendor/README.md）。

(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  // 建立一個畫面元素。attrs 裡的 class、text、on 有特別的意思，其餘當作屬性。
  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'on') for (const [name, handler] of Object.entries(value)) node.addEventListener(name, handler);
      else if (value === true && key in node) node[key] = true;
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch (error) {
      return { error: `後端回了看不懂的內容（狀態 ${response.status}）。` };
    }
  }

  async function api(method, path, body) {
    const options = { method, headers: {} };
    if (method !== 'GET') {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body || {});
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch (error) {
      return { ok: false, status: 0, data: { error: offlineMessage() } };
    }
    return { ok: response.ok, status: response.status, data: await readJson(response) };
  }

  const state = {
    mode: document.body.dataset.mode || 'local',  // local：自己電腦上的測試頁面；hosted：公開的線上示範網站
    config: null,       // /api/config 的內容
    settings: null,     // 設定頁面要顯示的資料
    mainView: 'home',   // 主要動線現在在哪個畫面：home、running、estimate、report、editor、archived
    busy: false,        // 有比對正在跑
    request: null,      // 最近一次要比對的東西（文件、機構、補充說明）。文件留在這裡，重跑時不用重新上傳
    requestName: '',    // 那份文件的名稱（顯示用）
    requestText: null,  // 那份文件的文字（Promise）。跑完之後要在編輯器裡打開它
    requestWord: null,  // 那份文件如果是 Word：原本的檔案（ArrayBuffer）。編輯器照原樣顯示它，下載時把修改寫回它
    editor: null,       // 編輯器裡打開的那一份文件（檔案空間裡的紀錄、審查意見、能不能改）
    liveEditor: null,   // 比對還在跑、已經先打開的那一個編輯器（邊比對邊審）；跑完或沒跑完就清掉
    action: 'compare',  // 最近一次是直接比對、只估算，還是用真的模型
    events: [],         // 最近一次比對的進度事件（後端流程發出的，原樣收下）
    run: null,          // （本機）畫面上那一次比對的紀錄
    current: null,      // 畫面上那一份結果：報告、Markdown 文字、評分
    agencyFilter: 'all',  // 報告裡「需要處理的項目」只看哪個機構
    showAll: {},        // 報告裡哪幾種判定已經按了「顯示全部」
    estimate: null,     // （本機）最近一次估算；要用真的模型時，確認要綁在這一份估算上
    ownSettings: null,  // （線上示範）訪客存在自己瀏覽器裡的設定；沒有就是用網站的預設
    ownSettingsOk: false,  // 那一份設定通過了後端的檢查，可以拿來用
  };

  const hosted = () => state.mode === 'hosted';

  function offlineMessage() {
    return hosted()
      ? '連不到網站。請確認網路連線，稍後再試一次。'
      : '連不到測試頁面的後端。它可能已經被關掉了；請回到啟動它的視窗看看，必要時重新啟動。';
  }

  // （線上示範）訪客調整的設定存在他自己的瀏覽器裡，伺服器不存。
  // 瀏覽器不給讀寫時（例如無痕模式、關掉了網站資料）不能讓頁面壞掉：讀不到就當作沒有。
  const STORAGE_KEY = 'pharma-reg-web.settings.v1';
  const browserSettings = {
    read() {
      try {
        const saved = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || 'null');
        return saved && typeof saved.settings === 'object' && saved.settings !== null ? saved.settings : null;
      } catch (error) {
        return null;
      }
    },
    write(settings) {
      try {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ settings }));
        return true;
      } catch (error) {
        return false;
      }
    },
    clear() {
      try {
        window.localStorage.removeItem(STORAGE_KEY);
        return true;
      } catch (error) {
        return false;
      }
    },
  };

  // 六種判定在畫面上的樣式名稱，以及「需要處理」時的先後（愈前面愈嚴重）
  const VERDICT_KIND = { '不符合': 'fail', '部分符合': 'partial', '文件未提及': 'silent', '符合': 'pass', '不適用': 'na' };
  const KIND_LABEL = { fail: '不符合', partial: '部分符合', silent: '文件未提及', review: '需人工確認', pass: '符合', na: '不適用' };
  const NEEDS_ACTION = ['fail', 'partial', 'silent', 'review'];
  const FIRST_SHOWN = 5;  // 每一種判定先顯示幾筆
  const STEPS_BY_AI = new Set(['identify_agencies', 'judge']);

  // 報告最上面、結論旁邊一定要看得到的那一句：這些判定不是真的
  const NOT_REAL_HOSTED = '示範用，判定不是真的';
  const NOT_REAL_LOCAL = '假大腦，判定不是真的';

  function localTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? String(iso || '') : date.toLocaleString('zh-TW', { hour12: false });
  }

  function localDate(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? String(iso || '') : date.toLocaleDateString('zh-TW');
  }

  function checkedValue(name) {
    const input = document.querySelector(`input[name="${name}"]:checked`);
    return input ? input.value : null;
  }

  function tag(kind, text) {
    return h('span', { class: `tag v-${kind}`, text: text || KIND_LABEL[kind] });
  }

  // ════════════════════════════════════════════════════════════
  // 一次只顯示一個畫面
  // ════════════════════════════════════════════════════════════

  const VIEWS = ['home', 'running', 'estimate', 'report', 'editor', 'archived', 'history', 'files', 'settings'];
  const WIDE_VIEWS = new Set(['editor', 'files']);  // 這兩個畫面要比較寬：左右兩欄

  function show(name, focus) {
    for (const view of VIEWS) $(`view-${view}`).hidden = view !== name;
    document.body.classList.toggle('is-wide', WIDE_VIEWS.has(name));
    if (typeof renderSidebar === 'function') renderSidebar();
    if (name === 'editor' && typeof scheduleLayout === 'function') scheduleLayout();
    for (const link of document.querySelectorAll('.topnav a')) {
      if (link.getAttribute('href') === `#${name}`) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    if (focus) {
      const heading = $(`view-${name}`).querySelector('h1');
      if (heading) heading.focus();
      window.scrollTo(0, 0);
    }
  }

  // 主要動線換畫面（首頁 → 丟進去之後 → 報告）。人如果正在看設定，就把他帶回主要動線。
  function goMain(name) {
    state.mainView = name;
    $('back-to-report').hidden = !(name === 'home' && state.current);  // 手上還有一份報告時，首頁給一個回去看的連結
    $('to-editor').hidden = !(name === 'report' && state.editor);      // 從編輯器打開報告時，給一個回去的按鈕
    if (['#settings', '#history', '#files'].includes(location.hash)) history.replaceState(null, '', '#home');
    show(name, true);
  }

  function route() {
    if (location.hash === '#settings') {
      show('settings', true);
      if (!state.settings) loadSettings();
    } else if (location.hash === '#history' && !hosted()) {
      show('history', true);
      loadHistory();
    } else if (location.hash === '#files') {
      show('files', true);
      renderFiles();
    } else {
      show(state.mainView, false);
    }
  }
  window.addEventListener('hashchange', route);

  // 左上角的名稱：回首頁。比對正在跑的時候留在進度畫面，不讓它被蓋掉。
  document.querySelector('.brand').addEventListener('click', (event) => {
    event.preventDefault();
    goMain(state.busy ? state.mainView : 'home');
  });
  $('new-review').addEventListener('click', () => {
    autosave();
    if (!state.busy) { clearAttachment(); $('note-input').value = ''; formError(''); }
    if (['#settings', '#history', '#files'].includes(location.hash)) history.replaceState(null, '', '#home');
    goMain(state.busy ? state.mainView : 'home');
  });
  $('back-to-report-button').addEventListener('click', () => goMain('report'));
  $('again').addEventListener('click', () => goMain('home'));
  $('to-editor').addEventListener('click', () => goMain('editor'));
  $('estimate-back').addEventListener('click', () => goMain('home'));

  // ════════════════════════════════════════════════════════════
  // 一開始：讀後端的狀態
  // ════════════════════════════════════════════════════════════

  async function loadConfig() {
    const result = await api('GET', '/api/config');
    const problems = clear($('page-problems'));
    if (!result.ok) {
      problems.append(h('p', { class: 'notice is-error', text: result.data.error }));
      return false;
    }
    const config = result.data;
    state.config = config;
    state.mode = config.mode || 'local';
    if (config.settings_problem) {
      problems.append(h('p', { class: 'notice is-error' }, config.settings_problem, hosted() ? ' 現在沒辦法比對。' : ' 在修好之前不能比對。'));
    }
    if (config.snapshot_problem) {
      problems.append(h('p', { class: 'notice is-error' }, `法規資料有問題，現在沒辦法比對：${config.snapshot_problem}`));
    }
    renderExamples(config);
    renderAgencyChoices(config);
    renderRealBrainChoice(config);
    $('dropzone-hint').textContent = config.accepted_extensions.join('、');
    if (!hosted()) {
      $('override-name').textContent = (config.settings && config.settings.override_file) || 'pipeline.local.toml';
      $('history-help').textContent = `報告存在這台電腦的 ${config.output_folder}，點一筆就能重新打開。`;
      $('footer-text').textContent = `法規比對　本機測試頁面（工具版本 ${config.version}）`;
    }
    updateAvailability();
    return true;
  }

  function blocked() {
    const config = state.config;
    return !config || Boolean(config.settings_problem) || Boolean(config.snapshot_problem);
  }

  function updateAvailability() {
    const off = blocked() || state.busy;
    $('dropzone').disabled = off;
    $('composer').classList.toggle('is-busy', state.busy);
    $('dropzone-title').textContent = state.busy ? '送出中…' : '把文件拖到這裡，或點一下選檔';
    $('send-start').disabled = off || !state.pendingFile;
    $('paste-start').disabled = off;
    for (const button of document.querySelectorAll('#example-buttons button')) button.disabled = off;
  }

  function setBusy(busy) {
    state.busy = busy;
    updateAvailability();
  }

  function renderExamples(config) {
    const box = clear($('example-buttons'));
    const available = config.examples.filter((example) => example.available);
    $('examples-label').textContent = available.length ? '沒有文件？用範例試試' : '（內建範例現在讀不到）';
    for (const example of available) {
      // 一張卡片：短短的名稱，下面一行說明；按了就直接開始
      box.append(h('button', {
        type: 'button', class: 'example-card', title: `${example.title}：${example.description}`,
        on: { click: () => begin({ kind: 'example', id: example.id }, example.file_name) },
      }, h('strong', { text: example.label || example.title }), h('span', { text: example.description || example.title })));
    }
  }

  // 輸入框下面的「機構」：自動判斷、只對照其中一個、全部都對照
  function renderAgencyChoices(config) {
    const select = clear($('agency-select'));
    select.append(h('option', { value: 'auto', text: '自動判斷' }));
    for (const agency of config.agencies) select.append(h('option', { value: agency.code, text: agency.code, title: agency.name }));
    if (config.agencies.length > 1) select.append(h('option', { value: 'all', text: config.agencies.map((agency) => agency.code).join('＋') }));
  }

  // （本機）真的模型：啟動時有加旗標、環境裡有金鑰才會出現，而且收在展開的進階區裡。
  function renderRealBrainChoice(config) {
    const real = config.brain.real;
    $('action-real').hidden = !real.available;
    if (!real.available) return;
    $('action-real-text').textContent =
      `用真的模型比對${real.model ? `（${real.model}）` : ''}：會產生費用，先看估算再確認`;
    if (!real.packages_installed) {
      $('action-real-radio').disabled = true;
      $('action-real-text').textContent = '用真的模型比對：還不能用，缺少選用的相依套件（關掉頁面後執行 uv sync --extra agent 再啟動）';
    }
  }

  // 首頁上傳區旁邊那一行提醒。本機選了真的模型時，要換成另一句更醒目的。
  function updateNotice() {
    if (hosted()) return;
    const real = checkedValue('action') === 'real';
    const line = $('notice-local');
    line.classList.toggle('is-real', real);
    line.textContent = real
      ? '已選用真的模型：會產生費用，文件內容會送到模型供應商。丟進文件後會先顯示估算，請你確認。'
      : '目前是假大腦，判定不是真的。';
  }

  // ════════════════════════════════════════════════════════════
  // 畫面 1：首頁——丟進文件就開始
  // ════════════════════════════════════════════════════════════

  function formError(message) {
    const box = $('form-error');
    box.hidden = !message;
    box.textContent = message || '';
    if (message) box.scrollIntoView({ block: 'nearest' });
  }

  function toBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    for (let start = 0; start < bytes.length; start += 0x8000) {
      binary += String.fromCharCode.apply(null, bytes.subarray(start, start + 0x8000));
    }
    return btoa(binary);
  }

  // 輸入框下面選的機構。自動判斷就是 null（由大腦從文件判斷）。
  function chosenAgencies() {
    const value = $('agency-select').value;
    if (!value || value === 'auto') return null;
    if (value === 'all') return state.config.agencies.map((agency) => agency.code);
    return [value];
  }

  // 丟進文件、按範例、或貼上文字之後都走這裡：照展開區的設定組成一次請求，然後直接開始。
  function begin(documentSpec, name, wordBytes) {
    if (state.busy || blocked()) return undefined;
    formError('');
    const agencies = chosenAgencies();
    state.request = { document: documentSpec, agencies, note: $('note-input').value };
    state.requestName = name;
    state.requestText = documentText(documentSpec);
    state.requestWord = wordBytes || null;
    state.action = hosted() ? 'compare' : (checkedValue('action') || 'compare');
    if (state.action === 'compare') return runComparison(state.request, { brain: 'fake' });
    return showEstimate(state.request, state.action === 'real');
  }

  async function beginWithFile(file) {
    if (!file) return undefined;
    const word = /\.docx$/i.test(file.name);
    if (file.size > 2000000) {
      return formError(word
        ? '這個 Word 檔太大了（通常是因為裡面有圖片）。請另存一份不含圖片的版本，或把文字貼上。'
        : '這個檔案太大了。請先把文件拆成幾份分開比對。');
    }
    const bytes = await file.arrayBuffer();
    const content = toBase64(bytes);
    if (!word) return begin({ kind: 'file', name: file.name, content_base64: content }, file.name);
    // Word：先請後端把內文取成純文字（不存檔），比對和編輯器用的就是同一份文字，審查意見才標得回去
    if (state.busy || blocked()) return undefined;
    setBusy(true);
    const result = await api('POST', '/api/word/extract', { document: { kind: 'file', name: file.name, content_base64: content } });
    setBusy(false);
    if (!result.ok) return formError(result.data.error);
    // 原本的 Word 檔留在這一頁（之後存進檔案空間）：編輯器照原樣顯示它，下載時把修改寫回它
    return begin({ kind: 'text', name: result.data.name, text: result.data.text }, result.data.name, bytes);
  }

  // 輸入框：先附上文件（點一下選檔，或把檔案拖進輸入框），想補充就打字，按送出才開始。
  function fileSize(bytes) {
    return bytes >= 1000000 ? `${(bytes / 1000000).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1000))} KB`;
  }
  function attachFile(file) {
    if (!file || state.busy) return undefined;
    formError('');
    state.pendingFile = file;
    $('attached-name').textContent = file.name;
    $('attached-size').textContent = `${/\.docx$/i.test(file.name) ? 'Word' : '文字檔'} · ${fileSize(file.size)}`;
    $('attached').hidden = false;
    $('dropzone').hidden = true;
    updateAvailability();
    $('note-input').focus();
    return undefined;
  }
  function clearAttachment() {
    state.pendingFile = null;
    $('attached').hidden = true;
    $('dropzone').hidden = false;
    updateAvailability();
  }
  async function sendAttached() {
    const file = state.pendingFile;
    if (!file || state.busy || blocked()) return undefined;
    clearAttachment();
    return beginWithFile(file);
  }
  $('dropzone').addEventListener('click', () => $('file-input').click());
  $('file-input').addEventListener('change', (event) => {
    const file = event.target.files[0];
    event.target.value = '';  // 清掉，下次選同一個檔案也會觸發
    attachFile(file);
  });
  $('attached-remove').addEventListener('click', () => { clearAttachment(); $('dropzone').focus(); });
  $('send-start').addEventListener('click', sendAttached);
  $('note-input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && state.pendingFile) {
      event.preventDefault();
      sendAttached();
    }
  });
  for (const name of ['dragenter', 'dragover']) {
    $('composer').addEventListener(name, (event) => {
      event.preventDefault();
      if (!$('dropzone').disabled) $('composer').classList.add('is-over');
    });
  }
  $('composer').addEventListener('dragleave', (event) => {
    if (!$('composer').contains(event.relatedTarget)) $('composer').classList.remove('is-over');
  });
  $('composer').addEventListener('drop', (event) => {
    event.preventDefault();
    $('composer').classList.remove('is-over');
    if (state.busy || blocked()) return undefined;
    const files = event.dataTransfer ? event.dataTransfer.files : null;
    if (!files || !files.length) return formError('拖進來的不是檔案。請拖一個 Word（.docx）、.md 或 .txt 檔，或改用「貼上文件內容」。');
    if (files.length > 1) return formError('一次只能比對一份文件。請只拖一個檔案進來。');
    return attachFile(files[0]);
  });
  // 檔案沒拖準、掉在輸入框外面時，不要讓瀏覽器把頁面換成那個檔案
  for (const name of ['dragover', 'drop']) {
    window.addEventListener(name, (event) => {
      if (!event.target.closest || !event.target.closest('#composer')) event.preventDefault();
    });
  }

  $('paste-toggle').addEventListener('click', () => {
    const open = $('paste-area').hidden;
    $('paste-area').hidden = !open;
    $('paste-toggle').setAttribute('aria-expanded', String(open));
    if (open) $('text-input').focus();
  });
  $('paste-start').addEventListener('click', () => {
    const text = $('text-input').value;
    if (!text.trim()) return formError('還沒有貼上文字。');
    return begin({ kind: 'text', name: '', text }, '貼上的文字');
  });

  $('options').addEventListener('change', (event) => {
    if (event.target.name === 'action') updateNotice();
    formError('');
  });

  // （線上示範）訪客有自己的設定時，每一次請求都連同文件一起送出，由後端檢查。
  function withOwnSettings(request) {
    return hosted() && state.ownSettingsOk ? { ...request, settings: state.ownSettings } : request;
  }

  // ════════════════════════════════════════════════════════════
  // 畫面 2：丟進去之後——六個步驟
  // ════════════════════════════════════════════════════════════

  function renderSteps(list) {
    clear(list);
    const steps = (state.config && state.config.steps) || [];
    for (const step of steps) {
      const byAi = STEPS_BY_AI.has(step.code);
      list.append(h('li', { class: 'step is-waiting', 'data-step': step.code },
        h('span', { class: `dot ${byAi ? 'dot-ai' : 'dot-code'}`, role: 'img', 'aria-label': byAi ? 'AI 做的' : '程式做的' }),
        h('span', { class: 'step-name', text: step.name }),
        h('span', { class: 'step-state', text: '' }),
        h('span', { class: 'step-result' }),
        h('progress', { max: '1', value: '0', hidden: true })));
    }
  }

  // 每一步做完之後那個「很短的結果」：機構用小標籤，條數用數字，其餘取流程訊息裡最要緊的那一段。
  function shortResult(event) {
    const message = event.message || '';
    if (!message) return [];
    if (event.step === 'identify_agencies' && event.status === 'finished') {
      const [names, basis] = message.split('（');
      return [...names.split('、').map((name) => h('span', { class: 'agency-tag', text: name })),
        basis ? h('span', { text: basis.replace('）', '') }) : null];
    }
    if (event.step === 'load_clauses' && event.status === 'finished') return [message.split('，')[0]];
    if (event.step === 'read_document' && event.status === 'finished') return [message.split('，').pop()];
    return [message];
  }

  // 把一則進度事件（後端流程發出的 ProgressEvent，原樣送來）畫到某一份步驟清單上。
  function applyEvent(event, list) {
    const item = list.querySelector(`[data-step="${event.step}"]`);
    if (!item) return;
    const stateText = item.querySelector('.step-state');
    const result = item.querySelector('.step-result');
    const bar = item.querySelector('progress');
    item.classList.remove('is-waiting', 'is-started', 'is-finished', 'is-failed');
    if (event.status === 'started' || event.status === 'progress') {
      item.classList.add('is-started');
      stateText.textContent = '進行中';
      if (event.total) {
        bar.hidden = false;
        bar.max = event.total;
        bar.value = event.current || 0;
        const count = `第 ${event.current || 0}／共 ${event.total} 條`;
        bar.setAttribute('aria-label', `${event.name}：${count}`);
        clear(result).append(count);
      }
    } else if (event.status === 'finished') {
      item.classList.add('is-finished');
      stateText.textContent = '✓ 完成';
      bar.hidden = true;
      clear(result).append(...shortResult(event));
    } else if (event.status === 'failed') {
      item.classList.add('is-failed');
      stateText.textContent = '✕ 停在這裡';
      bar.hidden = true;
      clear(result);
    }
  }

  function onProgress(event) {
    state.events.push(event);
    applyEvent(event, $('step-list'));
    liveProgress(event);
  }

  // quiet：只把進度畫面準備好，不切過去（送出之後要直接打開編輯器的時候）
  function showRunning(name, quiet) {
    state.events = [];
    state.run = null;
    state.current = null;
    renderSteps($('step-list'));
    $('running-verb').textContent = '正在比對';
    $('running-name').textContent = name || '';
    $('running-note').hidden = false;
    $('run-failure').hidden = true;
    clear($('run-failure'));
    if (!quiet) goMain('running');
  }

  // 讀後端串流送回來的訊息：progress 是一則進度，findings 是剛判定完的一批（報告裡 clauses 的項目），done 是最後一則。
  // 回傳 done 的內容；連線中途斷掉、沒收到最後一則，就回傳 null。
  async function follow(response) {
    let done = null;
    const handle = (block) => {
      let event = 'message';
      const data = [];
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      }
      if (!data.length) return;
      const payload = JSON.parse(data.join('\n'));
      if (event === 'progress') onProgress(payload);
      else if (event === 'findings') onFindings(payload);
      else if (event === 'done') done = payload;
    };
    try {
      if (!response.body || !response.body.getReader) {  // 很舊的瀏覽器：等全部送完再一次處理
        (await response.text()).split('\n\n').forEach(handle);
        return done;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      for (;;) {
        const chunk = await reader.read();
        buffer += decoder.decode(chunk.value || new Uint8Array(), { stream: !chunk.done });
        let cut = buffer.indexOf('\n\n');
        while (cut >= 0) {
          handle(buffer.slice(0, cut));
          buffer = buffer.slice(cut + 2);
          cut = buffer.indexOf('\n\n');
        }
        if (chunk.done) break;
      }
      if (buffer.trim()) handle(buffer);
    } catch (error) {
      return done;
    }
    return done;
  }

  // 開始一次比對。後端在同一個回應裡把進度一則一則送回來，最後一則帶著報告。
  async function runComparison(request, extra) {
    if (state.busy) return undefined;
    setBusy(true);
    let response;
    try {
      response = await fetch('/api/compare', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(withOwnSettings({ ...request, ...extra })),
      });
    } catch (error) {
      setBusy(false);
      goMain('home');
      return formError(offlineMessage());
    }
    if (!response.ok) {  // 還沒開始就被拒絕（格式不支援、文件是空的…）：留在首頁，把原因講清楚
      const data = await readJson(response);
      setBusy(false);
      if (data.running) return followExisting(data.running);  // （本機）已經有一個在跑：接上去看它的進度
      goMain('home');
      return formError(data.error);
    }
    // 送出之後直接打開編輯器：文件先顯示出來，審查意見邊比對邊出現。拿不到文件內容時才顯示步驟畫面
    showRunning(state.requestName, true);
    state.liveEditor = null;
    if (!(await openLiveEditor(Boolean(extra && extra.brain === 'real')))) goMain('running');
    const done = await follow(response);
    setBusy(false);
    return showOutcome(done);
  }

  function showOutcome(done) {
    if (!done) return showFailure('lost', '');
    state.run = done.run || null;
    if (done.status !== 'finished') {
      const failed = [...state.events].reverse().find((event) => event.status === 'failed');
      return showFailure(failed && failed.step === 'identify_agencies' ? 'agency' : 'other', done.error || '');
    }
    const current = {
      report: done.report, markdown: done.markdown, hasMarkdown: typeof done.markdown === 'string',
      score: done.score, runId: done.run ? done.run.id : null,
    };
    return startReview(current);  // 跑完：直接在編輯器裡打開文件；拿不到文件內容時才只顯示報告
  }

  // 沒有跑完：停在失敗的那一步，用一句白話說明，並直接給下一步的按鈕。
  // 編輯器已經打開（邊比對邊審）時，同樣的內容顯示在編輯器最上面。
  function showFailure(kind, detail) {
    const live = liveEditorShown();
    const box = clear(live ? $('editor-failure') : $('run-failure'));
    $('running-verb').textContent = '沒有跑完';
    $('running-note').hidden = true;
    const another = h('button', { type: 'button', class: 'button', text: '換一份文件', on: { click: () => goMain('home') } });
    const canRetry = Boolean(state.request);  // 文件還在這一頁的記憶體裡，才有辦法用同一份重跑
    if (kind === 'agency' && canRetry) {
      const agencies = (state.config && state.config.agencies) || [];
      const retry = (codes) => () => retryWithAgencies(codes);
      box.append(
        h('p', { class: 'failure-title', text: '看不出這份文件要送哪個機構。' }),
        h('p', { text: '選一個，用同一份文件再比對一次：' }),
        h('div', { class: 'button-row' },
          agencies.map((agency) => h('button', {
            type: 'button', class: 'button is-primary', text: `對照 ${agency.code}`, title: agency.name, on: { click: retry([agency.code]) },
          })),
          agencies.length > 1 ? h('button', {
            type: 'button', class: 'button', text: agencies.length === 2 ? '兩個都對照' : '全部都對照',
            on: { click: retry(agencies.map((agency) => agency.code)) },
          }) : null,
          another));
    } else if (kind === 'agency') {
      box.append(
        h('p', { class: 'failure-title', text: '看不出這份文件要送哪個機構。' }),
        h('p', { text: '重新丟一次文件，並在「補充說明」裡指定要對照的機構。' }),
        h('div', { class: 'button-row' }, another));
    } else if (kind === 'lost') {
      box.append(
        h('p', { class: 'failure-title', text: '連線中途斷了，沒有收到結果。' }),
        h('p', { text: hosted() ? '請再試一次。' : '比對可能還在這台電腦上繼續跑；跑完之後可以從「之前的比對」打開。' }),
        h('div', { class: 'button-row' },
          canRetry ? h('button', { type: 'button', class: 'button is-primary', text: '再試一次', on: { click: () => retryWithAgencies(state.request.agencies) } }) : null,
          another));
    } else {
      box.append(
        h('p', { class: 'failure-title', text: '這一份沒有比對完。' }),
        h('p', { text: detail || '（沒有錯誤訊息）' }),
        h('div', { class: 'button-row' }, another));
    }
    if (detail && kind === 'agency') {
      box.append(h('details', null, h('summary', { text: '看詳細的原因' }), h('p', { text: detail })));
    }
    box.hidden = false;
    stopLive();
    if (!live && state.mainView !== 'running') goMain('running');
    const first = box.querySelector('button');
    if (first) first.focus();
  }

  // 用同一份文件、改成指定機構再跑一次。文件留在這一頁的記憶體裡，不用重新上傳。
  function retryWithAgencies(codes) {
    state.request = { ...state.request, agencies: codes };
    if (state.action === 'real') return showEstimate(state.request, true);  // 真的模型：機構變了，要重新估算與確認
    return runComparison(state.request, { brain: 'fake' });
  }

  // （本機）接上一個已經在跑的比對：重新整理頁面之後，或開始時發現已經有一個在跑。
  async function followExisting(runId) {
    setBusy(true);
    showRunning('');
    state.request = null;
    state.requestText = null;
    state.requestWord = null;
    let response = null;
    try {
      response = await fetch(`/api/runs/${runId}/events`);
    } catch (error) {
      response = null;
    }
    if (response && response.ok) await follow(response);
    setBusy(false);
    return openRun(runId);
  }

  // （本機）從「之前的比對」打開某一次：跑完的顯示報告，沒跑完的顯示停在哪一步。
  async function openRun(runId) {
    const result = await api('GET', `/api/runs/${runId}`);
    if (!result.ok) {
      goMain('home');
      return formError(result.data.error);
    }
    const run = result.data.run;
    if (run.status === 'running') return followExisting(run.id);
    state.request = null;  // 那份文件已經不在這一頁的記憶體裡了
    state.requestText = null;
    state.requestWord = null;
    state.requestName = run.document_name;
    state.run = run;
    state.events = run.events || [];
    if (run.status === 'failed') {
      renderSteps($('step-list'));
      state.events.forEach((event) => applyEvent(event, $('step-list')));
      $('running-name').textContent = run.document_name;
      const failed = [...state.events].reverse().find((event) => event.status === 'failed');
      state.current = null;
      return showFailure(failed && failed.step === 'identify_agencies' ? 'agency' : 'other', run.error || '');
    }
    const report = await api('GET', `/api/runs/${runId}/report.json`);
    if (!report.ok) {
      goMain('home');
      return formError(report.data.error);
    }
    return showReport({
      report: report.data, markdown: null, hasMarkdown: Boolean(run.result && run.result.has_markdown),
      score: run.result ? run.result.score : null, runId,
    });
  }

  // ════════════════════════════════════════════════════════════
  // 畫面 3：比對報告
  // ════════════════════════════════════════════════════════════

  function showReport(current) {
    state.current = current;
    state.agencyFilter = 'all';
    state.showAll = {};
    renderReport();
    goMain('report');
  }

  // 下載：檔案是瀏覽器用手上的內容當場做出來的（線上示範網站的伺服器沒有存任何報告）。
  function saveFile(name, text, type) {
    const url = URL.createObjectURL(text instanceof Blob ? text : new Blob([text], { type }));
    const link = h('a', { href: url, download: name });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function reportError(message) {
    $('report-error').hidden = !message;
    $('report-error').textContent = message || '';
  }

  async function download(kind) {
    const current = state.current;
    if (!current) return undefined;
    reportError('');
    const stem = (current.report.document.name || '').replace(/\.[^.]+$/, '') || '文件';
    if (kind === 'json') {
      return saveFile(`${stem}.compare-report.json`, `${JSON.stringify(current.report, null, 2)}\n`, 'application/json');
    }
    if (typeof current.markdown !== 'string' && current.runId) {  // （本機）從歷史打開的：這時才去拿 Markdown
      try {
        const response = await fetch(`/api/runs/${current.runId}/report.md`);
        if (response.ok) current.markdown = await response.text();
      } catch (error) {
        current.markdown = null;
      }
    }
    if (typeof current.markdown !== 'string') return reportError('拿不到 Markdown 報告。請改下載 JSON。');
    return saveFile(`${stem}.compare-report.md`, current.markdown, 'text/markdown');
  }
  $('download-md').addEventListener('click', () => download('md'));
  $('download-json').addEventListener('click', () => download('json'));

  // 報告最上面那句結論。只用報告裡的數字組出來，沒有另外叫模型寫。
  function conclusion(summary) {
    const fails = summary.by_verdict['不符合'];
    const more = summary.by_verdict['部分符合'] + summary.by_verdict['文件未提及']
      + summary.quote_check_failed + summary.judgement_failed_clauses;
    const head = fails ? `這份文件有 ${fails} 項不符合` : '沒有發現不符合的項目';
    return more ? `${head}，另有 ${more} 項需要補充或確認。` : `${head}。`;
  }

  // 把報告裡的每一筆判定攤平成一張清單，並標上它在畫面上屬於哪一種。
  // 引述核對未通過的判定、判定失敗的條文，都算「需人工確認」，會出現在需要處理的項目裡。
  function collectItems(report) {
    const items = [];
    for (const entry of report.clauses) {
      if (entry.status === 'judgement_failed') items.push({ kind: 'review', failed: true, entry, finding: null });
      for (const finding of entry.findings) {
        const kind = finding.quote_check.passed ? (VERDICT_KIND[finding.verdict] || 'review') : 'review';
        items.push({ kind, failed: false, entry, finding });
      }
    }
    return items;
  }

  function versionText(entry) {
    let text = entry.version_date || '來源未提供';
    if (entry.version_is_record_baseline) text += '（版本紀錄的起算版本，不代表當天有修訂）';
    return text;
  }

  function quoteBlock(title, text, extraClass, emptyText) {
    return h('div', null,
      h('div', { class: 'col-title', text: title }),
      h('p', { class: `quote ${extraClass}${text ? '' : ' is-empty'}`, text: text || emptyText }));
  }

  // 一筆判定：一行（判定、問題、條號），展開後左邊是文件寫的、右邊是法規要求。
  function renderItem(item, open) {
    const { entry, finding } = item;
    const meta = h('p', { class: 'item-meta' },
      `${entry.citation}　版本日期：${versionText(entry)}　`,
      entry.web_url ? h('a', { href: entry.web_url, target: '_blank', rel: 'noopener noreferrer', text: '官方頁面' }) : '（沒有官方頁面連結）');
    if (item.failed) {
      return h('details', { class: 'item', open },
        h('summary', null, tag('review', '判定失敗'), h('span', { class: 'item-text', text: entry.heading || entry.citation }),
          h('span', { class: 'item-cite', text: entry.citation })),
        h('div', { class: 'item-body' },
          h('h4', { text: '怎麼了' }),
          h('p', { text: `大腦沒有交回合格的結果，這一條等於沒有比對，需要重跑或人工判讀。${(entry.failure || []).join('；')}` }),
          meta));
    }
    const unverified = !finding.quote_check.passed;
    return h('details', { class: 'item', open },
      h('summary', null, tag(item.kind), h('span', { class: 'item-text', text: finding.requirement }),
        h('span', { class: 'item-cite', text: entry.citation })),
      h('div', { class: 'item-body' },
        unverified ? h('p', { class: 'notice is-warning', text:
          `引述核對未通過：大腦給的判定是「${finding.verdict}」，但它引用的文字和原文對不起來，所以這一筆不算數，請人工確認。` }) : null,
        h('div', { class: 'compare-cols' },
          quoteBlock('文件寫的', finding.document_quote, 'is-document', '文件裡沒有對應的句子'),
          quoteBlock('法規要求', finding.clause_quote, 'is-clause', '—')),
        h('h4', { text: '為什麼' }), h('p', { text: finding.reason || '—' }),
        finding.suggestion ? [h('h4', { text: '建議怎麼改' }), h('p', { text: finding.suggestion })] : null,
        meta));
  }

  // 收在最下面、點了才展開的一行。內容在第一次展開時才排出來（符合的項目可能有上百筆）。
  function fold(title, note, build) {
    const body = h('div', { class: 'fold-body' });
    const details = h('details', { class: 'fold' },
      h('summary', null, h('span', { class: 'fold-title', text: title }), note ? h('span', { class: 'fold-note', text: note }) : null),
      body);
    details.addEventListener('toggle', () => {
      if (details.open && !body.firstChild) body.append(...[build()].flat(Infinity).filter(Boolean));
    });
    return details;
  }

  function renderReport() {
    const { report, score } = state.current;
    const summary = report.summary;
    const fake = !report.brain.is_real;
    const changed = report.settings.changes_from_default || [];
    const authorities = report.agencies.map((agency) => agency.authority);
    reportError('');
    $('report-meta').textContent = `${report.document.name}・對照 ${authorities.join('、')}・${localDate(report.generated_at)}`;
    $('download-md').hidden = !state.current.hasMarkdown;

    const body = clear($('report-body'));

    // ── 六個步驟（可以展開回看） ──
    const stepList = h('ol', { class: 'steps' });
    renderSteps(stepList);
    (report.progress || state.events).forEach((event) => applyEvent(event, stepList));
    body.append(h('details', { class: 'steps-done' }, h('summary', { text: '六個步驟都完成了' }), stepList));

    // ── 結論。旁邊一定看得到「這些判定不是真的」 ──
    const fakeWarning = report.warnings.find((warning) => warning.includes('假大腦'));
    body.append(h('div', { class: 'conclusion' },
      h('p', { class: 'conclusion-text', id: 'conclusion', text: conclusion(summary) }),
      fake ? h('details', { class: 'demo-note', id: 'not-real' },
        h('summary', { text: hosted() ? NOT_REAL_HOSTED : NOT_REAL_LOCAL }),
        h('p', { text: fakeWarning || '這份報告的判定是示範用的，不是真的判讀，不能當作任何合規判斷的依據。' })) : null));

    // ── 報告原本的警告，一項一行（假大腦那一項已經放在結論旁邊） ──
    const lines = report.warnings.filter((warning) => warning !== fakeWarning);
    if (changed.length) lines.push(`這次用的設定有 ${changed.length} 項和預設不同（明細在最下面的「法規版本與設定」）。`);
    if (lines.length) body.append(h('ul', { class: 'warning-lines', id: 'warnings' }, lines.map((text) => h('li', { text }))));

    // ── 四個數字 ──
    body.append(h('div', { class: 'tiles' }, ['不符合', '部分符合', '文件未提及', '符合'].map((verdict) =>
      h('div', { class: `tile v-${VERDICT_KIND[verdict]}` }, h('b', { text: String(summary.by_verdict[verdict]) }), h('span', { text: verdict })))));
    const review = summary.quote_check_failed + summary.judgement_failed_clauses;
    body.append(h('p', { class: 'small-line', text:
      `另外：不適用 ${summary.by_verdict['不適用']} 筆` + (review ? `、需人工確認 ${review} 筆` : '')
      + `。共對照 ${summary.clauses} 條條文。` }));

    // ── 需要處理的項目 ──
    body.append(h('div', { id: 'action-area' }));
    renderActionItems();

    // ── 其餘：收在最下面，各自一行可以展開 ──
    const items = collectItems(report);
    const passed = items.filter((item) => item.kind === 'pass');
    const notApplicable = items.filter((item) => item.kind === 'na');
    const folds = h('div', { class: 'folds' });
    folds.append(
      fold(`符合的項目（${passed.length}）`, '', () => (passed.length
        ? passed.map((item) => renderItem(item, false)) : h('p', { class: 'muted', text: '沒有。' }))),
      fold(`不適用的條文（${notApplicable.length}）`, '', () => (notApplicable.length
        ? h('ul', { class: 'plain-list' }, notApplicable.map((item) => h('li', null,
          h('strong', { text: `${item.entry.citation}　${item.entry.heading || ''}` }), h('br'), item.finding.reason)))
        : h('p', { class: 'muted', text: '沒有。' }))),
      fold('送審機構的判斷依據', authorities.join('、'), () => [
        h('ul', { class: 'plain-list' }, report.agencies.map((agency) => h('li', null,
          h('strong', { text: `${agency.authority}（${agency.name}）` }), '：',
          agency.basis === 'user'
            ? '由使用者指定，沒有經過 AI 判斷。'
            : [`文件原句「${agency.evidence_quote}」（已由程式確認這句話逐字出現在文件裡）。`, agency.reason]))),
        report.agency_explanation ? h('p', { class: 'muted', text: report.agency_explanation }) : null]));
    if (report.note.trim()) {
      folds.append(fold('補充說明', '原文照錄；只當背景資料', () => h('div', { class: 'note-box', text: report.note })));
    }
    folds.append(fold('法規版本與設定', changed.length ? `設定有 ${changed.length} 項和預設不同` : '', () => renderVersions(report, changed)));
    // 限制是鎖住的步驟：可以收合，但標題和一句摘要一直看得到
    folds.append(fold('這次比對的限制',
      `共 ${report.limitations.length} 項。這是輔助比對的結果，不是合規意見，必須由具資格的人審閱後才能採用。`,
      () => h('ol', { class: 'limits' }, report.limitations.map((text) => h('li', { text })))));
    if (score) folds.append(fold('對照表評分', `${score.totals.score}／${score.totals.items}`, () => renderScore(score)));
    body.append(folds);
  }

  // 「需要處理的項目」：依嚴重程度排，每一種先顯示前幾筆。有兩個機構時可以只看其中一個。
  function renderActionItems() {
    const { report } = state.current;
    const area = clear($('action-area'));
    const all = collectItems(report).filter((item) => NEEDS_ACTION.includes(item.kind));
    const authorities = [...new Set(report.clauses.map((entry) => entry.authority))];
    const head = h('div', { class: 'section-head' }, h('h2', { text: '需要處理的項目' }));
    if (authorities.length > 1) {
      head.append(h('span', { class: 'chip-row', role: 'group', 'aria-label': '只看哪個機構' },
        [['all', '全部'], ...authorities.map((code) => [code, code])].map(([value, label]) => h('button', {
          type: 'button', class: 'chip', 'aria-pressed': String(state.agencyFilter === value), text: label,
          on: { click: () => { state.agencyFilter = value; renderActionItems(); } },
        }))));
    }
    area.append(head);
    const shown = all.filter((item) => state.agencyFilter === 'all' || item.entry.authority === state.agencyFilter);
    if (!shown.length) {
      area.append(h('p', { class: 'muted', text: all.length ? '這個機構沒有需要處理的項目。' : '沒有需要處理的項目。' }));
      return;
    }
    let first = true;
    for (const kind of NEEDS_ACTION) {
      const group = shown.filter((item) => item.kind === kind);
      if (!group.length) continue;
      area.append(h('h3', { class: 'group-title', text: `${KIND_LABEL[kind]}（${group.length}）` }));
      const visible = state.showAll[kind] ? group : group.slice(0, FIRST_SHOWN);
      for (const item of visible) {
        area.append(renderItem(item, first));  // 第一筆預設展開
        first = false;
      }
      if (group.length > visible.length) {
        area.append(h('button', {
          type: 'button', class: 'button is-small more-button', text: `顯示全部 ${group.length} 項`,
          on: { click: () => { state.showAll[kind] = true; renderActionItems(); } },
        }));
      }
    }
  }

  function changesTable(changes, valueTitle) {
    return h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
      h('thead', null, h('tr', null, ['項目', '預設', valueTitle].map((text) => h('th', { scope: 'col', text })))),
      h('tbody', null, changes.map((change) => h('tr', null,
        h('td', { text: change.item }), h('td', { text: change.default }), h('td', { text: change.value }))))));
  }

  function renderVersions(report, changed) {
    const snapshot = report.snapshot;
    const rows = snapshot.sources.map((source) => h('tr', null,
      h('td', { text: source.name }), h('td', { text: source.scopes.join('、') }), h('td', { text: String(source.clauses) }),
      h('td', { text: source.last_successful_check_at ? localTime(source.last_successful_check_at) : '—' }),
      h('td', { text: (source.days_since_success === null ? '從未成功' : `${source.days_since_success} 天`) + (source.stale ? '　⚠️ 已超過門檻' : '') })));
    return [
      h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
        h('thead', null, h('tr', null, ['法規', '對照範圍', '條數', '最近一次成功向官方確認', '距今'].map((text) => h('th', { scope: 'col', text })))),
        h('tbody', null, rows))),
      changed.length
        ? [h('p', null, h('strong', { text: `和預設不同的設定（${changed.length} 項）` })), changesTable(changed, '這次用的')]
        : h('p', { class: 'muted', text: '設定和預設相同。' }),
      h('dl', { class: 'kv' },
        h('dt', { text: '判定的大腦' }), h('dd', { text: `${report.brain.name}／${report.brain.model}${report.brain.is_real ? '' : '（示範用，判定不是真的）'}` }),
        h('dt', { text: '提示詞版本' }), h('dd', { text: report.brain.prompt_version }),
        h('dt', { text: '設定' }), h('dd', null, `版本 ${report.settings.config_version}（${report.settings.origin}）`),
        h('dt', { text: '設定的指紋' }), h('dd', null, h('code', { text: report.settings.fingerprint })),
        h('dt', { text: '分批方式' }), h('dd', { text: `每批 ${report.settings.clauses_per_batch} 條，同時最多 ${report.settings.concurrent_batches} 批` }),
        h('dt', { text: '法規資料的指紋' }), h('dd', null, h('code', { text: snapshot.fingerprint })),
        h('dt', { text: '文件的指紋' }), h('dd', null, h('code', { text: report.document.sha256 })),
        h('dt', { text: '文件' }), h('dd', { text: `${report.document.name}（${report.document.characters.toLocaleString()} 個字元）` }),
        h('dt', { text: '產生時間' }), h('dd', { text: localTime(report.generated_at) }),
        h('dt', { text: '流程外殼／工具版本' }), h('dd', { text: `${report.engine}／${report.tool_version}` })),
      h('p', { class: 'muted', text: `引述的核對方式：${report.quote_comparison}` }),
    ];
  }

  function renderScore(score) {
    const totals = score.totals;
    const labels = score.labels || { results: {}, statuses: {} };
    const rows = score.rows.map((row) => h('tr', null,
      h('td', { text: String(row.number) }), h('td', { text: row.citation }), h('td', { text: row.expected }),
      h('td', { text: row.acceptable.join('、') || '—' }), h('td', { text: row.found_verdict || '—' }),
      h('td', { text: labels.results[row.result] || row.result })));
    return [
      h('p', { text: '這份範例裡刻意安排了符合與不符合之處。報告產生之後，程式拿對照表逐項比對；對照表不會給大腦看。' }),
      score.brain && !score.brain.is_real
        ? h('p', { class: 'notice is-warning', text: '這份報告的判定不是真的，分數沒有意義，只能確認評分程式跑得通。' }) : null,
      h('p', null, h('strong', { text: `${totals.items} 項裡：正確 ${totals.correct}、可接受 ${totals.acceptable}、錯誤 ${totals.wrong}、` +
        `報告裡沒有對應的判定 ${totals.missing}、引述核對未通過 ${totals.unverified}` })),
      h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
        h('thead', null, h('tr', null, ['#', '依據', '預期', '也可接受', '報告的判定', '結果'].map((text) => h('th', { scope: 'col', text })))),
        h('tbody', null, rows))),
      h('ul', { class: 'plain-list' }, score.checkpoints.map((c) => h('li', null,
        h('strong', { text: `${labels.statuses[c.status] || c.status}　${c.name}` }), `：${c.detail}`))),
    ];
  }

  // ════════════════════════════════════════════════════════════
  // （本機）估算，以及用真的模型之前的確認
  // ════════════════════════════════════════════════════════════

  async function showEstimate(request, forRealRun) {
    setBusy(true);
    const result = await api('POST', '/api/estimate', withOwnSettings(request));
    setBusy(false);
    if (!result.ok) {
      goMain('home');
      return formError(result.data.error);
    }
    const data = result.data;
    const plan = data.plan;
    state.estimate = { token: data.confirm_token, forRealRun };
    clear($('estimate-body')).append(
      h('p', { text: `如果用真的模型（${data.model}，思考深度 ${data.effort}）比對「${data.document_name}」：` }),
      h('dl', { class: 'kv' },
        h('dt', { text: '對照的機構' }),
        h('dd', { text: plan.agencies.join('、') + (plan.agencies_assumed ? '（還沒指定，先假設每個機構都對照）' : '') }),
        h('dt', { text: '條文' }), h('dd', { text: `${plan.clauses} 條` }),
        h('dt', { text: '呼叫模型' }),
        h('dd', { text: `${plan.model_calls} 次（每批 ${plan.clauses_per_batch} 條；同時最多 ${plan.concurrent_batches} 批，分 ${plan.waves} 輪）` }),
        h('dt', { text: '送給模型' }), h('dd', { text: `粗估約 ${plan.input_tokens_estimate.toLocaleString()} token` }),
        h('dt', { text: '模型回覆' }), h('dd', { text: `粗估約 ${plan.output_tokens_estimate.toLocaleString()} token（不含模型的思考）` })),
      h('p', { class: 'help', text: 'token 是模型計算字數的單位，費用照 token 算。這裡是粗估，實際以模型供應商的計算為準。' }),
      h('details', null, h('summary', { text: '看每一批的明細' }), h('pre', { class: 'detail', tabindex: '0', text: data.text })));
    $('confirm-real').hidden = !forRealRun;
    $('confirm-cost').checked = false;
    $('confirm-data').checked = false;
    $('confirm-start').disabled = true;
    if (forRealRun) {
      $('confirm-data-warning').textContent = data.data_warning;
      $('confirm-cost-note').textContent = data.cost_warning;
    }
    return goMain('estimate');
  }

  function updateConfirmButton() {
    $('confirm-start').disabled = !($('confirm-cost').checked && $('confirm-data').checked) || state.busy;
  }
  $('confirm-cost').addEventListener('change', updateConfirmButton);
  $('confirm-data').addEventListener('change', updateConfirmButton);
  $('confirm-start').addEventListener('click', () => {
    if (!state.estimate || !state.estimate.forRealRun || !state.request) return undefined;
    const token = state.estimate.token;
    return runComparison(state.request, { brain: 'anthropic', confirm: { token, accept_cost: true, accept_data_leaves: true } });
  });

  // ════════════════════════════════════════════════════════════
  // （本機）之前的比對
  // ════════════════════════════════════════════════════════════

  async function loadHistory() {
    const result = await api('GET', '/api/runs');
    const box = clear($('history-list'));
    if (!result.ok) return box.append(h('p', { class: 'notice is-error', text: result.data.error }));
    const runs = result.data.runs;
    if (!runs.length) return box.append(h('p', { class: 'muted', text: '還沒有。' }));
    return box.append(h('ul', { class: 'history' }, runs.map((run) => {
      const tags = [];
      if (run.status === 'running') tags.push(tag('silent', '進行中'));
      if (run.status === 'failed') tags.push(tag('review', '沒有跑完'));
      if (run.brain.is_real) tags.push(tag('fail', `真的模型 ${run.brain.model}`));
      if (run.settings.changes_from_default.length) tags.push(tag('partial', '設定不是預設'));
      let counts = '';
      if (run.result) {
        const by = run.result.summary.by_verdict;
        counts = `不符合 ${by['不符合']}・部分符合 ${by['部分符合']}・未提及 ${by['文件未提及']}・符合 ${by['符合']}`;
        const review = run.result.summary.quote_check_failed + run.result.summary.judgement_failed_clauses;
        if (review) tags.push(tag('review', `需人工確認 ${review}`));
        if (run.result.score) tags.push(tag('na', `評分 ${run.result.score.totals.score}/${run.result.score.totals.items}`));
      }
      return h('li', null, h('button', { type: 'button', on: { click: () => openRun(run.id) } },
        h('span', { class: 'history-name', text: run.document_name }),
        h('span', { class: 'history-meta' }, localTime(run.started_at), counts ? `　${counts}` : '', tags)));
    })));
  }

  // ════════════════════════════════════════════════════════════
  // 設定
  // ════════════════════════════════════════════════════════════

  function settingsMessage(kind, text) {
    const box = clear($('settings-message'));
    if (text) box.append(h('p', { class: `notice is-${kind}`, text }));
  }

  async function loadSettings() {
    let result;
    if (hosted() && state.ownSettings) {
      // （線上示範）把瀏覽器裡那一份交給後端檢查；後端回的就是設定頁面要顯示的資料
      result = await api('POST', '/api/settings/check', { settings: state.ownSettings });
      state.ownSettingsOk = result.ok && result.data.using === 'browser';
      if (!result.ok) {  // 那一份用不了：說明原因，畫面先放網站的預設
        const problem = result.data.error;
        result = await api('GET', '/api/settings');
        if (result.ok) Object.assign(result.data, { using: 'broken', problem });
      }
    } else {
      result = await api('GET', '/api/settings');
    }
    if (!result.ok) {
      clear($('settings-groups')).append(h('p', { class: 'notice is-error', text: result.data.error }));
      return;
    }
    state.settings = result.data;
    renderSettings(result.data);
  }

  function renderSettingsStatus(data) {
    const status = $('settings-status');
    const changes = clear($('settings-changes'));
    status.className = 'notice';
    if (data.using === 'broken') {
      status.classList.add('is-error');
      status.textContent = hosted()
        ? `你存在這台瀏覽器的設定現在用不了，所以用的是網站的預設。原因：${data.problem} 下面是預設的值：按「儲存設定」會取代它，按「恢復預設」會清掉它。`
        : `${data.problem} 下面是內建預設的值：按「儲存設定」會蓋掉有問題的檔案，按「恢復預設」會刪掉它。`;
    } else if (data.using === 'browser') {
      status.classList.add('is-info');
      status.textContent = `目前用的是你調整過的設定，有 ${data.changes.length} 項和預設不同。報告裡會標明。`;
      changes.append(changesTable(data.changes, '你的設定'));
    } else if (data.using === 'override') {
      status.classList.add('is-info');
      status.textContent = `目前用的是自訂設定（版本 ${data.config_version}），有 ${data.changes.length} 項和預設不同。報告裡會標明。`;
      changes.append(changesTable(data.changes, '目前的設定'));
    } else {
      status.classList.add('is-ok');
      status.textContent = `目前用的是預設（版本 ${data.config_version}）。`;
    }
  }

  function showValue(value) {
    if (value === true) return '開';
    if (value === false) return '關';
    return String(value);
  }

  function renderSettings(data) {
    renderSettingsStatus(data);
    if (data.override_file) $('override-name').textContent = data.override_file;
    const root = clear($('settings-groups'));
    for (const group of data.groups) {
      const card = h('div', { class: 'settings-group' }, h('h2', { text: group.title }), group.intro ? h('p', { text: group.intro }) : null);
      if (group.id === 'scope') renderScopeGroup(card, data);
      else if (group.id === 'locked') renderLockedGroup(card, data);
      else for (const field of data.fields.filter((item) => item.group === group.id)) card.append(renderField(field, data));
      root.append(card);
    }
    markChangedSettings();
    state.scopeInfo = data.scope || {};  // 上限與提醒的門檻；勾選有變動時重算要用
    updateScopeSummaries();
  }

  function renderField(field, data) {
    const id = `setting-${field.section}-${field.key}`;
    const value = data.values[field.section][field.key];
    const fallback = data.defaults[field.section][field.key];
    const common = { id, 'data-section': field.section, 'data-key': field.key, 'data-kind': field.kind, 'aria-describedby': `${id}-short` };
    let control;
    if (field.kind === 'number') {
      control = h('input', { ...common, type: 'number', min: field.min, max: field.max, step: 1, inputmode: 'numeric' });
      control.value = String(value);
    } else if (field.kind === 'choice') {
      control = h('select', common, field.choices.map((choice) => h('option', { value: choice, text: choice })));
      if (!field.choices.includes(value)) control.append(h('option', { value, text: `${value}（目前的值，不在清單裡）` }));
      control.value = value;
    } else if (field.kind === 'flag') {
      control = h('label', { class: 'check' }, h('input', { ...common, type: 'checkbox', checked: value === true }), h('span', { text: '開啟' }));
    } else {
      control = h('input', { ...common, type: 'text', autocomplete: 'off', spellcheck: 'false' });
      control.value = String(value);
    }
    const range = field.kind === 'number' ? `可以填 ${field.min.toLocaleString()} 到 ${field.max.toLocaleString()} 的整數。` : '';
    return h('div', { class: 'setting' },
      h('div', { class: 'setting-name' },
        h('label', { for: id, text: field.label }),
        h('span', { class: 'changed-tag', 'data-changed-for': id, hidden: true, text: '已調整' }),
        h('span', { class: 'setting-default', text: `預設：${showValue(fallback)}` })),
      h('div', { class: 'setting-control' }, control,
        h('p', { class: 'setting-short', id: `${id}-short`, text: `${field.short || ''}${range}` }),
        h('details', null, h('summary', { text: '調了會怎樣' }), h('p', { text: field.help }))));
  }

  // 一個範圍的勾選框。條數記在元素上，之後算「已勾選幾條」時用。
  function scopeCheck(option, checked) {
    return h('label', { class: 'check', 'data-scope-label': `${option.scope} ${option.label}`.toLowerCase() },
      h('input', { type: 'checkbox', 'data-role': 'scope', value: option.scope, checked, 'data-clauses': String(option.clauses) }),
      h('span', null, option.label, ' ', h('small', { text: `（${option.clauses} 條）` })));
  }

  // 範圍很多的法規（21 CFR 有兩百多個 Part）：已勾選的排最上面，其餘照分章收合，上面有一格可以篩選。
  function groupedScopes(options, source, scopes) {
    const filter = h('input', { type: 'search', class: 'scope-filter', 'data-role': 'scope-filter',
      placeholder: '用編號或名稱篩選，例如 314 或 biologics', 'aria-label': `篩選${source.name}的範圍` });
    options.append(filter);
    const picked = source.options.filter((option) => scopes.includes(option.scope));
    if (picked.length) {
      options.append(h('details', { class: 'scope-group', open: true },
        h('summary', { text: `已勾選的（${picked.length} 個）` }),
        h('div', { class: 'scope-options' }, picked.map((option) => scopeCheck(option, true)))));
    }
    const groups = new Map();
    for (const option of source.options) {
      if (scopes.includes(option.scope)) continue;
      const name = option.group || '其他';
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(option);
    }
    for (const [name, members] of groups) {
      options.append(h('details', { class: 'scope-group' },
        h('summary', { text: `${name}（${members.length} 個）` }),
        h('div', { class: 'scope-options' }, members.map((option) => scopeCheck(option, false)))));
    }
    options.append(h('p', { class: 'help', 'data-role': 'no-match', hidden: true, text: '沒有符合的範圍。' }));
  }

  // 篩選：只留下編號或名稱裡有這幾個字的範圍；有符合的分章自動展開。清空就回到原本的樣子。
  function filterScopes(box, text) {
    const wanted = text.trim().toLowerCase();
    let shown = 0;
    for (const group of box.querySelectorAll('.scope-group')) {
      let visible = 0;
      for (const label of group.querySelectorAll('[data-scope-label]')) {
        label.hidden = Boolean(wanted) && !label.dataset.scopeLabel.includes(wanted);
        if (!label.hidden) visible += 1;
      }
      group.hidden = visible === 0;
      if (wanted && visible) group.open = true;
      shown += visible;
    }
    const none = box.querySelector('[data-role="no-match"]');
    if (none) none.hidden = shown > 0;
  }

  // 這部法規目前勾了幾條；整個機構加起來超過上限（線上）或很大（本機）時，在這裡說。
  function updateScopeSummaries() {
    const scope = state.scopeInfo || {};
    const totals = {};
    for (const box of document.querySelectorAll('#settings-groups .scope-source')) {
      let count = 0;
      if (box.querySelector('[data-role="include"]').checked) {
        const whole = box.querySelector('[data-role="scope"][value="*"]');
        const chosen = whole && whole.checked ? [whole] : [...box.querySelectorAll('[data-role="scope"]:checked')];
        count = chosen.reduce((sum, input) => sum + Number(input.dataset.clauses || 0), 0);
      }
      totals[box.dataset.agency] = (totals[box.dataset.agency] || 0) + count;
      box.querySelector('[data-role="scope-summary"]').textContent = count ? `已勾選 ${count.toLocaleString()} 條。` : '';
    }
    for (const note of document.querySelectorAll('#settings-groups [data-role="agency-total"]')) {
      const total = totals[note.dataset.agency] || 0;
      let text = `對照 ${note.dataset.agency} 時，一共會比對 ${total.toLocaleString()} 條。`;
      note.className = 'help';
      if (scope.max_clauses && total > scope.max_clauses) {
        text += `超過這個網站一次最多 ${scope.max_clauses.toLocaleString()} 條的上限，請少勾幾個範圍。`;
        note.className = 'notice is-warning';
      } else if (!scope.max_clauses && scope.large_scope_reminder && total > scope.large_scope_reminder) {
        text += '範圍很大：比對會跑比較久；用真的模型時呼叫次數與費用也會跟著變多，建議先用「只估算」看看。';
        note.className = 'notice is-warning';
      }
      note.textContent = text;
    }
  }

  function renderScopeGroup(card, data) {
    if (data.scope && data.scope.max_clauses) {
      card.append(h('p', { class: 'help', text: `這個網站一次最多比對 ${data.scope.max_clauses.toLocaleString()} 條條文。` }));
    }
    for (const agency of data.agencies) {
      card.append(h('h3', { text: `${agency.code}　${agency.name}` }),
        h('p', { class: 'help', 'data-role': 'agency-total', 'data-agency': agency.code }));
      const current = (data.values.agencies[agency.code] || { sources: [] }).sources;
      const fallback = (data.defaults.agencies[agency.code] || { sources: [] }).sources;
      for (const source of agency.sources) {
        const chosen = current.find((item) => item.source_id === source.source_id);
        const scopes = chosen ? chosen.scopes : [];
        const defaults = (fallback.find((item) => item.source_id === source.source_id) || { scopes: [] }).scopes;
        const box = h('div', { class: 'scope-source', 'data-agency': agency.code, 'data-agency-name': agency.name, 'data-source': source.source_id });
        const total = source.clauses === null || source.clauses === undefined
          ? source.options.reduce((sum, option) => sum + option.clauses, 0) : source.clauses;
        box.dataset.defaultScopes = JSON.stringify(defaults);
        box.append(
          h('h4', null, source.name, ' ', h('span', { class: 'changed-tag', 'data-role': 'changed', hidden: true, text: '已調整' })),
          h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'include', checked: Boolean(chosen) }),
            h('span', null, h('strong', { text: `對照 ${agency.code} 時，比對這部法規` }))),
          h('p', { class: 'help', text: `預設：${defaults.length ? defaults.join('、') : '不比對'}` }),
          h('p', { class: 'help', 'data-role': 'scope-summary' }));
        // 附件（表格、附表）沒有收錄的法規：把來源說明寫在這裡。沒有要比對時是一行小字，勾了要比對就變成醒目的提醒
        if ((source.attachments_not_included || []).length) {
          box.append(h('p', { class: 'help', 'data-role': 'attachment-note', text: source.coverage_note }));
        }
        const grouped = source.options.some((option) => option.group);
        const options = h('div', { class: grouped ? 'scope-body' : 'scope-options', 'data-role': 'scope-body' });
        if (source.whole_law_allowed) {
          options.append(h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'scope', value: '*', checked: scopes.includes('*'), 'data-clauses': String(total) }),
            h('span', null, '整部法規 ', h('small', { text: `（共 ${total} 條）` }))));
        }
        const known = new Set(source.options.map((option) => option.scope));
        if (grouped) {
          groupedScopes(options, source, scopes);
        } else {
          for (const option of source.options) options.append(scopeCheck(option, scopes.includes(option.scope)));
        }
        for (const scope of scopes.filter((item) => item !== '*' && !known.has(item))) {
          options.append(h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'scope', value: scope, checked: true }),
            h('span', null, scope, ' ', h('small', { text: '（自己寫的範圍，不在上面的清單裡）' }))));
        }
        if (!source.options.length) {
          // 快照裡有這部法規、只是它沒有分章：只能整部勾選，不用另外提醒
          if (!total) options.append(h('p', { class: 'notice is-warning', text: '法規資料裡沒有這部法規，所以列不出可以勾選的範圍。' }));
          else options.append(h('p', { class: 'help', text: '這部法規沒有分章，只能整部比對。' }));
        }
        box.append(options);
        card.append(box);
        syncScopeBox(box);
      }
    }
  }

  // 沒有勾「比對這部法規」時，底下的範圍收起來（機構底下的法規很多，只有要比對的才展開）；
  // 勾了「整部法規」時，其他範圍不用再勾。
  function syncScopeBox(box) {
    const include = box.querySelector('[data-role="include"]').checked;
    const whole = box.querySelector('[data-role="scope"][value="*"]');
    box.querySelector('[data-role="scope-body"]').hidden = !include;
    const note = box.querySelector('[data-role="attachment-note"]');
    if (note) note.className = include ? 'notice is-warning' : 'help';
    // 沒有分章的法規只有「整部法規」可以選：勾了要比對，就直接幫忙勾上
    if (include && whole && box.querySelectorAll('[data-role="scope"]').length === 1) whole.checked = true;
    for (const input of box.querySelectorAll('[data-role="scope"]')) {
      input.disabled = !include || (whole && whole.checked && input !== whole);
    }
  }

  function renderLockedGroup(card, data) {
    for (const item of data.locked) {
      card.append(h('div', { class: 'locked-item' },
        h('span', { class: 'lock-mark', text: '鎖住' }),
        h('div', null, h('strong', { text: item.label }), h('p', { text: `${item.why}。` }))));
    }
  }

  function scopesOf(box) {
    if (!box.querySelector('[data-role="include"]').checked) return null;  // 不比對這部法規
    const whole = box.querySelector('[data-role="scope"][value="*"]');
    if (whole && whole.checked) return ['*'];
    return [...box.querySelectorAll('[data-role="scope"]:checked')].map((input) => input.value);
  }

  // 把畫面上的設定整理成和設定檔一樣的結構。檢查由後端做，這裡只照實收集。
  function collectSettings() {
    const document_ = { snapshot: {}, brain: {}, steps: {}, agencies: {} };
    for (const input of document.querySelectorAll('#settings-groups [data-section]')) {
      const kind = input.dataset.kind;
      let value;
      if (kind === 'flag') value = input.checked;
      else if (kind === 'number') value = input.value.trim() === '' ? null : Number(input.value);
      else value = input.value;
      document_[input.dataset.section][input.dataset.key] = value;
    }
    for (const box of document.querySelectorAll('#settings-groups .scope-source')) {
      const code = box.dataset.agency;
      const agency = document_.agencies[code] || (document_.agencies[code] = { name: box.dataset.agencyName, sources: [] });
      const scopes = scopesOf(box);
      if (scopes !== null) agency.sources.push({ source_id: box.dataset.source, scopes });
    }
    return document_;
  }

  function markChangedSettings() {
    if (!state.settings) return;
    for (const box of document.querySelectorAll('#settings-groups .scope-source')) {
      const defaults = JSON.parse(box.dataset.defaultScopes || '[]');
      const chosen = scopesOf(box) || [];
      const same = chosen.length === defaults.length && chosen.every((scope) => defaults.includes(scope));
      box.querySelector('[data-role="changed"]').hidden = same;
    }
    for (const input of document.querySelectorAll('#settings-groups [data-section]')) {
      const fallback = state.settings.defaults[input.dataset.section][input.dataset.key];
      const value = input.dataset.kind === 'flag' ? input.checked : (input.dataset.kind === 'number' ? Number(input.value) : input.value);
      const mark = document.querySelector(`[data-changed-for="${input.id}"]`);
      if (mark) mark.hidden = value === fallback;
    }
  }

  $('settings-form').addEventListener('change', (event) => {
    if (event.target.dataset.role === 'scope-filter') return;  // 篩選框只是幫忙找，不是設定
    const box = event.target.closest('.scope-source');
    if (box) syncScopeBox(box);
    markChangedSettings();
    updateScopeSummaries();
    settingsMessage('', '');
  });
  $('settings-form').addEventListener('input', (event) => {
    if (event.target.dataset.role === 'scope-filter') {
      filterScopes(event.target.closest('.scope-source'), event.target.value);
      return;
    }
    markChangedSettings();
  });

  // （線上示範）後端只檢查、不儲存；通過了由瀏覽器自己存，只影響這個訪客。
  async function saveInBrowser(settings) {
    const result = await api('POST', '/api/settings/check', { settings });
    if (!result.ok) return settingsMessage('error', `${result.data.error} 這份設定沒有儲存。`);
    const changed = result.data.using === 'browser';
    const stored = changed ? browserSettings.write(settings) : browserSettings.clear();
    state.ownSettings = changed ? settings : null;
    state.ownSettingsOk = changed;
    state.settings = result.data;
    renderSettings(result.data);
    if (!changed) return settingsMessage('ok', '和預設完全相同，所以沒有另外儲存。');
    return settingsMessage(stored ? 'ok' : 'warning', stored
      ? '已經存在這台瀏覽器裡，下一次比對就會用。只影響你自己。'
      : '這個瀏覽器不讓網站儲存資料（可能是無痕模式），所以這份設定只在這一頁開著的期間有效。');
  }

  async function resetInBrowser() {
    const had = Boolean(state.ownSettings);
    browserSettings.clear();
    state.ownSettings = null;
    state.ownSettingsOk = false;
    await loadSettings();
    settingsMessage('ok', had ? '已經清掉這台瀏覽器裡的設定，回到預設。' : '本來就是預設。');
  }

  $('settings-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (hosted()) return saveInBrowser(collectSettings());
    const result = await api('PUT', '/api/settings', { settings: collectSettings() });
    if (!result.ok) return settingsMessage('error', result.data.error);
    await Promise.all([loadSettings(), loadConfig()]);
    return settingsMessage('ok', result.data.using === 'override'
      ? '已經儲存，下一次比對就會用。報告裡會標明它和預設不同。'
      : '和預設完全相同，所以沒有另外存檔。');
  });

  $('settings-reset').addEventListener('click', () => {
    const box = clear($('settings-message'));
    box.append(h('div', { class: 'notice is-warning' },
      h('p', { text: hosted()
        ? '確定要恢復預設嗎？存在這台瀏覽器裡的設定會被清掉。'
        : '確定要恢復預設嗎？你在這台電腦上改過的設定會被刪掉（已經產生的報告不受影響）。' }),
      h('div', { class: 'button-row' },
        h('button', { type: 'button', class: 'button is-danger', id: 'settings-reset-confirm', text: '確定恢復預設', on: { click: async () => {
          if (hosted()) return resetInBrowser();
          const result = await api('DELETE', '/api/settings');
          if (!result.ok) return settingsMessage('error', result.data.error);
          await Promise.all([loadSettings(), loadConfig()]);
          return settingsMessage('ok', result.data.had_override ? '已經恢復成預設。' : '本來就是預設。');
        } } }),
        h('button', { type: 'button', class: 'button', text: '取消', on: { click: () => settingsMessage('', '') } }))));
    $('settings-reset-confirm').focus();
  });

  $('settings-undo').addEventListener('click', () => {
    if (state.settings) renderSettings(state.settings);
    settingsMessage('info', '已經放棄還沒儲存的修改。');
  });

  // ════════════════════════════════════════════════════════════
  // 檔案空間：資料夾、文件、每一個系統版本
  // ════════════════════════════════════════════════════════════
  //
  // 存在這個瀏覽器的 IndexedDB，不送到伺服器（線上示範網站的伺服器仍然不存任何東西）。四張表：
  //   folders    資料夾
  //   documents  文件：標題、文件版次（使用者填，例如 Rev.03）、狀態、比對報告、審查意見與處理紀錄
  //   versions   系統版本：每次儲存新增一筆（v1、v2…），只新增、不修改、不刪除
  //   meta       審閱者的名字
  // 瀏覽器不給用 IndexedDB 時（例如某些無痕模式），改存在這一頁的記憶體裡，並在畫面上講清楚關掉就沒了。

  const FILES_DB = 'pharma-reg-web.files.v1';
  const DEFAULT_FOLDER = '未分類';
  const RESOLUTION_LABEL = { fixed: '已修正', rejected: '不採納' };  // 打勾 ✓ 就是「已修正」（已處理）
  // 審閱者改 AI 的意見時，判定可以從這幾種裡選（和報告用同一套名稱）
  const EDIT_VERDICTS = ['不符合', '部分符合', '文件未提及', '需人工確認', '符合', '不適用'];
  const SEVERITY = ['fail', 'partial', 'review', 'silent'];  // 一段文字被好幾則意見標到時，用最嚴重的那一種顏色
  const STATUS_TEXT = { in_review: '審閱中', finalized: '已定稿' };

  const nowIso = () => new Date().toISOString();
  const byName = (a, b) => a.name.localeCompare(b.name, 'zh-Hant');

  function idbDone(request) {
    return new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  const fileSpace = {
    db: null,
    memory: null,  // 不能用 IndexedDB 時的替代品（只在這一頁開著的期間有效）
    nextId: 1,
    async open() {
      try {
        if (!window.indexedDB) throw new Error('這個瀏覽器沒有 IndexedDB');
        const request = window.indexedDB.open(FILES_DB, 1);
        request.onupgradeneeded = () => {
          const db = request.result;
          db.createObjectStore('folders', { keyPath: 'id', autoIncrement: true });
          db.createObjectStore('documents', { keyPath: 'id', autoIncrement: true }).createIndex('folder', 'folder_id');
          db.createObjectStore('versions', { keyPath: 'id', autoIncrement: true }).createIndex('document', 'document_id');
          db.createObjectStore('meta', { keyPath: 'key' });
        };
        this.db = await idbDone(request);
      } catch (error) {
        this.db = null;
        this.memory = { folders: new Map(), documents: new Map(), versions: new Map(), meta: new Map() };
      }
    },
    persistent() {
      return Boolean(this.db);
    },
    async all(store) {
      if (!this.db) return [...this.memory[store].values()].map((item) => structuredClone(item));
      return idbDone(this.db.transaction(store).objectStore(store).getAll());
    },
    async get(store, key) {
      if (!this.db) {
        const item = this.memory[store].get(key);
        return item ? structuredClone(item) : undefined;
      }
      return idbDone(this.db.transaction(store).objectStore(store).get(key));
    },
    async versionsOf(documentId) {
      const rows = this.db
        ? await idbDone(this.db.transaction('versions').objectStore('versions').index('document').getAll(documentId))
        : (await this.all('versions')).filter((row) => row.document_id === documentId);
      return rows.sort((a, b) => a.version_no - b.version_no);
    },
    // onlyAdd：只新增，已經有同一個編號就失敗。系統版本一律用這個，既有的版本不會被蓋掉。
    async write(store, value, onlyAdd) {
      if (!this.db) {
        const keyPath = store === 'meta' ? 'key' : 'id';
        const item = structuredClone(value);
        if (item[keyPath] === undefined) item[keyPath] = this.nextId++;
        if (onlyAdd && this.memory[store].has(item[keyPath])) throw new Error('這一筆已經存在，不能覆蓋。');
        this.memory[store].set(item[keyPath], item);
        return item[keyPath];
      }
      const objects = this.db.transaction(store, 'readwrite').objectStore(store);
      return idbDone(onlyAdd ? objects.add(value) : objects.put(value));
    },
  };

  function storageMessage(error) {
    return `檔案空間存不進去：${(error && error.message) || error}。可能是瀏覽器的儲存空間滿了，或不讓網站儲存資料。`;
  }

  function reviewerName() {
    return (state.reviewer || '').trim() || '未填名稱';
  }

  // 還沒填審閱者時回傳要給人看的提醒（why 說明為什麼要名字）；填了就回傳空字串
  function reviewerMissing(why) {
    return (state.reviewer || '').trim() ? '' : `請先在上面填「審閱者」的名字：${why}`;
  }

  // 審閱者改過的意見：畫面與標色用改過的判定與建議；AI 原本的意見留在 comment.edited 的 original_* 裡，一個字不丟
  const kindOf = (comment) => (comment.edited ? comment.edited.kind : comment.kind);
  const suggestionOf = (comment) => (comment.edited ? comment.edited.text : comment.suggestion);
  const aiVerdictOf = (comment) => (comment.failed ? '判定失敗' : KIND_LABEL[comment.kind]);

  // 匯出（Word 註解、審閱紀錄）時，改過的意見兩段都寫：AI 原意見、人工修改
  function editLines(comment) {
    const edit = comment.edited;
    return [
      `AI 原意見：判定「${edit.original_verdict}」；建議：${edit.original_text || '（沒有建議）'}`,
      `人工修改：判定「${edit.verdict}」；建議：${edit.text}（${edit.by}，${localTime(edit.at)}）`,
    ];
  }

  async function openFileSpace() {
    await fileSpace.open();
    try {
      if (!(await fileSpace.all('folders')).length) {
        await fileSpace.write('folders', { name: DEFAULT_FOLDER, created_at: nowIso() });
      }
      const reviewer = await fileSpace.get('meta', 'reviewer');
      state.reviewer = reviewer ? reviewer.value : '';
      await renderFolderSelect();
      await renderSidebar();
    } catch (error) {
      $('page-problems').append(h('p', { class: 'notice is-error', text: storageMessage(error) }));
    }
  }

  async function createFolder(rawName) {
    const name = String(rawName || '').trim().slice(0, 60);
    if (!name) throw new Error('資料夾的名稱不可以是空白。');
    if ((await fileSpace.all('folders')).some((folder) => folder.name === name)) throw new Error(`已經有一個叫「${name}」的資料夾。`);
    return fileSpace.write('folders', { name, created_at: nowIso() });
  }

  // ── 首頁：比對完的文件要存到哪個資料夾 ──

  async function renderFolderSelect(selectId) {
    const folders = (await fileSpace.all('folders')).sort(byName);
    const select = clear($('folder-select'));
    for (const folder of folders) select.append(h('option', { value: String(folder.id), text: folder.name }));
    const wanted = selectId || state.lastFolder;
    if (wanted && folders.some((folder) => folder.id === wanted)) select.value = String(wanted);
  }

  function toggleNewFolder(open) {
    $('folder-new-row').hidden = !open;
    $('folder-new').hidden = open;
    $('folder-new-error').hidden = true;
    if (open) {
      $('folder-new-name').value = '';
      $('folder-new-name').focus();
    }
  }

  // ── 左側欄：專案／資料夾，以及每個資料夾裡最近的文件 ──

  const SIDE_DOCS = 6;  // 每個資料夾在側欄最多列幾份，其餘到檔案空間看
  async function renderSidebar() {
    let folders;
    let docs;
    try {
      [folders, docs] = await Promise.all([fileSpace.all('folders'), fileSpace.all('documents')]);
    } catch (error) {
      return;
    }
    folders.sort(byName);
    const openId = state.editor && !$('view-editor').hidden ? state.editor.doc.id : null;
    const nav = clear($('side-folders'));
    nav.append(h('p', { class: 'side-label', text: '專案／資料夾' }));
    for (const folder of folders) {
      const inFolder = docs.filter((doc) => doc.folder_id === folder.id).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
      nav.append(h('a', {
        class: 'side-folder', href: '#files', 'aria-current': String(location.hash === '#files' && state.filesFolder === folder.id),
        on: { click: () => { state.filesFolder = folder.id; if (location.hash === '#files') renderFiles(); } },
      }, h('span', { text: folder.name }), h('span', { class: 'folder-count', text: String(inFolder.length) })));
      for (const doc of inFolder.slice(0, SIDE_DOCS)) {
        const open = doc.comments.filter((comment) => !comment.resolution).length;
        nav.append(h('button', {
          type: 'button', class: `side-doc${doc.id === openId ? ' is-open' : ''}`, title: doc.title,
          on: { click: () => { autosave(); if (location.hash) history.replaceState(null, '', '#home'); openEditor(doc.id); } },
        }, h('span', { class: 'side-doc-title', text: doc.title }),
        doc.status === 'finalized' ? tag('pass', `v${doc.version_count}`) : tag('partial', open ? `剩 ${open}` : '可確認')));
      }
      if (inFolder.length > SIDE_DOCS) {
        nav.append(h('a', { class: 'side-more', href: '#files', text: `還有 ${inFolder.length - SIDE_DOCS} 份…`, on: { click: () => { state.filesFolder = folder.id; } } }));
      }
    }
  }
  $('folder-new').addEventListener('click', () => toggleNewFolder(true));
  $('folder-new-cancel').addEventListener('click', () => toggleNewFolder(false));
  async function saveNewFolder() {
    try {
      const id = await createFolder($('folder-new-name').value);
      state.lastFolder = id;
      await renderFolderSelect(id);
      toggleNewFolder(false);
      renderSidebar();
    } catch (error) {
      $('folder-new-error').hidden = false;
      $('folder-new-error').textContent = error.message || String(error);
    }
  }
  $('folder-new-save').addEventListener('click', saveNewFolder);
  $('folder-new-name').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') saveNewFolder();
    if (event.key === 'Escape') toggleNewFolder(false);
  });
  $('folder-select').addEventListener('change', () => { state.lastFolder = Number($('folder-select').value) || null; });

  // ── 文件的文字：跑完之後要在編輯器裡打開它 ──

  function documentText(spec) {
    if (spec.kind === 'text') return Promise.resolve(spec.text);
    if (spec.kind === 'file') {
      try {
        const bytes = Uint8Array.from(atob(spec.content_base64), (char) => char.charCodeAt(0));
        return Promise.resolve(new TextDecoder('utf-8', { fatal: true }).decode(bytes));  // 和後端一樣去掉開頭的 BOM
      } catch (error) {
        return Promise.resolve(null);
      }
    }
    if (spec.kind === 'example') {
      return api('GET', `/api/examples/${encodeURIComponent(spec.id)}`).then((result) => (result.ok ? result.data.text : null));
    }
    return Promise.resolve(null);
  }

  // 報告裡「需要處理的項目」，每一項變成一則審查意見。和報告畫面用同一份分類（collectItems），沒有另外判斷。
  // 有通過引述核對的文件原句，就標在那一句上；其餘（文件未提及、引述核對未通過、判定失敗）是整份文件的意見。
  function commentsFromReport(report) {
    return collectItems(report).filter((item) => NEEDS_ACTION.includes(item.kind)).map((item, index) => {
      const { entry, finding } = item;
      return {
        id: `c${index + 1}`,
        // 同一筆判定在比對中先送來的那一份與最後報告裡的那一份，用這個認得是同一則（判定的編號；判定失敗的用條文）
        key: finding ? finding.id : `${entry.source_id}:${entry.clause_id}#failed`,
        kind: item.kind,
        failed: item.failed,
        citation: entry.citation,
        web_url: entry.web_url || '',
        requirement: finding ? finding.requirement : (entry.heading || entry.citation),
        verdict: finding ? finding.verdict : '判定失敗',
        document_quote: finding && finding.quote_check.passed ? finding.document_quote : '',
        clause_quote: finding ? finding.clause_quote : '',
        reason: finding ? finding.reason : `大腦沒有交回合格的結果，這一條等於沒有比對，需要重跑或人工判讀。${(entry.failure || []).join('；')}`,
        suggestion: finding ? finding.suggestion : '',
        quote_failed: Boolean(finding && !finding.quote_check.passed),
        resolution: null,
        resolution_note: '',
        resolved_by: '',
        resolved_at: '',
      };
    });
  }

  // extra：Word 文件另外記下這一版改了哪些段落（docx_edits：段落編號 → 改過的字），下載這一版時寫回原檔
  async function addVersion(doc, text, note, extra) {
    const versions = await fileSpace.versionsOf(doc.id);
    const number = versions.length ? versions[versions.length - 1].version_no + 1 : 1;
    await fileSpace.write('versions', {
      document_id: doc.id, version_no: number, revision_label: doc.revision_label, text, note,
      created_by: reviewerName(), created_at: nowIso(), ...(extra || {}),
    }, true);
    doc.version_count = number;
    doc.updated_at = nowIso();
    await fileSpace.write('documents', doc);
    renderSidebar();
    return number;
  }

  // 比對跑完：審查意見以最後的報告為準重新整理一次。比對中已經出現過的（同一筆判定，用 key 認）沿用原本的編號，
  // 人在比對中做過的處理（打勾、不採納與理由、改過的意見）照樣留著；比對中沒出現過的給新的編號
  function reconcileComments(final, live) {
    if (!live) return final;
    const before = new Map(live.doc.comments.map((comment) => [comment.key, comment]));
    let counter = live.live ? live.live.counter : live.doc.comments.length;
    return final.map((comment) => {
      const seen = before.get(comment.key);
      if (!seen) return { ...comment, id: `c${counter += 1}` };
      const kept = { ...comment, id: seen.id, resolution: seen.resolution, resolution_note: seen.resolution_note,
        resolved_by: seen.resolved_by, resolved_at: seen.resolved_at };
      if (seen.edited) kept.edited = seen.edited;
      return kept;
    });
  }

  // live：比對中就打開的編輯器（沒有就是 null）。審查意見以最後的報告為準，人在比對中做過的處理照樣留著
  async function createReviewDocument(current, rawText, live) {
    const report = current.report;
    const text = rawText.replace(/\r\n?/g, '\n');
    let folderId = Number($('folder-select').value);
    if (!folderId || !(await fileSpace.get('folders', folderId))) {
      folderId = (await fileSpace.all('folders')).sort(byName)[0].id;
    }
    state.lastFolder = folderId;
    const name = report.document.name || '文件';
    const now = nowIso();
    const early = live ? live.doc : null;
    const doc = {
      folder_id: folderId, title: (early && early.title) || name.replace(/\.[^.]+$/, '') || name,
      revision_label: early ? early.revision_label : '', status: 'in_review',
      file_name: name, created_at: now, updated_at: now, finalized_at: null, version_count: 0,
      report, markdown: typeof current.markdown === 'string' ? current.markdown : null,
      comments: reconcileComments(commentsFromReport(report), live),
      log: [{ at: now, by: reviewerName(), action: '上傳並完成比對' }, ...(early ? early.log : [])],
      // Word：原本的檔案留在檔案空間裡（只在這個瀏覽器），編輯器照原樣顯示它，下載時把修改寫回它
      original_docx: state.requestWord && /\.docx$/i.test(name) ? state.requestWord : null,
    };
    doc.id = await fileSpace.write('documents', doc);
    await addVersion(doc, text, '上傳後的原文', doc.original_docx ? { docx_edits: {} } : null);
    return doc;
  }

  // 比對跑完：把文件存進選好的資料夾，然後直接在編輯器裡打開。拿不到文件內容時（例如從「之前的比對」打開）只顯示報告。
  async function startReview(current) {
    let text = null;
    try {
      text = state.requestText ? await state.requestText : null;
    } catch (error) {
      text = null;
    }
    if (typeof text !== 'string') return showReport(current);
    const live = state.liveEditor;
    state.liveEditor = null;
    let doc;
    try {
      doc = await createReviewDocument(current, text, live);
    } catch (error) {
      showReport(current);
      return reportError(`${storageMessage(error)} 所以這一次只顯示報告。`);
    }
    if (live && state.editor === live && state.mainView === 'editor') return finishLive(live, doc, current);
    return openEditor(doc.id, current);
  }

  // ── 邊比對邊審：送出之後馬上打開編輯器，審查意見一批一批出現 ──
  // 比對中的文件還沒存進檔案空間（跑完、拿到最後的報告才存）；這段期間文件先不能改，也不能確認、下載。

  // 送出之後：拿得到文件內容就打開編輯器，回傳 true；拿不到（例如接回別人開始的比對）回傳 false，照舊顯示步驟畫面
  async function openLiveEditor(real) {
    let text = null;
    try {
      text = state.requestText ? await state.requestText : null;
    } catch (error) {
      text = null;
    }
    if (typeof text !== 'string' || (!fileSpace.db && !fileSpace.memory)) return false;
    const name = state.requestName || '文件';
    const doc = {
      folder_id: Number($('folder-select').value) || null, title: name.replace(/\.[^.]+$/, '') || name, revision_label: '',
      status: 'in_review', file_name: name, report: { agencies: [], brain: { is_real: real } }, markdown: null,
      comments: [], log: [], original_docx: state.requestWord && /\.docx$/i.test(name) ? state.requestWord : null,
    };
    $('editor-failure').hidden = true;
    clear($('editor-failure'));
    showEditor(doc, { text: text.replace(/\r\n?/g, '\n'), version_no: 0, docx_edits: {} }, null,
      { keys: new Set(), counter: 0, current: 0, total: 0, step: '', failed: false });
    state.liveEditor = state.editor;
    return true;
  }

  function liveEditorShown() {
    return Boolean(state.liveEditor && state.editor === state.liveEditor && state.mainView === 'editor');
  }

  // 一批判定送來：和最後的報告用同一個分類（commentsFromReport → collectItems、NEEDS_ACTION）變成審查意見，
  // 已經有的（同一筆判定，例如接回同一次比對時從頭再送一次）不重複加
  function onFindings(payload) {
    const editor = state.liveEditor;
    if (!editor || !editor.live || !payload || !Array.isArray(payload.clauses)) return;
    const fresh = commentsFromReport(payload).filter((comment) => !editor.live.keys.has(comment.key));
    if (!fresh.length) return;
    for (const comment of fresh) {
      editor.live.keys.add(comment.key);
      comment.id = `c${editor.live.counter += 1}`;
    }
    editor.doc.comments.push(...fresh);
    if (state.editor !== editor || (editor.word && !editor.word.ready)) return;  // Word 還在排版：排好時會一起畫
    if (editor.word) markWordPaper(); else renderPaper();
    keepTyping(renderComments);
    updateSaveState();
  }

  // 編輯器最上面那一行：正在比對・第 n／共 m 條，加一條細的進度條
  function liveProgress(event) {
    const editor = state.liveEditor;
    if (!editor || !editor.live) return;
    const live = editor.live;
    if (event.step === 'judge' && event.total) {
      live.current = event.status === 'finished' ? event.total : (event.current || 0);
      live.total = event.total;
    }
    live.step = event.name || '';
    if (event.step === 'identify_agencies' && event.status === 'finished') {
      editor.doc.report.agencies = (event.message || '').split('（')[0].split('、').filter(Boolean).map((code) => ({ authority: code }));
      if (state.editor === editor) renderEditorMeta();
    }
    if (state.editor === editor) renderLiveStatus();
  }

  function renderLiveStatus() {
    const editor = state.editor;
    const live = editor && editor.live;
    $('live-status').hidden = !live;
    if (!live) return;
    const judging = live.total && live.current < live.total;
    $('live-text').textContent = live.failed ? '沒有跑完'
      : (judging || live.step === '逐項判定' ? `正在比對・第 ${live.current}／共 ${live.total} 條` : `正在比對・${live.step || '準備中'}`);
    const bar = $('live-bar');
    bar.hidden = live.failed;
    bar.max = live.total || 1;
    bar.value = live.total ? live.current : 0;
    bar.setAttribute('aria-label', live.total ? `比對進度：第 ${live.current}／共 ${live.total} 條` : '比對進度');
  }

  // 沒有跑完：留在編輯器，已經出現的意見照樣看得到，但文件不存、不能改，也不能確認、下載
  function stopLive() {
    const editor = state.liveEditor;
    state.liveEditor = null;
    if (!editor || !editor.live) return;
    editor.live.failed = true;
    if (state.editor === editor) {
      if ($('live-notice')) $('live-notice').textContent = '這一次沒有比對完，文件沒有存進檔案空間。';
      renderLiveStatus();
      updateSaveState();
    }
  }

  // 跑完：文件已經照最後的報告存好。就在同一個畫面換成正式的那一份（排好的 Word 不重排），文件變成可以改
  function finishLive(editor, doc, current) {
    Object.assign(editor, { doc, live: null, versionNo: doc.version_count });
    state.current = current;
    renderSidebar();
    return renderEditor();
  }

  // 比對中有新的意見進來時，右邊整個重畫：正在打的字與游標所在的地方照樣留著
  function keepTyping(render) {
    const list = $('comment-list');
    const keyOf = (node) => `${(node.closest('.comment, .bulk, .comment-group') || {}).id || ''}|${node.tagName}|${node.getAttribute('aria-label') || node.textContent}`;
    const fields = [...list.querySelectorAll('textarea, input, select')].map((node) => [keyOf(node), node.value]);
    const focused = list.contains(document.activeElement) ? keyOf(document.activeElement) : null;
    render();
    const now = [...list.querySelectorAll('textarea, input, select, button, summary')];
    for (const [key, value] of fields) {
      const node = now.find((item) => keyOf(item) === key);
      if (node) node.value = value;
    }
    const again = focused && now.find((item) => keyOf(item) === focused);
    if (again) again.focus({ preventScroll: true });
  }

  // ════════════════════════════════════════════════════════════
  // 畫面 4：文件編輯器——審查意見像留言一樣標在文件上
  // ════════════════════════════════════════════════════════════

  // 和後端核對引述的規則一樣（pharma_reg_mcp.library.split_quote）：去掉最外層的引號、在刪節號分段、連續空白當一個空白。
  const QUOTE_MARKS = '"\'“”‘’「」『』';
  function splitQuote(quote) {
    let text = String(quote || '').trim();
    while (text.length >= 2 && QUOTE_MARKS.includes(text[0]) && QUOTE_MARKS.includes(text[text.length - 1])) {
      text = text.slice(1, -1).trim();
    }
    return text.split(/\s*(?:…+|\.{3,})\s*/).map((part) => part.split(/\s+/).filter(Boolean).join(' ')).filter(Boolean);
  }

  // 把文件的空白正規化，並記住正規化後每一個字在原文的位置，找到引述之後才能標回原文。
  function flatten(text) {
    let flat = '';
    const map = [];
    let space = false;
    for (let index = 0; index < text.length; index += 1) {
      if (/\s/.test(text[index])) {
        if (flat) space = true;
        continue;
      }
      if (space) {
        flat += ' ';
        map.push(index - 1);
        space = false;
      }
      flat += text[index];
      map.push(index);
    }
    return { flat, map };
  }

  // 每一則意見標在文件的哪裡：anchored（找到原句）、missing（原句已經不在文件裡）、document（整份文件的意見）
  function anchorComments(text, comments) {
    const { flat, map } = flatten(text);
    const anchors = new Map();
    for (const comment of comments) {
      const fragments = splitQuote(comment.document_quote);
      if (!fragments.length) {
        anchors.set(comment.id, { state: 'document', ranges: [] });
        continue;
      }
      const ranges = [];
      let position = 0;
      for (const fragment of fragments) {
        const found = flat.indexOf(fragment, position);
        if (found < 0) break;
        ranges.push([map[found], map[found + fragment.length - 1] + 1]);
        position = found + fragment.length;
      }
      anchors.set(comment.id, ranges.length === fragments.length ? { state: 'anchored', ranges } : { state: 'missing', ranges: [] });
    }
    return anchors;
  }

  // ── 文件的文字 ↔ 排版後的畫面 ──
  // 文件存的是一份「每段一行」的文字（和 Word 讀進來、組回去用的是同一種）：「# 」開頭是標題、「- 」開頭是清單、
  // 「| 欄 | 欄 |」是表格、「> 」是引言、「---」是分隔線，其餘一行一段。編輯器把它排成像 Word 一樣的版面，
  // 儲存時再照同樣的規則寫回文字，所以審查意見的引述、Word 的匯入與匯出都不用改。

  const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
  const HR_LINE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;

  // 把文字切成一塊一塊（標題、段落、清單、表格…），每一塊記住內文在原文的哪裡，標記才放得回去。
  function parseBlocks(text) {
    const blocks = [];
    let position = 0;
    for (const line of text.split('\n')) {
      const start = position;
      position += line.length + 1;
      const last = blocks[blocks.length - 1];
      if (!line.trim()) { blocks.push({ type: 'gap' }); continue; }
      if (/^\s*\|/.test(line)) {
        if (TABLE_RULE.test(line)) { if (last && last.type === 'table') last.hasRule = true; continue; }
        const cells = [];
        let cellStart = null;
        for (let index = 0; index < line.length; index += 1) {
          if (line[index] !== '|') continue;
          if (cellStart !== null) cells.push(trimRange(line, start, cellStart, index));
          cellStart = index + 1;
        }
        if (cellStart !== null && line.slice(cellStart).trim()) cells.push(trimRange(line, start, cellStart, line.length));
        if (last && last.type === 'table') last.rows.push(cells);
        else blocks.push({ type: 'table', rows: [cells] });
        continue;
      }
      if (HR_LINE.test(line)) { blocks.push({ type: 'hr' }); continue; }
      let match = /^(\s*)(#{1,6})\s+/.exec(line);
      if (match) { blocks.push({ type: `h${Math.min(match[2].length, 3)}`, range: trimRange(line, start, match[0].length, line.length) }); continue; }
      match = /^(\s*)[-*+]\s+/.exec(line);
      if (match) {
        const range = trimRange(line, start, match[0].length, line.length);
        if (last && last.type === 'ul') last.items.push(range);
        else blocks.push({ type: 'ul', items: [range] });
        continue;
      }
      match = /^(\s*)>\s?/.exec(line);
      if (match) { blocks.push({ type: 'blockquote', range: trimRange(line, start, match[0].length, line.length) }); continue; }
      blocks.push({ type: 'p', range: trimRange(line, start, 0, line.length) });
    }
    return blocks.filter((block) => block.type !== 'gap');
  }

  function trimRange(line, lineStart, from, to) {
    while (from < to && /\s/.test(line[from])) from += 1;
    while (to > from && /\s/.test(line[to - 1])) to -= 1;
    return [lineStart + from, lineStart + to];
  }

  // 從編輯區取回文字：照上面的規則，把排版後的畫面寫回「每段一行」的文字。
  function inlineText(node) {
    let out = '';
    const walk = (parent) => {
      for (const child of parent.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) out += child.data.replace(/\n/g, ' ');
        else if (child.nodeName === 'BR') { if (child !== parent.lastChild) out += '\n'; }
        else walk(child);
      }
    };
    walk(node);
    return out.replace(/ /g, ' ');
  }

  function paperText(paper) {
    const lines = [];
    const block = (text) => { if (text.trim()) lines.push({ text: text.trim(), joined: false }); };
    const attached = (text) => lines.push({ text, joined: true });  // 清單的下一項、表格的下一列：不空行
    const visit = (node) => {
      const name = node.nodeName;
      if (node.nodeType === Node.TEXT_NODE) { block(node.data.replace(/\n/g, ' ')); return; }
      if (/^H[1-6]$/.test(name)) {
        const level = Math.min(Number(name[1]), 3);
        inlineText(node).split('\n').forEach((part, index) => block(index ? part : (part.trim() ? `${'#'.repeat(level)} ${part.trim()}` : '')));
      } else if (name === 'UL' || name === 'OL') {
        let number = 0;
        let first = true;
        for (const item of node.querySelectorAll('li')) {
          const text = inlineText(item).replace(/\n/g, ' ').trim();
          if (!text) continue;
          number += 1;
          const line = name === 'UL' ? `- ${text}` : `${number}. ${text}`;
          if (first) block(line); else attached(line);
          first = false;
        }
      } else if (name === 'TABLE') {
        const rows = [...node.querySelectorAll('tr')].map((row) => [...row.children].map((cell) => inlineText(cell).replace(/\n/g, ' ').trim().replace(/\|/g, '｜')));
        rows.forEach((cells, index) => {
          const line = `| ${cells.join(' | ')} |`;
          if (index === 0) block(line); else attached(line);
          if (index === 0) attached(`|${' --- |'.repeat(cells.length)}`);
        });
      } else if (name === 'BLOCKQUOTE') {
        inlineText(node).split('\n').forEach((part) => block(part.trim() ? `> ${part.trim()}` : ''));
      } else if (name === 'HR') {
        block('---');
      } else if ((name === 'DIV' || name === 'P') && node.querySelector('p, div, h1, h2, h3, h4, h5, h6, ul, ol, table, blockquote, hr')) {
        for (const child of node.childNodes) visit(child);  // 瀏覽器有時把新的一段包在另一段裡
      } else {
        inlineText(node).split('\n').forEach(block);
      }
    };
    for (const child of paper.childNodes) visit(child);
    return lines.map((line, index) => (index === 0 ? '' : (line.joined ? '\n' : '\n\n')) + line.text).join('') + (lines.length ? '\n' : '');
  }

  function mostSevere(comments) {
    const open = comments.filter((comment) => !comment.resolution);
    if (!open.length) return null;
    return SEVERITY.find((kind) => open.some((comment) => kindOf(comment) === kind)) || kindOf(open[0]);
  }

  function markClass(comments, active) {
    const kind = mostSevere(comments);
    const ids = comments.map((comment) => comment.id);
    return `anchor ${kind ? `k-${kind}` : 'is-resolved'}${active && ids.includes(active) ? ' is-active' : ''}`;
  }

  // ── Word：照原本的樣子顯示，仍然可以改 ──
  // 原本的 Word 檔用 docx-preview 排出來（字型、表格、編號、頁面大小、頁首頁尾都照原檔），內文的每一段可以直接改。
  // 段落怎麼對回原檔：排版之前先在 document.xml 的每一個 w:p 裡放一個書籤當記號，照出現的順序編號（表格裡的也算），
  // 和後端 word.py 數段落的方法一樣；排好之後把記號換成那一段的 data-wp，記號本身拿掉。頁首頁尾、註腳沒有記號，不能改。
  // 下載時只把改過的段落（編號 → 現在的字）連同原檔送給後端寫回去；寫不回去時改用照文字重新組的那一條路，並說一聲。

  const WORD_MARK = 'pharma-reg-wp-';
  let wordLibraries = null;
  function loadWordLibraries() {
    if (!wordLibraries) {
      const load = (src) => new Promise((resolve, reject) => {
        document.head.append(h('script', { src, on: { load: resolve, error: () => reject(new Error('顯示 Word 用的程式載入失敗')) } }));
      });
      wordLibraries = load('/static/vendor/jszip.min.js').then(() => load('/static/vendor/docx-preview.min.js')).then(() => {
        if (!window.JSZip || !window.docx) throw new Error('顯示 Word 用的程式沒有載入');
      }).catch((error) => { wordLibraries = null; throw error; });
    }
    return wordLibraries;
  }

  // 在每一個 w:p 裡放記號（只改給畫面用的這一份，原檔不動）。命名空間取自內文的根元素，和後端數的是同一種 p。
  async function markedWord(bytes) {
    const zip = await window.JSZip.loadAsync(bytes);
    const part = zip.file('word/document.xml');
    if (!part) throw new Error('檔案裡沒有內文');
    const xml = new DOMParser().parseFromString(await part.async('string'), 'application/xml');
    const root = xml.documentElement;
    if (!root || xml.getElementsByTagName('parsererror').length || root.localName !== 'document') throw new Error('內文讀不出來');
    const ns = root.namespaceURI;
    const prefix = root.prefix ? `${root.prefix}:` : '';
    const paragraphs = xml.getElementsByTagNameNS(ns, 'p');
    const count = paragraphs.length;
    for (let index = 0; index < count; index += 1) {
      const paragraph = paragraphs[index];
      const mark = xml.createElementNS(ns, `${prefix}bookmarkStart`);
      mark.setAttributeNS(ns, `${prefix}id`, String(900000000 + index));
      mark.setAttributeNS(ns, `${prefix}name`, `${WORD_MARK}${index}`);
      const props = [...paragraph.children].find((child) => child.namespaceURI === ns && child.localName === 'pPr');
      paragraph.insertBefore(mark, props ? props.nextSibling : paragraph.firstChild);
    }
    zip.file('word/document.xml', new XMLSerializer().serializeToString(xml));
    return { data: await zip.generateAsync({ type: 'arraybuffer' }), count };
  }

  // docx-preview 把樣式寫成 <style>；這個頁面的內容安全政策不讓網頁塞 <style>，所以改成「採用的樣式表」放進頁面
  let wordSheet = null;
  function useWordStyles(cssText) {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(cssText);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets.filter((item) => item !== wordSheet), sheet];
    wordSheet = sheet;
  }

  // 一段 Word 在畫面上的字：換行是 \n；定位字元（docx-preview 畫成一個全形空白）是 \t
  function wordParagraphText(paragraph) {
    let out = '';
    const walk = (parent) => {
      for (const child of parent.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) out += child.data;
        else if (child.nodeName === 'BR') out += '\n';
        else if (child.nodeName === 'SPAN' && !child.children.length && child.textContent === ' ') out += '\t';
        else walk(child);
      }
    };
    walk(paragraph);
    return out.replace(/ /g, ' ').replace(/\n$/, '');  // 瀏覽器在一段最後補的換行不算
  }

  // 把一段換成新的字：留下這一段第一個有字的 run（它的字型、大小照舊），其餘拿掉——和寫回原檔的結果一樣
  function setWordParagraph(paragraph, text) {
    const run = [...paragraph.querySelectorAll('span')].find((span) => !span.children.length && span.textContent.trim());
    const pieces = [];
    text.split('\n').forEach((part, index) => {
      if (index) pieces.push(h('br'));
      if (part) pieces.push(document.createTextNode(part));
    });
    if (run) {
      clear(run).append(...pieces);
      clear(paragraph).append(run);
    } else {
      clear(paragraph).append(...pieces);
    }
  }

  // 畫面上的內文組成一份文字（段落之間換行），並記住每一個文字節點在裡面的位置：找原句、放標記都用它
  function wordTextMap(paper) {
    let text = '';
    const nodes = [];
    for (const paragraph of paper.querySelectorAll('p[data-wp]')) {
      if (text) text += '\n';
      const walker = document.createTreeWalker(paragraph, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        nodes.push({ node, start: text.length });
        text += node.data;
      }
    }
    return { text, nodes };
  }

  // 比對用的文字是從 Word 取出來的：標題前面有「# 」、清單前面有「- 」、表格一列寫成「| 欄 | 欄 |」。
  // 畫面上的 Word 沒有這些記號，所以先把每一行開頭的記號與表格的直線拿掉，其餘照 anchorComments 原本的規則找
  function wordQuote(quote) {
    return String(quote || '').split('\n')
      .map((line) => line.replace(/^\s*(?:#{1,6}\s+|[-*+]\s+|>\s?)/, '').replace(/\s*\|\s*/g, ' ')).join('\n');
  }
  function wordAnchors(comments, map) {
    const { text } = map || wordTextMap($('doc-paper'));
    return anchorComments(text, comments.map((comment) => ({ ...comment, document_quote: wordQuote(comment.document_quote) })));
  }

  // 把審查意見標在排好的 Word 上：先拿掉舊的標記，再照 anchorComments 找到的位置把字包成 <mark>
  function markWordPaper() {
    const editor = state.editor;
    const paper = $('doc-paper');
    for (const mark of [...paper.querySelectorAll('mark[data-comments]')]) mark.replaceWith(...mark.childNodes);
    paper.normalize();
    const comments = editor.doc.comments;
    const map = wordTextMap(paper);
    editor.anchors = wordAnchors(comments, map);
    const cuts = new Set();
    for (const anchor of editor.anchors.values()) for (const [from, to] of anchor.ranges) { cuts.add(from); cuts.add(to); }
    for (const { node, start } of map.nodes) {
      const end = start + node.data.length;
      const pieces = [];
      let current = node;
      let offset = start;
      for (const point of [...cuts].filter((cut) => cut > start && cut < end).sort((a, b) => a - b)) {
        const rest = current.splitText(point - offset);
        pieces.push([current, offset, point]);
        current = rest;
        offset = point;
      }
      pieces.push([current, offset, end]);
      for (const [piece, a, b] of pieces) {
        if (a >= b) continue;
        const covering = comments.filter((comment) => editor.anchors.get(comment.id).ranges.some(([x, y]) => x <= a && b <= y));
        if (!covering.length) continue;
        const mark = h('mark', { class: markClass(covering, editor.active), 'data-comments': covering.map((comment) => comment.id).join(' ') });
        piece.replaceWith(mark);
        mark.append(piece);
      }
    }
  }

  // 每一段改過的字：段落編號 → 現在的字（和原檔一樣的不算）。段落對不起來時回傳 null
  function wordEdits() {
    const { word } = state.editor;
    const edits = {};
    const seen = new Set();
    for (const paragraph of $('doc-paper').querySelectorAll('p[data-wp]')) {
      const index = paragraph.getAttribute('data-wp');
      if (seen.has(index) || !word.baseline.has(index)) return null;
      seen.add(index);
      const text = wordParagraphText(paragraph);
      if (text !== word.baseline.get(index)) edits[index] = text;
    }
    return seen.size === word.baseline.size ? edits : null;
  }

  // 畫面上的 Word 寫成「每段一行」的文字（表格寫成「| 欄 | 欄 |」）：存進系統版本、寫不回原檔時照它重新組
  function wordPlainText(paper) {
    const blocks = [];
    const tables = new Set();
    const line = (paragraph) => wordParagraphText(paragraph).replace(/\s*\n\s*/g, ' ').trim();
    for (const paragraph of paper.querySelectorAll('p[data-wp]')) {
      let table = paragraph.closest('table');
      if (!table) {
        if (line(paragraph)) blocks.push(line(paragraph));
        continue;
      }
      while (table.parentElement && table.parentElement.closest('table')) table = table.parentElement.closest('table');
      if (tables.has(table)) continue;
      tables.add(table);
      const rows = [...table.rows].map((row) => [...row.cells].map((cell) => [...cell.querySelectorAll('p[data-wp]')]
        .map(line).filter(Boolean).join(' ').replace(/\|/g, '／'))).filter((cells) => cells.some(Boolean));
      if (rows.length) blocks.push(rows.map((cells, index) => `| ${cells.join(' | ')} |${index === 0 ? `\n|${' --- |'.repeat(cells.length)}` : ''}`).join('\n'));
    }
    return blocks.length ? `${blocks.join('\n\n')}\n` : '';
  }

  // 第一次打開一份 Word：排版、替段落編號、套上最新一版改過的字、每一段變成可以改的。失敗就改用文字顯示。
  async function prepareWordPaper() {
    const editor = state.editor;
    const paper = clear($('doc-paper'));
    paper.classList.add('is-word');
    paper.setAttribute('role', 'document');
    paper.removeAttribute('aria-multiline');
    paper.removeAttribute('contenteditable');
    try {
      await loadWordLibraries();
      const { data, count } = await markedWord(editor.word.bytes);
      const styles = document.createElement('div');  // 不放進頁面：裡面的 <style> 由 useWordStyles 改成樣式表
      const holder = h('div', { class: 'word-holder' });
      await window.docx.renderAsync(data, holder, styles, {
        className: 'docx', inWrapper: true, breakPages: false, ignoreFonts: true, useBase64URL: true,
        renderAltChunks: false, renderComments: false, renderChanges: false, experimental: false,
      });
      if (state.editor !== editor) return;  // 排版的期間已經換成別份文件
      useWordStyles([...styles.querySelectorAll('style')].map((node) => node.textContent).join('\n'));
      for (const link of holder.querySelectorAll('a[href]')) link.removeAttribute('href');  // 文件裡的連結只當字看
      const baseline = new Map();
      for (const mark of [...holder.querySelectorAll(`span[id^="${WORD_MARK}"]`)]) {
        const index = mark.id.slice(WORD_MARK.length);
        const paragraph = mark.closest('p');
        mark.remove();
        if (!paragraph || paragraph.closest('header, footer, ol') || paragraph.hasAttribute('data-wp')) continue;
        paragraph.setAttribute('data-wp', index);
        baseline.set(index, wordParagraphText(paragraph));
      }
      paper.append(holder);
      Object.assign(editor.word, { ready: true, count, baseline });
      for (const [index, text] of Object.entries(editor.edits || {})) {
        const paragraph = holder.querySelector(`p[data-wp="${index}"]`);
        if (paragraph) setWordParagraph(paragraph, text);
      }
      for (const paragraph of holder.querySelectorAll('p[data-wp]')) {
        if (editor.readOnly || editor.live) paragraph.removeAttribute('contenteditable');
        else paragraph.setAttribute('contenteditable', 'true');
      }
    } catch (error) {
      if (state.editor !== editor) return;
      editor.word = null;
      editor.wordProblem = `這份 Word 沒辦法照原本的樣子顯示（${(error && error.message) || error}），先改用文字顯示；下載時會照文字重新組成 Word。`;
      paper.classList.remove('is-word');
    }
  }

  // 編輯器裡現在的內容：文字（存成系統版本的那一份），Word 另外有改過的段落
  function currentContent() {
    const editor = state.editor;
    const paper = $('doc-paper');
    if (!editor.word) return { text: paperText(paper) };
    const edits = wordEdits();
    return { text: wordPlainText(paper), edits, key: JSON.stringify(edits) };
  }

  async function openEditor(id, current) {
    const doc = await fileSpace.get('documents', id);
    if (!doc) {
      goMain('home');
      return formError('檔案空間裡找不到這份文件。');
    }
    const versions = await fileSpace.versionsOf(id);
    return showEditor(doc, versions[versions.length - 1], current);
  }

  // live：比對還在跑（邊比對邊審）時的狀態；平常是 null
  function showEditor(doc, latest, current, live) {
    const edits = latest.docx_edits || {};
    state.editor = {
      doc, text: latest.text, savedText: latest.text, versionNo: latest.version_no,
      // Word（有留著原檔的）：照原樣顯示；edits 是最新一版改過的段落
      word: isWord(doc) && doc.original_docx ? { bytes: doc.original_docx, ready: false } : null,
      edits, savedEdits: JSON.stringify(edits), wordProblem: '',
      readOnly: doc.status === 'finalized', dirty: false, anchors: new Map(),
      active: null, filter: doc.status === 'finalized' ? 'all' : 'open', rejecting: null, editing: null, menu: null, bulk: null, message: '',
      live: live || null,
      // 已經出現過的意見：新進來的才有出現的動畫，重畫時不會再播一次
      shown: new Set(doc.comments.map((comment) => comment.id)),
    };
    state.current = live ? null : (current || { report: doc.report, markdown: doc.markdown, hasMarkdown: typeof doc.markdown === 'string', score: null, runId: null });
    state.agencyFilter = 'all';
    state.showAll = {};
    renderEditor();
    return goMain('editor');
  }

  async function renderEditorMeta() {
    const editor = state.editor;
    const { doc } = editor;
    const folder = doc.folder_id ? await fileSpace.get('folders', doc.folder_id) : null;
    if (state.editor !== editor) return;
    const authorities = doc.report.agencies.map((agency) => agency.authority).join('、');
    const status = editor.live ? (authorities ? `對照 ${authorities}・比對中` : '比對中') : `對照 ${authorities}・${STATUS_TEXT[doc.status]}`;
    $('editor-meta').textContent = `${folder ? folder.name : '（資料夾已不存在）'} ›　${status}・原始檔 ${doc.file_name}`;
  }

  async function renderEditor() {
    const editor = state.editor;
    const { doc } = editor;
    $('doc-title').value = doc.title;
    $('doc-rev').value = doc.revision_label;
    $('doc-rev').disabled = editor.readOnly;
    $('doc-reviewer').value = state.reviewer || '';
    $('editor-save').hidden = editor.readOnly || Boolean(editor.live);
    $('editor-finalize').hidden = editor.readOnly;
    $('finalize-panel').hidden = true;
    if (!editor.live) {  // 比對中出錯時的說明，跑完（或換一份文件）就收起來
      $('editor-failure').hidden = true;
      clear($('editor-failure'));
    }
    renderLiveStatus();
    await renderEditorMeta();
    if (state.editor !== editor) return;
    // Word 只排一次：比對很快跑完時，跑完的那一次重畫會遇到還在排的這一份，等它排完就好，不要再排一份
    if (editor.word && !editor.word.ready) await (editor.word.preparing || (editor.word.preparing = prepareWordPaper()));
    if (state.editor !== editor) return;

    const notices = clear($('editor-notices'));
    if (editor.readOnly) {
      notices.append(h('p', { class: 'notice is-ok', text:
        `已定稿（${doc.revision_label || '未填文件版次'}，系統版本 v${editor.versionNo}，${localTime(doc.finalized_at)}）。只能看、不能改。` }));
    }
    if (!doc.report.brain.is_real) {
      notices.append(h('p', { class: 'notice is-warning', text:
        `${hosted() ? NOT_REAL_HOSTED : NOT_REAL_LOCAL}：下面的審查意見是示範用的，不能當作合規判斷的依據。` }));
    }
    if (!fileSpace.persistent()) {
      notices.append(h('p', { class: 'notice is-warning', text:
        '這個瀏覽器不讓網站儲存資料（可能是無痕模式）：檔案空間只在這一頁開著的期間有效，關掉就沒了。請記得下載。' }));
    }
    if (editor.live) {
      notices.append(h('p', { class: 'notice is-info', id: 'live-notice', text: editor.live.failed
        ? '這一次沒有比對完，文件沒有存進檔案空間。'
        : '比對還在進行：審查意見會一則一則出現，可以先看、先處理。跑完之後才能改文件、確認與下載。' }));
    }
    if (editor.wordProblem) notices.append(h('p', { class: 'notice is-warning', text: editor.wordProblem }));
    if (editor.word && !editor.readOnly && !editor.live) {
      notices.append(h('p', { class: 'notice is-info', text:
        'Word 照原本的樣子顯示，每一段都可以直接改。改過的段落寫回原檔時會沿用那一段第一個字的格式，同一段裡混用的粗體、顏色等可能會不見。' }));
    }
    if (!editor.readOnly && !(state.reviewer || '').trim()) {
      notices.append(h('p', { class: 'notice is-info', id: 'reviewer-hint', text:
        '先在上面填「審閱者」：每一次儲存、每一則意見的處理都會記下名字，定稿時一定要有。' }));
    }
    renderPaper();
    renderComments();
    updateSaveState();
  }

  function renderPaper() {
    const editor = state.editor;
    const paper = $('doc-paper');
    const word = Boolean(editor.word);
    $('block-style').hidden = word;  // Word 的段落樣式照原檔，這裡不換
    document.querySelector('#doc-toolbar [data-command="insertUnorderedList"]').hidden = word;
    if (word) {
      $('doc-toolbar').hidden = editor.readOnly || Boolean(editor.live);
      for (const paragraph of paper.querySelectorAll('p[data-wp]')) {  // 比對跑完（live 結束）時，在這裡變成可以改
        if (editor.readOnly || editor.live) paragraph.removeAttribute('contenteditable');
        else paragraph.setAttribute('contenteditable', 'true');
      }
      return markWordPaper();
    }
    paper.classList.remove('is-word');
    paper.setAttribute('role', 'textbox');
    paper.setAttribute('aria-multiline', 'true');
    clear(paper);
    const { text } = editor;
    const comments = editor.doc.comments;
    editor.anchors = anchorComments(text, comments);
    const cuts = new Set();
    for (const anchor of editor.anchors.values()) for (const [from, to] of anchor.ranges) { cuts.add(from); cuts.add(to); }
    const points = [...cuts].sort((a, b) => a - b);
    // 原文 [from, to) 這一段放進 parent：被意見標到的部分包成 <mark>，沒標到的是一般文字
    const runs = (parent, [from, to]) => {
      const edges = [from, ...points.filter((point) => point > from && point < to), to];
      for (let index = 0; index < edges.length - 1; index += 1) {
        const [a, b] = [edges[index], edges[index + 1]];
        if (a >= b) continue;
        const piece = text.slice(a, b);
        const covering = comments.filter((comment) => editor.anchors.get(comment.id).ranges.some(([x, y]) => x <= a && b <= y));
        parent.append(covering.length
          ? h('mark', { class: markClass(covering, editor.active), 'data-comments': covering.map((comment) => comment.id).join(' '), text: piece })
          : document.createTextNode(piece));
      }
      if (!parent.childNodes.length) parent.append(h('br'));
      return parent;
    };
    for (const block of parseBlocks(text)) {
      if (block.type === 'hr') paper.append(h('hr'));
      else if (block.type === 'ul') paper.append(h('ul', null, block.items.map((range) => runs(h('li'), range))));
      else if (block.type === 'table') {
        paper.append(h('table', null, h('tbody', null, block.rows.map((cells, row) => h('tr', null,
          cells.map((range) => runs(h(row === 0 && block.hasRule ? 'th' : 'td'), range)))))));
      } else paper.append(runs(h(block.type), block.range));
    }
    if (!paper.childNodes.length) paper.append(h('p', null, h('br')));
    if (editor.readOnly || editor.live) {  // 比對中先不能改：跑完、存好之後才改
      paper.removeAttribute('contenteditable');
    } else {
      paper.setAttribute('contenteditable', 'true');
      try { document.execCommand('defaultParagraphSeparator', false, 'p'); } catch (error) { /* 舊瀏覽器沒有這個指令也沒關係 */ }
    }
    $('doc-toolbar').hidden = editor.readOnly || Boolean(editor.live);
    editor.renderedText = paperText(paper);  // 排版後還沒改過的樣子：和它一樣就是沒有修改
  }

  // 意見的處理狀態變了，只換標記的顏色，不重排文件（正在改的內容和游標都不動）。
  function refreshMarks() {
    const editor = state.editor;
    const byId = new Map(editor.doc.comments.map((comment) => [comment.id, comment]));
    for (const mark of $('doc-paper').querySelectorAll('mark[data-comments]')) {
      const covering = (mark.getAttribute('data-comments') || '').split(' ').map((id) => byId.get(id)).filter(Boolean);
      mark.className = markClass(covering, editor.active);
    }
  }

  function openCount() {
    return state.editor.doc.comments.filter((comment) => !comment.resolution).length;
  }

  function updateSaveState() {
    const editor = state.editor;
    if (!editor) return;
    const line = $('save-state');
    line.classList.toggle('is-dirty', editor.dirty);
    line.textContent = editor.dirty ? '有還沒儲存的修改' : (editor.message || `系統版本 v${editor.versionNo}`);
    const open = openCount();
    const total = editor.doc.comments.length;
    $('editor-finalize').disabled = open > 0;
    $('editor-finalize').textContent = open ? `確認（還有 ${open} 則）` : '確認';
    // 全部審查意見都由人處理過（已修正或不採納），才能下載
    const locked = !editor.readOnly && open > 0;
    $('editor-download').disabled = locked;
    $('editor-download').textContent = locked ? '🔒 下載' : '下載';
    $('editor-download').title = locked ? `還有 ${open} 則審查意見沒處理，全部處理完才能下載` : '下載 Word（審查意見與處理經過寫成 Word 的註解）';
    // 比對還沒跑完：最後的報告還沒到，不能確認、下載，也還沒有完整報告可看
    if (editor.live) {
      $('editor-finalize').disabled = true;
      $('editor-download').disabled = true;
      $('editor-download').textContent = '🔒 下載';
      $('editor-download').title = '比對跑完、全部審查意見都處理完，才能下載';
    }
    $('editor-report').disabled = Boolean(editor.live);
    renderCommentNav();
    clear($('review-progress')).append(...[  // 沒有意見時只有一行字（append 遇到 null 會印出「null」）
      h('span', { text: total ? `已審 ${total - open} / ${total} 則` : '沒有審查意見' }),
      total ? h('progress', { max: String(total), value: String(total - open), 'aria-label': '審查進度' }) : null].filter(Boolean));
  }

  // 最上面的「‹ n / m ›」：在還沒處理的意見之間跳（照右邊排的順序）。兩顆真的按鈕，鍵盤按得到
  function unresolvedInOrder() {
    const open = new Set(state.editor.doc.comments.filter((comment) => !comment.resolution).map((comment) => comment.id));
    return [...document.querySelectorAll('#comment-list .comment[data-comment]')]
      .map((card) => card.getAttribute('data-comment')).filter((id) => open.has(id));
  }
  function renderCommentNav() {
    const editor = state.editor;
    const ids = editor ? unresolvedInOrder() : [];
    $('comment-nav').hidden = !ids.length;
    const at = ids.indexOf(editor && editor.active);
    $('comment-nav-count').textContent = `${at >= 0 ? at + 1 : '–'} / ${ids.length}`;
  }
  function stepComment(direction) {
    const editor = state.editor;
    const ids = unresolvedInOrder();
    if (!ids.length) return;
    const at = ids.indexOf(editor.active);
    const next = ids[at < 0 ? (direction > 0 ? 0 : ids.length - 1) : (at + direction + ids.length) % ids.length];
    const card = $(`comment-${next}`);
    if (card && card.closest('details:not([open])')) {  // 收在「整份文件的意見」裡：先展開
      editor.looseOpen = true;
      renderComments();
    }
    activate(next, (editor.anchors.get(next) || {}).state === 'anchored');
    const shown = $(`comment-${next}`);
    if (shown) shown.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    renderCommentNav();
  }
  $('comment-prev').addEventListener('click', () => stepComment(-1));
  $('comment-next').addEventListener('click', () => stepComment(1));

  function editorMessage(message) {
    state.editor.message = message;
    updateSaveState();
  }

  async function persistDoc() {
    if (state.editor.live) return;  // 比對中的文件還沒存進檔案空間：跑完時連同這段期間的處理一起存
    state.editor.doc.updated_at = nowIso();
    await fileSpace.write('documents', state.editor.doc);
    renderSidebar();
  }

  function logAction(action) {
    state.editor.doc.log.push({ at: nowIso(), by: reviewerName(), action });
  }

  function activate(id, scrollToText) {
    const editor = state.editor;
    editor.active = id;
    refreshMarks();
    for (const card of document.querySelectorAll('#comment-list .comment')) card.classList.toggle('is-active', card.id === `comment-${id}`);
    layoutComments();
    renderCommentNav();
    if (scrollToText) {
      const mark = $('doc-paper').querySelector('mark.is-active');
      if (mark) mark.scrollIntoView({ block: 'center', behavior: 'smooth' });
    } else {
      const card = $(`comment-${id}`);
      if (card) card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  }

  // ── 像 Google 文件：標在句子上的意見，卡片排在那一句的旁邊；卡片疊到時往下推 ──
  const WIDE_EDITOR = window.matchMedia('(min-width: 1100px)');
  function layoutComments() {
    const box = document.querySelector('#comment-list .anchored-list');
    if (!box || !state.editor) return;
    const aligned = WIDE_EDITOR.matches;
    box.classList.toggle('is-aligned', aligned);
    const cards = [...box.querySelectorAll(':scope > .comment')];
    if (!aligned) {
      for (const card of cards) card.style.removeProperty('top');
      box.style.removeProperty('height');
      return;
    }
    const origin = box.getBoundingClientRect().top;
    const paper = $('doc-paper');
    const wanted = cards.map((card) => {
      const id = card.getAttribute('data-comment');
      const mark = [...paper.querySelectorAll('mark[data-comments]')].find((node) => node.getAttribute('data-comments').split(' ').includes(id));
      return mark ? mark.getBoundingClientRect().top - origin : 0;
    });
    // 選中的那一則對齊它的句子；前面的往上讓、後面的往下推
    const active = cards.findIndex((card) => card.getAttribute('data-comment') === state.editor.active);
    const tops = wanted.map((top) => Math.max(0, top));
    const heights = cards.map((card) => card.offsetHeight);
    const gap = 10;
    const pivot = active >= 0 ? active : 0;
    for (let index = pivot + 1; index < cards.length; index += 1) tops[index] = Math.max(tops[index], tops[index - 1] + heights[index - 1] + gap);
    for (let index = pivot - 1; index >= 0; index -= 1) tops[index] = Math.min(tops[index], tops[index + 1] - heights[index] - gap);
    const shift = tops.length ? Math.max(0, -Math.min(...tops)) : 0;
    cards.forEach((card, index) => card.style.setProperty('top', `${tops[index] + shift}px`));
    const bottom = cards.length ? tops[cards.length - 1] + shift + heights[cards.length - 1] : 0;
    box.style.setProperty('height', `${bottom}px`);
  }
  let layoutPending = false;
  function scheduleLayout() {
    if (layoutPending) return;
    layoutPending = true;
    window.requestAnimationFrame(() => { layoutPending = false; layoutComments(); });
  }
  window.addEventListener('resize', scheduleLayout);
  WIDE_EDITOR.addEventListener('change', scheduleLayout);

  // ── 右邊的審查意見 ──

  function renderComments() {
    const editor = state.editor;
    const list = clear($('comment-list'));
    const comments = editor.doc.comments;
    const open = openCount();
    list.append(h('div', { class: 'comment-head' },
      h('h2', { text: '審查意見' }),
      h('p', { class: 'meta', text: comments.length
        ? (open ? `還有 ${open} 則未處理，共 ${comments.length} 則。每一則都要打勾（已修正）或不採納，才能確認與下載；不同意 AI 的說法可以按 ✎ 改。` : `${comments.length} 則都處理完了，可以確認。`)
        : '這次比對沒有需要處理的項目。' }),
      comments.length ? h('span', { class: 'chip-row', role: 'group', 'aria-label': '顯示哪些意見' },
        [['open', '未處理'], ['all', '全部（含已處理）']].map(([value, label]) => h('button', {
          type: 'button', class: 'chip', 'aria-pressed': String(editor.filter === value), text: label,
          on: { click: () => { editor.filter = value; renderComments(); } },
        }))) : null));

    const shown = comments.filter((comment) => editor.filter === 'all' || !comment.resolution);
    const anchorOf = (comment) => editor.anchors.get(comment.id) || { state: 'document', ranges: [] };

    // 沒有標在文件上的意見（整份文件的意見），依判定分組，收在最上面；同一組可以一次處理（例如「文件未提及」常常有幾十項）
    const loose = shown.filter((comment) => anchorOf(comment).state !== 'anchored');
    if (loose.length) {
      const looseOpen = loose.filter((comment) => !comment.resolution).length;
      const fold = h('details', { class: 'loose-comments', open: editor.looseOpen ? '' : null },
        h('summary', null, h('span', { text: `整份文件的意見（${loose.length}）` }), h('span', { class: 'fold-note', text: looseOpen ? `未處理 ${looseOpen}` : '都處理完了' })));
      fold.addEventListener('toggle', () => { editor.looseOpen = fold.open; scheduleLayout(); });
      for (const kind of SEVERITY) {
        const group = loose.filter((comment) => comment.kind === kind);
        if (!group.length) continue;
        const unresolved = group.filter((comment) => !comment.resolution);
        fold.append(h('div', { class: 'comment-group' },
          h('span', { text: `${KIND_LABEL[kind]}・沒有對應的句子（${group.length}）` }),
          !editor.readOnly && unresolved.length > 1 && editor.bulk !== kind
            ? h('button', { type: 'button', class: 'link-button', text: `這 ${unresolved.length} 項一次處理`, on: { click: () => { editor.bulk = kind; editor.looseOpen = true; renderComments(); } } })
            : null));
        if (editor.bulk === kind && !editor.readOnly) fold.append(bulkForm(kind, unresolved));
        group.forEach((comment) => fold.append(commentCard(comment)));
      }
      list.append(fold);
    }

    const anchored = shown.filter((comment) => anchorOf(comment).state === 'anchored')
      .sort((a, b) => anchorOf(a).ranges[0][0] - anchorOf(b).ranges[0][0]);
    list.append(h('div', { class: 'anchored-list' }, anchored.map(commentCard)));
    if (!shown.length && comments.length) list.append(h('p', { class: 'muted', text: '沒有未處理的意見。' }));
    scheduleLayout();
    renderCommentNav();
  }

  function bulkForm(kind, unresolved) {
    const editor = state.editor;
    const note = h('textarea', { rows: '2', 'aria-label': '一次處理的理由', placeholder: '理由（不採納時必填），例如：這份 SOP 的範圍不包含這些要求' });
    const error = h('p', { class: 'comment-flag', role: 'alert', hidden: true });
    const ids = unresolved.map((comment) => comment.id);
    return h('div', { class: 'bulk' },
      h('p', { class: 'help', text: `會套用到這一組還沒處理的 ${ids.length} 項，每一項都會記下審閱者與時間。` }),
      note, error,
      h('div', { class: 'button-row' },
        h('button', { type: 'button', class: 'button is-small', text: '都已補上', on: { click: () => resolveComments(ids, 'fixed', note.value) } }),
        h('button', { type: 'button', class: 'button is-small', text: '都不採納', on: { click: () => {
          if (!note.value.trim()) { error.hidden = false; error.textContent = '不採納要寫理由。'; return undefined; }
          return resolveComments(ids, 'rejected', note.value);
        } } }),
        h('button', { type: 'button', class: 'button is-quiet is-small', text: '取消', on: { click: () => { editor.bulk = null; renderComments(); } } })));
  }

  function commentCard(comment) {
    const editor = state.editor;
    const anchor = editor.anchors.get(comment.id) || { state: 'document' };
    let flag = null;
    if (anchor.state === 'missing') flag = '文件裡已經找不到原本被指出的句子（可能已經改掉了）。';
    else if (anchor.state === 'document') {
      if (comment.quote_failed) flag = `引述核對未通過：大腦給的判定是「${comment.verdict}」，但它引用的文字和原文對不起來，請人工確認。`;
      else if (comment.failed) flag = '這一條沒有比對成功，需要重跑或人工判讀。';
    }
    const expanded = editor.expanded && editor.expanded.has(comment.id);
    const toggleExpanded = () => {
      editor.expanded = editor.expanded || new Set();
      if (expanded) editor.expanded.delete(comment.id); else editor.expanded.add(comment.id);
      renderComments();
    };
    const fresh = !editor.shown.has(comment.id);  // 比對中剛送來的：出現時有一個小動畫（只播一次）
    editor.shown.add(comment.id);
    const card = h('article', {
      class: `comment k-${kindOf(comment)}${fresh ? ' is-new' : ''}${comment.resolution ? ' is-resolved' : ''}${editor.active === comment.id ? ' is-active' : ''}${editor.menu === comment.id ? ' has-menu' : ''}`,
      id: `comment-${comment.id}`, 'data-comment': comment.id,
      on: { click: (event) => {
        if (event.target.closest('button, textarea, select, label, a, summary, [role="menu"]')) return;
        activate(comment.id, true);
      } },
    });
    const editedLine = comment.edited
      ? h('p', { class: 'comment-audit', text: `已由 ${comment.edited.by} 編輯（${localTime(comment.edited.at)}）` }) : null;
    // 處理過的意見收成一行（像 Google 文件按了勾勾之後），要看再展開；紀錄一直留著
    if (comment.resolution && !expanded) {
      card.append(h('p', { class: `comment-res${comment.resolution === 'rejected' ? ' is-rejected' : ''}` },
        `${comment.resolution === 'fixed' ? '✓ 已修正' : '不採納'}${comment.edited ? '（改過 AI 的意見）' : ''}：${comment.citation}（${comment.resolved_by}，${localTime(comment.resolved_at)}）`),
      h('span', { class: 'comment-links' },
        h('button', { type: 'button', class: 'link-button', text: '展開', on: { click: toggleExpanded } }),
        editor.readOnly ? null : h('button', { type: 'button', class: 'link-button', text: '撤銷', on: { click: () => resolveComments([comment.id], null, '') } })));
      return card;
    }
    // 三個動作：✓ 已處理（收起這則）、✎ 改 AI 的意見、⋯ 更多（不採納〔一定要寫理由〕、看法規原文）
    const editing = editor.editing === comment.id;
    const actions = editor.readOnly || comment.resolution || editing ? null : h('span', { class: 'comment-actions' },
      h('button', { type: 'button', class: 'icon-button is-check', title: '已處理（打勾）', 'aria-label': '已處理，收起這則意見', text: '✓', on: { click: () => markFixed(comment) } }),
      h('button', { type: 'button', class: 'icon-button', title: '編輯 AI 的意見', 'aria-label': '編輯這則意見', text: '✎', on: { click: () => startEdit(comment) } }),
      cardMenu(comment, [
        ['不採納（要寫理由）', () => { editor.rejecting = comment.id; }],
        [expanded ? '收起法規原文' : '看法規原文與理由', () => { editor.expanded = editor.expanded || new Set(); if (expanded) editor.expanded.delete(comment.id); else editor.expanded.add(comment.id); }],
      ]));
    const suggestion = suggestionOf(comment);
    card.append(...[
      h('div', { class: 'comment-top' }, tag(kindOf(comment), comment.edited ? comment.edited.verdict : (comment.failed ? '判定失敗' : undefined)), h('span', { class: 'comment-cite', text: comment.citation }), actions),
      h('p', { class: 'comment-req', text: comment.requirement }),
      flag ? h('p', { class: 'comment-flag', text: flag }) : null,
      editing ? editBlock(comment)
        : (suggestion ? h('p', { class: 'comment-suggest' }, h('strong', { text: '建議：' }), suggestion) : null),
      editedLine,
      expanded ? h('div', { class: 'comment-more' },
        comment.edited ? h('p', { text: editLines(comment)[0] }) : null,
        comment.clause_quote ? h('p', { class: 'quote is-clause', text: comment.clause_quote }) : null,
        comment.reason ? h('p', { text: comment.reason }) : null,
        comment.web_url ? h('a', { href: comment.web_url, target: '_blank', rel: 'noopener noreferrer', text: '官方頁面' }) : null) : null,
      resolutionBlock(comment)].filter(Boolean));
    return card;
  }

  // ⋯ 更多：一顆真的按鈕打開一個小選單。鍵盤：Enter／空白鍵打開、上下鍵移動、Esc 關掉並回到按鈕
  function cardMenu(comment, items) {
    const editor = state.editor;
    const open = editor.menu === comment.id;
    const toggleId = `menu-toggle-${comment.id}`;
    const menuId = `menu-${comment.id}`;
    const focusLater = (selector) => setTimeout(() => { const node = document.querySelector(selector); if (node) node.focus(); }, 0);
    const setOpen = (value, focusTarget) => {
      editor.menu = value ? comment.id : null;
      renderComments();
      if (focusTarget) focusLater(focusTarget);
    };
    const toggle = h('button', {
      type: 'button', class: 'icon-button', id: toggleId, title: '更多', 'aria-label': '更多動作',
      'aria-haspopup': 'menu', 'aria-expanded': String(open), 'aria-controls': open ? menuId : null, text: '⋯',
      on: {
        click: () => setOpen(!open, open ? null : `#${menuId} [role="menuitem"]`),
        keydown: (event) => {
          if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
          event.preventDefault();
          setOpen(true, `#${menuId} [role="menuitem"]:${event.key === 'ArrowUp' ? 'last-child' : 'first-child'}`);
        },
      },
    });
    if (!open) return h('span', { class: 'card-menu' }, toggle);
    const menu = h('div', {
      class: 'card-menu-list', id: menuId, role: 'menu', 'aria-labelledby': toggleId,
      on: { keydown: (event) => {
        const entries = [...menu.querySelectorAll('[role="menuitem"]')];
        const at = entries.indexOf(document.activeElement);
        if (event.key === 'Escape') { event.preventDefault(); setOpen(false, `#${toggleId}`); }
        else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          entries[(at + (event.key === 'ArrowDown' ? 1 : entries.length - 1)) % entries.length].focus();
        } else if (event.key === 'Home' || event.key === 'End') {
          event.preventDefault();
          entries[event.key === 'Home' ? 0 : entries.length - 1].focus();
        } else if (event.key === 'Tab') {
          editor.menu = null;  // 用 Tab 離開選單就關掉
          setTimeout(renderComments, 0);
        }
      } },
    }, items.map(([label, action]) => h('button', {
      type: 'button', role: 'menuitem', tabindex: '-1', text: label,
      on: { click: () => { editor.menu = null; action(); renderComments(); } },
    })));
    return h('span', { class: 'card-menu' }, toggle, menu);
  }
  // 點選單外面的地方就關掉選單
  document.addEventListener('click', (event) => {
    if (!state.editor || !state.editor.menu || (event.target.closest && event.target.closest('.card-menu'))) return;
    state.editor.menu = null;
    renderComments();
  });

  // ✎ 編輯：審閱者改寫 AI 的建議（也可以換一個判定）。存的時候 AI 原本的意見留著，改完仍要打勾或不採納才算處理完
  function startEdit(comment) {
    const editor = state.editor;
    editor.editing = comment.id;
    editor.rejecting = null;
    editor.menu = null;
    renderComments();
    setTimeout(() => { const box = document.querySelector(`#comment-${comment.id} textarea`); if (box) box.focus(); }, 0);
  }

  function editBlock(comment) {
    const editor = state.editor;
    const currentVerdict = comment.edited ? comment.edited.verdict : aiVerdictOf(comment);
    const verdict = h('select', { 'aria-label': '判定' },
      [...new Set([currentVerdict, ...EDIT_VERDICTS])].map((label) => h('option', { value: label, text: label, selected: label === currentVerdict })));
    const note = h('textarea', { rows: '3', maxlength: '2000', 'aria-label': '修改 AI 的建議', placeholder: '一句講缺什麼，一句講怎麼補', text: suggestionOf(comment) || '' });
    const error = h('p', { class: 'comment-flag', role: 'alert', hidden: true });
    const cancel = () => {
      editor.editing = null;
      renderComments();
      setTimeout(() => { const card = $(`comment-${comment.id}`); const button = card && card.querySelector('[aria-label="編輯這則意見"]'); if (button) button.focus(); }, 0);
    };
    // 提醒出現後卡片變高，右邊的卡片要重新排，才不會疊在一起
    const fail = (message) => { error.hidden = false; error.textContent = message; scheduleLayout(); };
    const save = () => {
      const missing = reviewerMissing('改了 AI 的意見要記下是誰改的。');
      if (missing) return fail(missing);
      if (!note.value.trim()) return fail('建議不能空白；不同意這一則的話，請用「⋯」裡的不採納並寫理由。');
      return saveEdit(comment, note.value, verdict.value);
    };
    note.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') { event.preventDefault(); cancel(); }
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); save(); }
    });
    return h('div', { class: 'comment-edit' },
      h('label', { class: 'comment-edit-label' }, h('span', { text: '判定' }), verdict),
      h('label', { class: 'comment-edit-label' }, h('span', { text: '修改 AI 的建議' }), note),
      error,
      h('div', { class: 'button-row' },
        h('button', { type: 'button', class: 'button is-primary is-small', text: '儲存修改', on: { click: save } }),
        h('button', { type: 'button', class: 'button is-quiet is-small', text: '取消', on: { click: cancel } })));
  }

  async function saveEdit(comment, rawText, verdict) {
    const editor = state.editor;
    const text = String(rawText).trim();
    const before = comment.edited;
    if (before ? (text === before.text && verdict === before.verdict) : (text === (comment.suggestion || '').trim() && verdict === aiVerdictOf(comment))) {
      editor.editing = null;
      renderComments();
      return editorMessage('沒有改任何東西。');
    }
    comment.edited = {
      text, verdict, kind: verdict === '判定失敗' ? comment.kind : (VERDICT_KIND[verdict] || 'review'),
      by: reviewerName(), at: nowIso(),
      // AI 原本的意見：第一次改的時候記下，之後再改也不會蓋掉
      original_text: before ? before.original_text : (comment.suggestion || ''),
      original_verdict: before ? before.original_verdict : aiVerdictOf(comment),
    };
    logAction(`編輯意見：${comment.id}（${comment.citation}；判定「${comment.edited.original_verdict}」→「${verdict}」；建議改成「${text}」）`);
    editor.editing = null;
    try {
      await persistDoc();
    } catch (error) {
      editorMessage(storageMessage(error));
    }
    refreshMarks();
    renderComments();
    return undefined;
  }

  function resolutionBlock(comment) {
    const editor = state.editor;
    if (comment.resolution) {
      return h('div', null,
        h('p', { class: `comment-res${comment.resolution === 'rejected' ? ' is-rejected' : ''}`, text:
          `${comment.resolution === 'fixed' ? '✓ 已修正' : '不採納'}${comment.resolution_note ? `：${comment.resolution_note}` : ''}`
          + `（${comment.resolved_by}，${localTime(comment.resolved_at)}）` }),
        editor.readOnly ? null : h('button', { type: 'button', class: 'link-button', text: '撤銷', on: { click: () => resolveComments([comment.id], null, '') } }));
    }
    if (editor.readOnly || editor.rejecting !== comment.id) return null;
    const note = h('textarea', { rows: '2', 'aria-label': '不採納的理由', placeholder: '為什麼不採納？例如：本公司不生產無菌製劑' });
    const error = h('p', { class: 'comment-flag', role: 'alert', hidden: true });
    setTimeout(() => note.focus(), 0);
    return h('div', null, note, error, h('div', { class: 'button-row' },
      h('button', { type: 'button', class: 'button is-small', text: '確認不採納', on: { click: () => {
        if (!note.value.trim()) { error.hidden = false; error.textContent = '不採納要寫理由，稽核時才看得懂。'; scheduleLayout(); return undefined; }
        return resolveComments([comment.id], 'rejected', note.value);
      } } }),
      h('button', { type: 'button', class: 'button is-quiet is-small', text: '取消', on: { click: () => { editor.rejecting = null; renderComments(); } } })));
  }

  // 按「已修正」時，被指出的那一句如果還一字不差地在文件裡，先問一次：避免只按掉意見、沒有真的改。
  // 打勾之後這一則從右邊收起來（預設只顯示未處理的），焦點移到下一則還沒處理的意見。
  async function markFixed(comment) {
    const anchors = state.editor.word ? wordAnchors([comment]) : anchorComments(paperText($('doc-paper')), [comment]);
    const anchor = anchors.get(comment.id);
    if (anchor.state === 'anchored' && !window.confirm('被指出的那一句還在文件裡、一個字都沒改。確定要標成「已修正」嗎？')) return undefined;
    // 收在「整份文件的意見」裡、目前沒展開的卡片按不到，不算
    const cards = [...document.querySelectorAll('#comment-list .comment')]
      .filter((card) => !card.closest('details:not([open])')).map((card) => card.getAttribute('data-comment'));
    const open = new Set(state.editor.doc.comments.filter((item) => !item.resolution && item.id !== comment.id).map((item) => item.id));
    const after = cards.slice(cards.indexOf(comment.id) + 1).concat(cards.slice(0, cards.indexOf(comment.id)));
    const next = after.find((id) => open.has(id));
    await resolveComments([comment.id], 'fixed', '');
    if (!next) {
      const fold = document.querySelector('#comment-list .loose-comments > summary');  // 剩下的都收在整份文件的意見裡
      if (fold) fold.focus();
      return undefined;
    }
    activate(next, false);
    const button = document.querySelector(`#comment-${next} .icon-button.is-check`);
    if (button) button.focus();
    return undefined;
  }

  async function resolveComments(ids, resolution, note) {
    const editor = state.editor;
    const now = nowIso();
    const by = reviewerName();
    const text = String(note || '').trim();
    for (const comment of editor.doc.comments) {
      if (!ids.includes(comment.id)) continue;
      comment.resolution = resolution;
      comment.resolution_note = resolution ? text : '';
      comment.resolved_by = resolution ? by : '';
      comment.resolved_at = resolution ? now : '';
    }
    logAction(resolution
      ? `${RESOLUTION_LABEL[resolution]}：${ids.join('、')}${text ? `（${text}）` : ''}`
      : `撤銷處理：${ids.join('、')}`);
    editor.rejecting = null;
    editor.editing = null;
    editor.bulk = null;
    try {
      await persistDoc();
    } catch (error) {
      editorMessage(storageMessage(error));
    }
    refreshMarks();
    renderComments();
    updateSaveState();
  }

  // ── 編輯區 ──

  $('doc-paper').addEventListener('input', markEdited);
  $('doc-paper').addEventListener('paste', (event) => {
    if (!state.editor || state.editor.readOnly) return;
    event.preventDefault();  // 只貼純文字，不把別的網頁的格式帶進來
    const text = event.clipboardData ? event.clipboardData.getData('text/plain') : '';
    if (!state.editor.word) {
      document.execCommand('insertText', false, text);
      return;
    }
    // Word 的每一段各自可以改：貼上的多行字留在同一段裡，用換行分開
    text.split(/\r?\n/).forEach((part, index) => {
      if (index) document.execCommand('insertLineBreak');
      if (part) document.execCommand('insertText', false, part);
    });
  });
  // Word 的一段裡按 Enter 是換行（不拆成兩段），段落才對得回原檔
  $('doc-paper').addEventListener('keydown', (event) => {
    if (!state.editor || !state.editor.word || state.editor.readOnly || event.key !== 'Enter' || event.isComposing) return;
    event.preventDefault();
    document.execCommand('insertLineBreak');
  });
  // ── 工具列：復原／重做、段落樣式、清單（文件只存得下這幾種格式，Word 也組得回去） ──
  function markEdited() {
    if (!state.editor || state.editor.readOnly) return;
    state.editor.dirty = true;
    state.editor.message = '';
    updateSaveState();
    scheduleLayout();
  }
  for (const button of document.querySelectorAll('#doc-toolbar [data-command]')) {
    button.addEventListener('mousedown', (event) => event.preventDefault());  // 按工具列時，文件裡選取的範圍不要不見
    button.addEventListener('click', () => {
      if (!state.editor || state.editor.readOnly) return;
      $('doc-paper').focus();
      document.execCommand(button.getAttribute('data-command'), false, null);
      markEdited();
    });
  }
  $('block-style').addEventListener('change', () => {
    if (!state.editor || state.editor.readOnly) return;
    $('doc-paper').focus();
    if (state.editor.selection) {
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(state.editor.selection);
    }
    document.execCommand('formatBlock', false, $('block-style').value);
    markEdited();
  });
  // 游標移到哪一段，段落樣式的選單就顯示那一段是什麼
  document.addEventListener('selectionchange', () => {
    const selection = window.getSelection();
    if (!state.editor || !selection.rangeCount || !$('doc-paper').contains(selection.anchorNode)) return;
    state.editor.selection = selection.getRangeAt(0).cloneRange();
    let node = selection.anchorNode;
    while (node && node !== $('doc-paper') && !/^(P|H1|H2|H3|DIV|LI|TD|TH)$/.test(node.nodeName)) node = node.parentNode;
    const name = node && node.nodeName ? node.nodeName.toLowerCase() : 'p';
    $('block-style').value = ['h1', 'h2', 'h3'].includes(name) ? name : 'p';
  });
  $('doc-paper').addEventListener('click', (event) => {
    const mark = event.target.closest && event.target.closest('mark[data-comments]');
    if (!mark) return;
    const ids = (mark.getAttribute('data-comments') || '').split(' ');
    const byId = new Map(state.editor.doc.comments.map((comment) => [comment.id, comment]));
    const first = ids.find((id) => byId.get(id) && !byId.get(id).resolution) || ids[0];
    if (state.editor.filter === 'open' && byId.get(first) && byId.get(first).resolution) {
      state.editor.filter = 'all';
      renderComments();
    }
    activate(first, false);
  });
  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 's' && state.mainView === 'editor' && !$('view-editor').hidden) {
      event.preventDefault();
      saveDraft('草稿');
    }
  });
  window.addEventListener('beforeunload', (event) => {
    if (state.editor && state.editor.dirty) event.preventDefault();
  });

  async function saveDraft(note) {
    const editor = state.editor;
    if (!editor || editor.readOnly || editor.live) return null;
    const { text, edits, key } = currentContent();
    if (editor.word && !edits) {
      editorMessage('頁面上的段落和原本的 Word 對不起來，這次沒有儲存。請重新打開這份文件。');
      return null;
    }
    if (editor.word ? key === editor.savedEdits : (text === editor.savedText || text === editor.renderedText)) {
      editor.dirty = false;
      editorMessage(`沒有新的修改（系統版本 v${editor.versionNo}）`);
      return editor.versionNo;
    }
    try {
      const number = await addVersion(editor.doc, text, note, editor.word ? { docx_edits: edits } : null);
      Object.assign(editor, { text, savedText: text, versionNo: number, dirty: false });
      if (editor.word) Object.assign(editor, { edits, savedEdits: key });
      renderPaper();
      renderComments();
      editorMessage(`已儲存成 v${number}`);
      return number;
    } catch (error) {
      editorMessage(storageMessage(error));
      return null;
    }
  }

  // 離開編輯器（回首頁、看報告、到檔案空間）時，有改過就先自動存成一個版本，不會弄丟。
  function autosave() {
    if (state.editor && state.editor.dirty && !state.editor.readOnly) saveDraft('離開編輯器時自動儲存');
  }
  window.addEventListener('hashchange', autosave);
  document.querySelector('.brand').addEventListener('click', autosave);

  $('editor-save').addEventListener('click', () => saveDraft('草稿'));
  $('editor-report').addEventListener('click', () => {
    autosave();
    renderReport();
    goMain('report');
  });
  // 編輯器裡下載的是工作中的版本：Word 文件連同審查意見（寫成 Word 的註解）一起下載
  $('editor-download').addEventListener('click', async () => {
    const editor = state.editor;
    if (!editor.readOnly && openCount()) return;  // 還有沒處理的意見：不能下載
    if (editor.live) return;  // 比對還沒跑完
    const { text, edits } = editor.readOnly ? { text: editor.text, edits: editor.edits } : currentContent();
    const problem = await downloadDocument(editor.doc, text,
      versionFileName(editor.doc, editor.doc.revision_label, editor.versionNo, editor.dirty), true, editor.word ? edits : undefined);
    if (problem) editorMessage(problem);
  });

  $('doc-title').addEventListener('change', async () => {
    const editor = state.editor;
    const title = $('doc-title').value.trim();
    if (!title) { $('doc-title').value = editor.doc.title; return; }
    logAction(`改標題：${editor.doc.title} → ${title}`);
    editor.doc.title = title;
    try { await persistDoc(); editorMessage('標題已更新'); } catch (error) { editorMessage(storageMessage(error)); }
  });
  $('doc-rev').addEventListener('change', async () => {
    const editor = state.editor;
    const label = $('doc-rev').value.trim();
    logAction(`改文件版次：${editor.doc.revision_label || '（未填）'} → ${label || '（未填）'}`);
    editor.doc.revision_label = label;
    try { await persistDoc(); editorMessage('文件版次已更新'); } catch (error) { editorMessage(storageMessage(error)); }
  });
  $('doc-reviewer').addEventListener('change', async () => {
    state.reviewer = $('doc-reviewer').value.trim();
    if ($('reviewer-hint')) $('reviewer-hint').hidden = Boolean(state.reviewer);
    try { await fileSpace.write('meta', { key: 'reviewer', value: state.reviewer }); } catch (error) { editorMessage(storageMessage(error)); }
  });

  // ── 確認定稿 ──

  $('editor-finalize').addEventListener('click', async () => {
    const { doc } = state.editor;
    if (openCount() || state.editor.live) return;
    const fixed = doc.comments.filter((comment) => comment.resolution === 'fixed').length;
    const rejected = doc.comments.filter((comment) => comment.resolution === 'rejected').length;
    const edited = doc.comments.filter((comment) => comment.edited).length;
    $('finalize-summary').textContent = `${doc.comments.length} 則審查意見：已修正 ${fixed}、不採納 ${rejected}${edited ? `（其中 ${edited} 則改過 AI 的意見）` : ''}。`
      + `文件版次：${doc.revision_label || '（未填）'}；審閱者：${(state.reviewer || '').trim() || '（未填）'}。`;
    const select = clear($('finalize-folder'));
    for (const folder of (await fileSpace.all('folders')).sort(byName)) {
      select.append(h('option', { value: String(folder.id), text: folder.name }));
    }
    select.value = String(doc.folder_id);
    $('finalize-error').hidden = true;
    $('finalize-panel').hidden = false;
    $('finalize-panel').scrollIntoView({ block: 'nearest' });
    $('finalize-confirm').focus();
  });
  $('finalize-cancel').addEventListener('click', () => { $('finalize-panel').hidden = true; });

  // 確認：存成新的系統版本、歸檔到選的資料夾；選了「並下載」就接著下載乾淨的 Word（沒有註解）
  async function finalize(download) {
    const editor = state.editor;
    const error = (message) => { $('finalize-error').hidden = false; $('finalize-error').textContent = message; };
    const missing = reviewerMissing('定稿紀錄要寫明是誰確認的。');
    if (missing) return error(missing);
    if (openCount()) return error('還有沒處理的審查意見。');
    const { text, edits } = currentContent();
    if (editor.word && !edits) return error('頁面上的段落和原本的 Word 對不起來，沒辦法定稿。請重新打開這份文件。');
    try {
      const folderId = Number($('finalize-folder').value);
      if (folderId && folderId !== editor.doc.folder_id) {
        const [from, to] = await Promise.all([fileSpace.get('folders', editor.doc.folder_id), fileSpace.get('folders', folderId)]);
        logAction(`移到資料夾：${from ? from.name : '（已不存在）'} → ${to ? to.name : folderId}`);
        editor.doc.folder_id = folderId;
      }
      const number = await addVersion(editor.doc, text, '確認定稿', editor.word ? { docx_edits: edits } : null);
      editor.doc.status = 'finalized';
      editor.doc.finalized_at = nowIso();
      logAction(`確認定稿（系統版本 v${number}，文件版次 ${editor.doc.revision_label || '未填'}）`);
      await persistDoc();
      Object.assign(editor, { text, savedText: text, versionNo: number, dirty: false, readOnly: true });
      if (editor.word) Object.assign(editor, { edits, savedEdits: JSON.stringify(edits) });
    } catch (problem) {
      return error(storageMessage(problem));
    }
    await showArchived();
    if (download) {
      const { doc, versionNo } = editor;
      const problem = await downloadDocument(doc, text, versionFileName(doc, doc.revision_label, versionNo, false), false, editor.word ? edits : undefined);
      if (problem) $('archived-facts').after(h('p', { class: 'notice is-error', text: problem }));
    }
    return undefined;
  }
  $('finalize-confirm').addEventListener('click', () => finalize(false));
  $('finalize-download').addEventListener('click', () => finalize(true));

  // ════════════════════════════════════════════════════════════
  // 畫面 5：定稿完成、已歸檔
  // ════════════════════════════════════════════════════════════

  async function showArchived() {
    const { doc, versionNo } = state.editor;
    const folder = await fileSpace.get('folders', doc.folder_id);
    const fixed = doc.comments.filter((comment) => comment.resolution === 'fixed').length;
    const rejected = doc.comments.filter((comment) => comment.resolution === 'rejected').length;
    $('archived-title').textContent = `已定稿，歸檔到「${folder ? folder.name : DEFAULT_FOLDER}」`;
    clear($('archived-facts')).append(...[
      ['標題', doc.title], ['文件版次', doc.revision_label || '（未填）'], ['系統版本', `v${versionNo}（確認定稿）`],
      ['審閱者', reviewerName()], ['定稿時間', localTime(doc.finalized_at)],
      ['審查意見', `${doc.comments.length} 則：已修正 ${fixed}、不採納 ${rejected}`
        + `${doc.comments.some((comment) => comment.edited) ? `（其中 ${doc.comments.filter((comment) => comment.edited).length} 則改過 AI 的意見）` : ''}`],
    ].flatMap(([term, value]) => [h('dt', { text: term }), h('dd', { text: value })]));
    state.filesFolder = doc.folder_id;
    goMain('archived');
  }

  // 定稿後下載的是乾淨的定稿版本（沒有註解）；審查意見的處理經過在「審閱紀錄」裡
  $('archived-download').addEventListener('click', async () => {
    const { doc, text, versionNo, word, edits } = state.editor;
    const problem = await downloadDocument(doc, text, versionFileName(doc, doc.revision_label, versionNo, false), false, word ? edits : undefined);
    if (problem) $('archived-facts').after(h('p', { class: 'notice is-error', text: problem }));
  });
  $('archived-record').addEventListener('click', () => downloadRecord(state.editor.doc));
  $('archived-folder-link').addEventListener('click', () => { if (state.editor) state.filesFolder = state.editor.doc.folder_id; });
  $('archived-again').addEventListener('click', () => goMain('home'));

  // ── 下載 ──

  function safeName(text) {
    return String(text || '').replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_').trim() || '文件';
  }

  const isWord = (doc) => /\.docx$/i.test(doc.file_name);

  function mimeOf(doc) {
    return /\.txt$/i.test(doc.file_name) ? 'text/plain' : 'text/markdown';
  }

  function versionFileName(doc, revision, number, unsaved) {
    const extension = isWord(doc) ? '.docx' : (/\.txt$/i.test(doc.file_name) ? '.txt' : '.md');
    return `${safeName(doc.title)}${revision ? `_${safeName(revision)}` : ''}_v${number}${unsaved ? '_未儲存' : ''}${extension}`;
  }

  // 一則審查意見寫進 Word 註解的內容
  function commentNote(comment) {
    const lines = [`[${comment.citation}] ${comment.failed ? '判定失敗' : KIND_LABEL[comment.kind]}：${comment.requirement}`];
    if (comment.edited) lines.push(...editLines(comment));  // 改過的：AI 原意見、人工修改兩段都留
    else if (comment.suggestion) lines.push(`建議：${comment.suggestion}`);
    lines.push(comment.resolution
      ? `處理：${RESOLUTION_LABEL[comment.resolution]}${comment.resolution_note ? `（${comment.resolution_note}）` : ''}，${comment.resolved_by}，${localTime(comment.resolved_at)}`
      : '處理：未處理');
    return lines.join('\n');
  }

  // 下載文件的某一份內容。原本是 Word 的，請後端組回 Word（不存檔）；withComments 時審查意見寫成 Word 的註解。
  // 留著原檔的 Word（edits 是那一版改過的段落）：請後端把修改寫回原檔；寫不回去時改用照文字重新組的那一條路，並說一聲。
  // 其他格式照原本的副檔名下載純文字。回傳要給人看的一句話（出錯，或改用了重新組的那一條路），沒有的話回傳空字串。
  async function downloadDocument(doc, text, fileName, withComments, edits) {
    if (!isWord(doc)) {
      saveFile(fileName, text, mimeOf(doc));
      return '';
    }
    const comments = withComments
      ? doc.comments.map((comment) => ({ quote: comment.document_quote, text: commentNote(comment), author: comment.resolved_by || (comment.edited && comment.edited.by) || '法規比對' }))
      : [];
    const post = async (path, body) => {
      try {
        const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        if (response.ok) return { blob: await response.blob(), type: response.headers.get('Content-Type') };
        return { error: (await readJson(response)).error || `組成 Word 失敗（狀態 ${response.status}）。` };
      } catch (error) {
        return { error: offlineMessage(), offline: true };
      }
    };
    let note = '';
    if (doc.original_docx && edits !== undefined) {
      if (edits) {
        const open = state.editor && state.editor.doc.id === doc.id && state.editor.word && state.editor.word.ready;
        const written = await post('/api/word/annotate', {
          content_base64: toBase64(doc.original_docx), edits, comments, file_name: fileName,
          paragraph_count: open ? state.editor.word.count : undefined,
        });
        if (written.blob) {
          saveFile(fileName, written.blob, written.type || 'application/octet-stream');
          return '';
        }
        if (written.offline) return written.error;
        note = `沒辦法把修改寫回原本的 Word 檔（${written.error.replace(/[。.]$/, '')}），這次下載的是照文字重新組出來的版本。`;
      } else {
        note = '頁面上的段落和原本的 Word 對不起來，這次下載的是照文字重新組出來的版本。';
      }
    }
    const built = await post('/api/word/export', { text, comments, file_name: fileName });
    if (!built.blob) return built.error;
    saveFile(fileName, built.blob, built.type || 'application/octet-stream');
    return note;
  }

  // 審閱紀錄：每一則意見怎麼處理、誰、什麼時候，加上版本與操作紀錄。用 Markdown，給人看也給稽核留底。
  async function downloadRecord(doc) {
    const versions = await fileSpace.versionsOf(doc.id);
    const report = doc.report;
    const lines = [
      `# 審閱紀錄：${doc.title}`, '',
      `- 文件版次：${doc.revision_label || '（未填）'}`,
      `- 狀態：${STATUS_TEXT[doc.status]}${doc.finalized_at ? `（${localTime(doc.finalized_at)} 定稿）` : ''}`,
      `- 原始檔：${doc.file_name}`,
      `- 比對：對照 ${report.agencies.map((agency) => agency.authority).join('、')}；判定的大腦 ${report.brain.name}／${report.brain.model}`
        + `${report.brain.is_real ? '' : '（示範用，判定不是真的）'}；報告產生於 ${localTime(report.generated_at)}`,
      '- 這是輔助比對的結果，不是合規意見，必須由具資格的人審閱後才能採用。', '',
      `## 審查意見（${doc.comments.length}）`, '',
    ];
    doc.comments.forEach((comment, index) => {
      lines.push(`### ${index + 1}. 【${comment.failed ? '判定失敗' : KIND_LABEL[comment.kind]}】${comment.citation}：${comment.requirement}`, '');
      if (comment.document_quote) lines.push(`- 文件原句：「${comment.document_quote}」`);
      if (comment.clause_quote) lines.push(`- 法規原文：「${comment.clause_quote}」`);
      if (comment.reason) lines.push(`- 理由：${comment.reason}`);
      if (comment.edited) lines.push(...editLines(comment).map((line) => `- ${line}`));
      else if (comment.suggestion) lines.push(`- 建議：${comment.suggestion}`);
      lines.push(comment.resolution
        ? `- 處理：${RESOLUTION_LABEL[comment.resolution]}${comment.resolution_note ? `（${comment.resolution_note}）` : ''}，${comment.resolved_by}，${localTime(comment.resolved_at)}`
        : '- 處理：未處理', '');
    });
    lines.push('## 系統版本', '', '| 版本 | 文件版次 | 說明 | 建立者 | 時間 |', '| --- | --- | --- | --- | --- |');
    for (const version of versions) {
      lines.push(`| v${version.version_no} | ${version.revision_label || '—'} | ${version.note} | ${version.created_by} | ${localTime(version.created_at)} |`);
    }
    lines.push('', '## 操作紀錄', '');
    for (const entry of doc.log) lines.push(`- ${localTime(entry.at)}　${entry.by}　${entry.action}`);
    saveFile(`${safeName(doc.title)}_審閱紀錄.md`, `${lines.join('\n')}\n`, 'text/markdown');
  }

  // ════════════════════════════════════════════════════════════
  // 檔案空間的畫面
  // ════════════════════════════════════════════════════════════

  // 表格裡可以點一下就改的字（標題、文件版次）
  function inlineEdit(cell, value, placeholder, save) {
    const showValue = () => clear(cell).append(h('button', {
      type: 'button', class: 'link-button inline-edit', text: value || placeholder, title: '點一下修改', on: { click: edit },
    }));
    function edit() {
      const input = h('input', { type: 'text', value, maxlength: '200', 'aria-label': placeholder });
      clear(cell).append(input);
      input.focus();
      input.select();
      let finished = false;
      const finish = async (commit) => {
        if (finished) return;
        finished = true;
        if (commit && input.value.trim() !== value) await save(input.value.trim());
        else showValue();
      };
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') finish(true);
        if (event.key === 'Escape') finish(false);
      });
      input.addEventListener('blur', () => finish(true));
    }
    showValue();
  }

  async function updateDocument(id, change, action) {
    try {
      const doc = await fileSpace.get('documents', id);
      change(doc);
      doc.log.push({ at: nowIso(), by: reviewerName(), action });
      doc.updated_at = nowIso();
      await fileSpace.write('documents', doc);
    } catch (error) {
      $('files-problem').append(h('p', { class: 'notice is-error', text: storageMessage(error) }));
    }
    return renderFiles();
  }

  async function renderFiles() {
    const problem = clear($('files-problem'));
    if (!fileSpace.persistent()) {
      problem.append(h('p', { class: 'notice is-warning', text:
        '這個瀏覽器不讓網站儲存資料（可能是無痕模式）：檔案空間只在這一頁開著的期間有效，關掉就沒了。' }));
    }
    let folders;
    let docs;
    try {
      [folders, docs] = await Promise.all([fileSpace.all('folders'), fileSpace.all('documents')]);
    } catch (error) {
      problem.append(h('p', { class: 'notice is-error', text: storageMessage(error) }));
      return;
    }
    folders.sort(byName);
    renderSidebar();
    if (!folders.some((folder) => folder.id === state.filesFolder)) {
      // 還沒選過：打開最近有文件更新的那個資料夾，沒有文件就打開第一個
      const latest = [...docs].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
      state.filesFolder = latest ? latest.folder_id : (folders.length ? folders[0].id : null);
    }

    const nav = clear($('folder-list'));
    for (const folder of folders) {
      const count = docs.filter((doc) => doc.folder_id === folder.id).length;
      nav.append(h('button', {
        type: 'button', class: 'folder-item', 'aria-pressed': String(folder.id === state.filesFolder),
        on: { click: () => { state.filesFolder = folder.id; renderFiles(); } },
      }, h('span', { text: folder.name }), h('span', { class: 'folder-count', text: String(count) })));
    }
    const addRow = h('div', { class: 'folder-add' });
    const showAdd = () => clear(addRow).append(h('button', {
      type: 'button', class: 'link-button', text: '＋ 新增資料夾', on: { click: () => {
        const input = h('input', { type: 'text', maxlength: '60', placeholder: '資料夾名稱', 'aria-label': '新資料夾的名稱' });
        const error = h('p', { class: 'comment-flag', role: 'alert', hidden: true });
        const create = async () => {
          try {
            state.filesFolder = await createFolder(input.value);
            await renderFolderSelect();
            renderFiles();
          } catch (problemError) {
            error.hidden = false;
            error.textContent = problemError.message || String(problemError);
          }
        };
        input.addEventListener('keydown', (event) => {
          if (event.key === 'Enter') create();
          if (event.key === 'Escape') showAdd();
        });
        clear(addRow).append(input, error, h('div', { class: 'button-row' },
          h('button', { type: 'button', class: 'button is-primary is-small', text: '建立', on: { click: create } }),
          h('button', { type: 'button', class: 'button is-quiet is-small', text: '取消', on: { click: showAdd } })));
        input.focus();
      } },
    }));
    showAdd();
    nav.append(addRow);

    const box = clear($('doc-list'));
    const inFolder = docs.filter((doc) => doc.folder_id === state.filesFolder).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!inFolder.length) {
      box.append(h('p', { class: 'muted empty-line', text: '這個資料夾裡還沒有文件。回首頁選這個資料夾、丟一份文件進來，比對完就會出現在這裡。' }));
      return;
    }
    const rows = [];
    for (const doc of inFolder) {
      const open = doc.comments.filter((comment) => !comment.resolution).length;
      const titleCell = h('td', { class: 'title-cell' });
      inlineEdit(titleCell, doc.title, '文件標題', (title) => (title
        ? updateDocument(doc.id, (record) => { record.title = title; }, `改標題：${doc.title} → ${title}`)
        : renderFiles()));
      const revisionCell = h('td');
      if (doc.status === 'finalized') revisionCell.append(doc.revision_label || '—');
      else inlineEdit(revisionCell, doc.revision_label, '填文件版次', (label) => updateDocument(doc.id, (record) => { record.revision_label = label; },
        `改文件版次：${doc.revision_label || '（未填）'} → ${label || '（未填）'}`));
      const versionsRow = h('tr', { class: 'version-row', hidden: true }, h('td', { colspan: '7' }));
      rows.push(h('tr', null,
        titleCell, revisionCell,
        h('td', { text: `v${doc.version_count}` }),
        h('td', null, doc.status === 'finalized' ? tag('pass', '已定稿') : tag('partial', open ? `審閱中・剩 ${open} 則` : '審閱中・可定稿')),
        h('td', { text: localTime(doc.updated_at) }),
        h('td', null, h('span', { class: 'row-actions' },
          h('button', { type: 'button', class: 'button is-small', text: doc.status === 'finalized' ? '查看' : '繼續審閱', on: { click: () => openEditor(doc.id) } }),
          h('button', { type: 'button', class: 'button is-small', text: '版本紀錄', 'aria-expanded': 'false', on: { click: async (event) => {
            const opening = versionsRow.hidden;
            event.currentTarget.setAttribute('aria-expanded', String(opening));
            versionsRow.hidden = !opening;
            if (opening) await renderVersionList(doc, versionsRow.firstChild);
          } } })))),
        versionsRow);
    }
    box.append(h('div', { class: 'table-scroll', tabindex: '0' }, h('table', { class: 'doc-table' },
      h('thead', null, h('tr', null, ['標題', '文件版次', '系統版本', '狀態', '更新時間', ''].map((text) => h('th', { scope: 'col', text })))),
      h('tbody', null, rows))));
  }

  async function renderVersionList(doc, cell) {
    const versions = await fileSpace.versionsOf(doc.id);
    clear(cell).append(
      h('ul', { class: 'plain-list' }, [...versions].reverse().map((version) => h('li', { class: 'version-line' },
        h('span', { text: `v${version.version_no}　${version.revision_label || '—'}　${version.note}　${version.created_by}　${localTime(version.created_at)}` }),
        h('button', { type: 'button', class: 'link-button', text: '下載這一版', on: { click: async () => {
          const problem = await downloadDocument(doc, version.text, versionFileName(doc, version.revision_label, version.version_no, false), false, version.docx_edits);
          if (problem) $('files-problem').append(h('p', { class: 'notice is-error', text: problem }));
        } } })))),
      h('div', { class: 'button-row' },
        h('button', { type: 'button', class: 'button is-small', text: '下載審閱紀錄', on: { click: () => downloadRecord(doc) } })));
  }

  // ════════════════════════════════════════════════════════════
  // 啟動
  // ════════════════════════════════════════════════════════════

  // （線上示範）一打開就看瀏覽器裡有沒有存過設定；有的話先請後端檢查還能不能用。
  async function useBrowserSettings() {
    state.ownSettings = browserSettings.read();
    state.ownSettingsOk = false;
    if (!state.ownSettings) return;
    const check = await api('POST', '/api/settings/check', { settings: state.ownSettings });
    if (check.ok) {
      state.ownSettingsOk = check.data.using === 'browser';
      if (!state.ownSettingsOk) state.ownSettings = null;  // 和預設一模一樣：等於沒有
    } else if (check.status === 422) {
      $('page-problems').append(h('p', { class: 'notice is-warning', text:
        `你之前存在這台瀏覽器的設定現在用不了，所以這一次用的是網站的預設。原因：${check.data.error}` +
        ' 到「設定」重新儲存或按「恢復預設」，就不會再看到這個提醒。' }));
    }
  }

  async function start() {
    await openFileSpace();
    const ready = await loadConfig();
    if (ready && hosted()) await useBrowserSettings();
    route();
    if (ready && !hosted() && state.config.running) followExisting(state.config.running);
  }

  start();
})();
