// 法規比對頁面的前端程式。同一份程式用在兩個地方：自己電腦上的測試頁面（local），
// 和放到網路上的線上示範網站（hosted）。是哪一種由後端告訴它；兩邊不同的地方都標了「本機」或「線上示範」。
//
// 這個檔案只做畫面：它透過 /api/ 底下的介面向後端要資料、送出請求，自己不做任何比對或檢查。
// 所有顯示在畫面上的文字（包含報告裡的引述）都是用 textContent 放進去的，不會被當成 HTML 執行。
// 不使用任何外部的程式庫，也不載入任何外部網站的資源。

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
    let data;
    try {
      data = await response.json();
    } catch (error) {
      data = { error: `後端回了看不懂的內容（狀態 ${response.status}）。` };
    }
    return { ok: response.ok, status: response.status, data };
  }

  const state = {
    mode: document.body.dataset.mode || 'local',  // local：自己電腦上的測試頁面；hosted：公開的線上示範網站
    config: null,       // /api/config 的內容
    settings: null,     // 設定頁面要顯示的資料
    run: null,          // （本機）畫面上那一次比對的紀錄
    current: null,      // 畫面上那一份結果：報告、Markdown 文字、評分
    busy: false,        // 有比對正在跑
    estimate: null,     // 最近一次估算（要用真的模型時，確認要綁在這一份估算上）
    filter: 'all',      // 逐項結果的篩選
    stepTimes: {},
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

  const VERDICT_CLASS = { '符合': 'pass', '不符合': 'fail', '部分符合': 'partial', '文件未提及': 'silent', '不適用': 'na' };
  const VERDICTS = Object.keys(VERDICT_CLASS);
  const STEP_BY_BRAIN = new Set(['identify_agencies', 'judge']);
  const STATUS_TEXT = { started: '進行中', progress: '進行中', finished: '完成', failed: '失敗' };

  function localTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? String(iso || '') : date.toLocaleString('zh-TW', { hour12: false });
  }

  function checkedValue(name) {
    const input = document.querySelector(`input[name="${name}"]:checked`);
    return input ? input.value : null;
  }

  // ════════════════════════════════════════════════════════════
  // 分頁（測試／設定）
  // ════════════════════════════════════════════════════════════

  const tabs = [$('tab-test'), $('tab-settings')];

  function selectTab(tab, focus) {
    for (const other of tabs) {
      const selected = other === tab;
      other.setAttribute('aria-selected', String(selected));
      other.tabIndex = selected ? 0 : -1;
      $(other.getAttribute('aria-controls')).hidden = !selected;
    }
    if (focus) tab.focus();
    if (tab === $('tab-settings')) {
      if (!state.settings) loadSettings();
      history.replaceState(null, '', '#settings');
    } else {
      history.replaceState(null, '', '#test');
    }
  }

  // 網址後面是 #settings 或 #test 時切到那一頁（例如從別的地方點連結過來）
  window.addEventListener('hashchange', () => {
    const wanted = location.hash === '#settings' ? $('tab-settings') : (location.hash === '#test' ? $('tab-test') : null);
    if (wanted && wanted.getAttribute('aria-selected') !== 'true') selectTab(wanted, false);
  });

  for (const tab of tabs) {
    tab.addEventListener('click', () => selectTab(tab, false));
    tab.addEventListener('keydown', (event) => {
      const index = tabs.indexOf(tab);
      let next = null;
      if (event.key === 'ArrowRight') next = tabs[(index + 1) % tabs.length];
      else if (event.key === 'ArrowLeft') next = tabs[(index - 1 + tabs.length) % tabs.length];
      else if (event.key === 'Home') next = tabs[0];
      else if (event.key === 'End') next = tabs[tabs.length - 1];
      if (next) {
        event.preventDefault();
        selectTab(next, true);
      }
    });
  }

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
      problems.append(h('p', { class: 'notice is-error' }, config.settings_problem, hosted() ? ' 現在沒辦法比對。' : ' 在修好之前不能開始比對。'));
    }
    if (config.snapshot_problem) {
      problems.append(h('p', { class: 'notice is-error' }, `法規快照有問題，沒辦法比對：${config.snapshot_problem}`));
    }
    renderExamples(config);
    renderAgencyChoices(config);
    renderBrainChoice(config);
    if (!state.busy && !state.current && !state.run) renderSteps();
    if (hosted()) {
      $('settings-save').textContent = '儲存設定（存在這台瀏覽器）';
    } else {
      $('override-name').textContent = (config.settings && config.settings.override_file) || 'pipeline.local.toml';
      $('history-help').textContent = `報告存在這台電腦的 ${config.output_folder} 資料夾裡，點一筆就能重新打開。`;
      $('footer-text').textContent =
        `法規比對測試頁面（工具版本 ${config.version}）。這個頁面不載入任何外部網站的資源，離線也能用。`;
    }
    $('file-help').textContent =
      `只收 UTF-8 的 ${config.accepted_extensions.join(' 或 ')} 純文字檔。Word、PDF、Excel、圖片都還不支援。` +
      '檔案只在這一次比對中使用，不會另外存一份。';
    updateStartability();
    showSettingsInUse();
    return true;
  }

  // 用的不是預設的設定時，在「開始比對」旁邊提醒一句。
  function showSettingsInUse() {
    const config = state.config;
    const own = hosted() ? state.ownSettingsOk : Boolean(config && config.settings && config.settings.using === 'override');
    $('settings-in-use').hidden = !own;
    $('settings-in-use').textContent = own
      ? (hosted()
        ? '這一次會用你在這台瀏覽器調整過的設定（到「設定」可以查看或恢復預設）。'
        : '這一次會用你調整過的設定（到「設定」可以查看或恢復預設）。')
      : '';
  }

  function updateStartability() {
    const config = state.config;
    const blocked = !config || Boolean(config.settings_problem) || Boolean(config.snapshot_problem);
    $('start-button').disabled = blocked || state.busy;
    $('estimate-button').disabled = blocked || state.busy;
    $('estimate-button').hidden = checkedValue('brain') === 'anthropic';  // 選了真的模型時，主要按鈕本身就是「先看估算」
    $('start-button').textContent = state.busy
      ? '比對進行中…'
      : (checkedValue('brain') === 'anthropic' ? '先看估算（還不會呼叫模型）' : '開始比對');
  }

  function renderExamples(config) {
    const list = clear($('example-list'));
    const available = config.examples.filter((example) => example.available);
    if (!available.length) {
      list.append(h('p', { class: 'notice is-warning', text: hosted()
        ? '內建範例現在讀不到。請改用「上傳檔案」或「貼上文字」。'
        : '找不到內建範例（要在專案資料夾裡啟動測試頁面才有）。請改用「上傳檔案」或「貼上文字」。' }));
      $('example-preview').hidden = true;
      return;
    }
    available.forEach((example, index) => {
      list.append(h('label', { class: 'option' },
        h('input', { type: 'radio', name: 'example', value: example.id, checked: index === 0 }),
        h('span', null,
          h('strong', { text: example.title }),
          h('small', { text: example.description }),
          h('small', { text: `檔名：${example.file_name}` }))));
    });
  }

  $('example-list').addEventListener('change', () => {
    $('example-preview').open = false;
    $('example-preview-text').textContent = '（展開後載入）';
  });

  $('example-preview').addEventListener('toggle', async () => {
    if (!$('example-preview').open) return;
    const id = checkedValue('example');
    if (!id) return;
    $('example-preview-text').textContent = '載入中…';
    const result = await api('GET', `/api/examples/${encodeURIComponent(id)}`);
    $('example-preview-text').textContent = result.ok ? result.data.text : result.data.error;
  });

  function renderAgencyChoices(config) {
    const box = clear($('agency-choices'));
    for (const agency of config.agencies) {
      box.append(h('label', { class: 'pill' },
        h('input', { type: 'checkbox', name: 'agency', value: agency.code }),
        h('span', { text: agency.name })));
    }
  }

  function renderBrainChoice(config) {
    const real = config.brain.real;
    $('brain-fieldset').hidden = !real.available;
    if (!real.available) return;
    $('brain-real-model').textContent = real.model ? `（${real.model}）` : '';
    if (!real.packages_installed) {
      $('brain-real-radio').disabled = true;
      $('brain-real-note').textContent = '還不能用：缺少選用的相依套件。請先關掉測試頁面，執行 uv sync --extra agent 之後再啟動。';
    }
  }

  function updateBrainBanner() {
    const real = checkedValue('brain') === 'anthropic';
    const banner = $('brain-banner');
    banner.classList.toggle('is-fake', !real);
    banner.classList.toggle('is-real', real);
    if (real) {
      const model = (state.config && state.config.brain.real.model) || '';
      $('brain-banner-title').textContent = `這一次選的是真的模型${model ? `（${model}）` : ''}：會產生費用。`;
      $('brain-banner-text').textContent = '文件內容會送到模型供應商，請勿上傳真實機密文件。開始之前會先顯示估算，並請你勾選確認。';
    } else {
      $('brain-banner-title').textContent = '目前是假大腦，判定不是真的。';
      $('brain-banner-text').textContent =
        '假大腦只照固定的關鍵字規則作答，用來確認流程每一步都跑得通；不花錢、不連網路。它產生的報告不能當作任何合規判斷的依據。';
    }
    updateStartability();
  }

  // ════════════════════════════════════════════════════════════
  // 表單
  // ════════════════════════════════════════════════════════════

  function showDocumentSource() {
    const kind = checkedValue('document-kind');
    for (const name of ['example', 'file', 'text']) $(`document-${name}`).hidden = name !== kind;
  }

  function showAgencyChoices() {
    $('agency-choices').hidden = checkedValue('agency-mode') !== 'manual';
  }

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

  // 把表單上填的東西整理成要送給後端的資料。有缺的就顯示提示並回傳 null。
  async function collectRequest() {
    const kind = checkedValue('document-kind');
    let documentSpec;
    if (kind === 'example') {
      const id = checkedValue('example');
      if (!id) return formError('請先選一份內建範例，或改用「上傳檔案」「貼上文字」。'), null;
      documentSpec = { kind, id };
    } else if (kind === 'file') {
      const file = $('file-input').files[0];
      if (!file) return formError('還沒有選檔案。'), null;
      if (file.size > 2000000) return formError('這個檔案太大了。請先把文件拆成幾份分開比對。'), null;
      documentSpec = { kind, name: file.name, content_base64: toBase64(await file.arrayBuffer()) };
    } else {
      const text = $('text-input').value;
      if (!text.trim()) return formError('還沒有貼上文字。'), null;
      documentSpec = { kind, name: $('text-name').value.trim(), text };
    }
    let agencies = null;
    if (checkedValue('agency-mode') === 'manual') {
      agencies = [...document.querySelectorAll('input[name="agency"]:checked')].map((input) => input.value);
      if (!agencies.length) return formError('請至少勾選一個送審機構，或改回「自動判斷」。'), null;
    }
    return { document: documentSpec, agencies, note: $('note-input').value };
  }

  function setBusy(busy) {
    state.busy = busy;
    updateStartability();
  }

  function hideEstimate() {
    state.estimate = null;
    $('estimate-card').hidden = true;
    $('confirm-real').hidden = true;
    $('confirm-cost').checked = false;
    $('confirm-data').checked = false;
    $('confirm-start').disabled = true;
  }

  $('run-form').addEventListener('change', (event) => {
    if (event.target.name === 'document-kind') showDocumentSource();
    if (event.target.name === 'agency-mode') showAgencyChoices();
    if (event.target.name === 'brain') updateBrainBanner();
    if (event.target.id === 'file-input') {
      const file = event.target.files[0];
      $('file-chosen').textContent = file ? `已選：${file.name}（${file.size.toLocaleString()} 位元組）` : '';
    }
    formError('');
    hideEstimate();  // 表單一有更動，之前的估算就不算數了
  });
  $('run-form').addEventListener('input', () => { if (state.estimate) hideEstimate(); });

  $('run-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (state.busy) return;
    if (checkedValue('brain') === 'anthropic') {
      await showEstimate(true);
    } else {
      await startRun({ brain: 'fake' });
    }
  });

  $('estimate-button').addEventListener('click', () => showEstimate(checkedValue('brain') === 'anthropic'));

  // ════════════════════════════════════════════════════════════
  // 估算，以及用真的模型之前的確認
  // ════════════════════════════════════════════════════════════

  async function showEstimate(forRealRun) {
    formError('');
    const request = await collectRequest();
    if (!request) return;
    const result = await api('POST', '/api/estimate', withOwnSettings(request));
    if (!result.ok) return formError(result.data.error);
    const data = result.data;
    const plan = data.plan;
    state.estimate = { token: data.confirm_token, forRealRun };

    const body = clear($('estimate-body'));
    body.append(
      h('p', { text: `如果用真的模型（${data.model}，思考深度 ${data.effort}）比對「${data.document_name}」：` }),
      h('dl', { class: 'kv' },
        h('dt', { text: '比對的機構' }),
        h('dd', { text: plan.agencies.join('、') + (plan.agencies_assumed ? '（還沒指定，所以先假設設定裡的每個機構都比對）' : '') }),
        h('dt', { text: '要比對的條文' }), h('dd', { text: `${plan.clauses} 條` }),
        h('dt', { text: '會呼叫模型幾次' }),
        h('dd', { text: `${plan.model_calls} 次（每批 ${plan.clauses_per_batch} 條；同時最多 ${plan.concurrent_batches} 批，分 ${plan.waves} 輪）` }),
        h('dt', { text: '送給模型的文字量' }), h('dd', { text: `粗估約 ${plan.input_tokens_estimate.toLocaleString()} token` }),
        h('dt', { text: '模型回覆的文字量' }), h('dd', { text: `粗估約 ${plan.output_tokens_estimate.toLocaleString()} token（不含模型的思考）` })),
      h('p', { class: 'help', text: 'token 是模型計算字數的單位，費用是照 token 算的。這裡的 token 數是粗估，實際以模型供應商的計算為準。' }),
      h('details', { class: 'preview' }, h('summary', { text: '看每一批的明細' }), h('pre', { tabindex: '0', text: data.text })));

    $('confirm-real').hidden = !forRealRun;
    if (forRealRun) {
      $('confirm-data-warning').textContent = data.data_warning;
      $('confirm-cost-note').textContent = data.cost_warning;
    }
    $('estimate-card').hidden = false;
    $('estimate-title').focus();
  }

  function updateConfirmButton() {
    $('confirm-start').disabled = !($('confirm-cost').checked && $('confirm-data').checked) || state.busy;
  }
  $('confirm-cost').addEventListener('change', updateConfirmButton);
  $('confirm-data').addEventListener('change', updateConfirmButton);

  $('confirm-start').addEventListener('click', async () => {
    if (!state.estimate || !state.estimate.forRealRun) return;
    const token = state.estimate.token;
    await startRun({ brain: 'anthropic', confirm: { token, accept_cost: true, accept_data_leaves: true } });
  });

  // ════════════════════════════════════════════════════════════
  // 開始比對與即時進度
  // ════════════════════════════════════════════════════════════

  function renderSteps() {
    const list = clear($('step-list'));
    state.stepTimes = {};
    const steps = (state.config && state.config.steps) || [];
    steps.forEach((step, index) => {
      list.append(h('li', { class: 'step', id: `step-${step.code}` },
        h('span', { class: 'step-mark', 'aria-hidden': 'true', text: String(index + 1) }),
        h('span', { class: 'step-name' }, step.name,
          h('span', { class: 'step-who', text: STEP_BY_BRAIN.has(step.code) ? '由大腦判斷' : '由程式執行' })),
        h('span', { class: 'step-state', text: '還沒開始' }),
        h('span', { class: 'step-detail' }),
        h('progress', { max: '1', value: '0', hidden: true })));
    });
  }

  // 把一則進度事件（後端流程發出的 ProgressEvent，原樣送來）畫到畫面上。
  function applyEvent(event) {
    const item = $(`step-${event.step}`);
    if (!item) return;
    const mark = item.querySelector('.step-mark');
    const stateText = item.querySelector('.step-state');
    const detail = item.querySelector('.step-detail');
    const bar = item.querySelector('progress');
    const times = state.stepTimes[event.step] || (state.stepTimes[event.step] = {});

    item.classList.remove('is-started', 'is-finished', 'is-failed');
    if (event.status === 'started' || event.status === 'progress') {
      item.classList.add('is-started');
      if (event.status === 'started') times.started = event.at;
      stateText.textContent = STATUS_TEXT[event.status];
    } else if (event.status === 'finished') {
      item.classList.add('is-finished');
      mark.textContent = '✓';
      const seconds = times.started ? Math.round((new Date(event.at) - new Date(times.started)) / 1000) : null;
      stateText.textContent = '完成' + (seconds === null ? '' : (seconds < 1 ? '（不到 1 秒）' : `（${seconds} 秒）`));
    } else if (event.status === 'failed') {
      item.classList.add('is-failed');
      mark.textContent = '✕';
      stateText.textContent = '失敗';
    }

    if (event.total) {
      bar.hidden = false;
      bar.max = event.total;
      bar.value = event.current || 0;
      bar.setAttribute('aria-label', `${event.name}：第 ${event.current || 0}／${event.total}`);
    }
    const count = event.total && event.current !== null && event.current !== undefined && event.status !== 'finished'
      ? `第 ${event.current}／共 ${event.total} 條` : '';
    const text = [count, event.message].filter(Boolean).join('　');
    if (text || event.status !== 'progress') detail.textContent = text;

    const where = `第 ${event.index} 步「${event.name}」`;
    $('progress-summary').textContent = event.status === 'failed'
      ? `${where}失敗，流程停在這裡。`
      : `${where}${STATUS_TEXT[event.status]}${count ? `（${count}）` : ''}`;
  }

  function runError(message) {
    $('run-error').hidden = !message;
    $('run-error').textContent = message || '';
  }

  // （線上示範）訪客有自己的設定時，每一次請求都連同文件一起送出，由後端檢查。
  function withOwnSettings(request) {
    return hosted() && state.ownSettingsOk ? { ...request, settings: state.ownSettings } : request;
  }

  function beginProgress() {
    state.run = null;
    state.current = null;
    setBusy(true);
    renderSteps();
    runError('');
    $('result-card').hidden = true;
    $('progress-summary').textContent = '比對進行中…';
    $('progress-card').scrollIntoView({ block: 'nearest' });  // 窄螢幕上進度在表單下面，捲過去才看得到
    markCurrentHistory();
  }

  // 讀後端串流送回來的訊息：progress 是一則進度（畫到六個步驟上），done 是最後一則。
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
      if (event === 'progress') applyEvent(payload);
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
  async function startRun(extra) {
    formError('');
    const request = await collectRequest();
    if (!request) return;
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
      return formError(offlineMessage());
    }
    if (!response.ok) {
      let data;
      try {
        data = await response.json();
      } catch (error) {
        data = { error: `後端回了看不懂的內容（狀態 ${response.status}）。` };
      }
      setBusy(false);
      formError(data.error);
      if (data.running) followExisting(data.running);  // （本機）已經有一個在跑：接上去看它的進度
      return;
    }
    hideEstimate();
    beginProgress();
    showOutcome(await follow(response));
  }

  function showOutcome(done) {
    setBusy(false);
    if (!done) {
      $('progress-summary').textContent = '沒有收到結果。';
      runError('和後端的連線中途斷了，沒有收到結果。' + (hosted()
        ? '請再試一次。'
        : '比對可能還在這台電腦上繼續跑；跑完之後可以從「之前跑過的測試」打開。'));
    } else if (done.status !== 'finished') {
      state.run = done.run || null;
      $('progress-summary').textContent = done.run ? `「${done.run.document_name}」沒有跑完。` : '這一次比對沒有跑完。';
      runError(`無法完成比對：${done.error || '（沒有錯誤訊息）'} 這一次沒有產生報告。`);
    } else {
      state.run = done.run || null;
      showResult({
        report: done.report, markdown: done.markdown, hasMarkdown: typeof done.markdown === 'string',
        score: done.score, runId: done.run ? done.run.id : null,
      }, true);
    }
    if (!hosted()) loadHistory();
  }

  function showResult(current, focus) {
    state.current = current;
    state.filter = 'all';
    $('progress-summary').textContent =
      `「${current.report.document.name}」比對完成（${localTime(current.report.generated_at)}）。`;
    renderResult(current);
    if (focus) $('result-title').focus();
  }

  // （本機）接上一個已經在跑的比對：重新整理頁面之後，或按「開始」時發現已經有一個在跑。
  async function followExisting(runId) {
    beginProgress();
    let response;
    try {
      response = await fetch(`/api/runs/${runId}/events`);
    } catch (error) {
      setBusy(false);
      return runError(offlineMessage());
    }
    if (response.ok) await follow(response);
    setBusy(false);
    await openRun(runId, { replay: !response.ok, focus: true });
    loadHistory();
  }

  // （本機）從「之前跑過的測試」打開某一次比對：畫出六個步驟的結果，跑完的再把報告排出來。
  async function openRun(runId, options) {
    const result = await api('GET', `/api/runs/${runId}`);
    if (!result.ok) return runError(result.data.error);
    const run = result.data.run;
    state.run = run;
    state.current = null;
    if (options.replay) {
      renderSteps();
      run.events.forEach(applyEvent);
    }
    markCurrentHistory();
    runError('');
    $('result-card').hidden = true;
    if (run.status === 'running') return followExisting(run.id);
    if (run.status === 'failed') {
      $('progress-summary').textContent = `「${run.document_name}」沒有跑完。`;
      return runError(`無法完成比對：${run.error || '（沒有錯誤訊息）'} 這一次沒有產生報告。`);
    }
    const report = await api('GET', `/api/runs/${runId}/report.json`);
    if (!report.ok) return runError(report.data.error);
    return showResult({
      report: report.data, markdown: null, hasMarkdown: Boolean(run.result && run.result.has_markdown),
      score: run.result ? run.result.score : null, runId,
    }, options.focus);
  }

  // 下載：檔案是瀏覽器用手上的內容當場做出來的（線上示範網站的伺服器沒有存任何報告）。
  function saveFile(name, text, type) {
    const url = URL.createObjectURL(new Blob([text], { type }));
    const link = h('a', { href: url, download: name });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function download(kind) {
    const current = state.current;
    if (!current) return undefined;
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
    if (typeof current.markdown !== 'string') return runError('拿不到 Markdown 報告。請改下載 JSON。');
    return saveFile(`${stem}.compare-report.md`, current.markdown, 'text/markdown');
  }

  // ════════════════════════════════════════════════════════════
  // 比對結果與報告
  // ════════════════════════════════════════════════════════════

  function verdictBadge(verdict, count) {
    const kind = VERDICT_CLASS[verdict] || 'review';
    return h('span', { class: `verdict v-${kind}`, text: count === undefined ? verdict : `${verdict} ${count}` });
  }

  function versionText(entry) {
    let text = entry.version_date || '來源未提供';
    if (entry.version_is_record_baseline) {
      text += '（這是 eCFR 版本紀錄的起算版本，只代表有版本紀錄以來內容沒變，不代表當天有修訂）';
    }
    return text;
  }

  function section(title, ...children) {
    return h('section', { class: 'report-section' }, h('h3', { text: title }), children);
  }

  function renderResult(current) {
    const report = current.report;
    const body = clear($('result-body'));
    const summary = report.summary;
    $('result-title').textContent = `比對結果：${report.document.name}`;

    for (const warning of report.warnings) body.append(h('p', { class: 'notice is-warning', text: `⚠️ ${warning}` }));

    const changed = (report.settings.changes_from_default || []);
    body.append(h('dl', { class: 'kv' },
      h('dt', { text: '文件' }), h('dd', { text: `${report.document.name}（${report.document.characters.toLocaleString()} 個字元）` }),
      h('dt', { text: '送審機構' }),
      h('dd', { text: report.agencies.map((a) => `${a.authority}（${a.basis === 'user' ? '使用者指定' : '依文件判斷'}）`).join('、') }),
      h('dt', { text: '比對範圍' }),
      h('dd', { text: `共 ${summary.clauses} 條條文、${summary.findings} 筆判定` }),
      h('dt', { text: '判定的大腦' }),
      h('dd', { text: `${report.brain.name}（${report.brain.model}）` + (report.brain.is_real ? '' : '——示範用的假大腦，判定不是真的') }),
      h('dt', { text: '流程設定' }),
      h('dd', { text: changed.length ? `有 ${changed.length} 項和內建預設不同（列在「版本與設定」）` : '內建預設' }),
      h('dt', { text: '產生時間' }), h('dd', { text: localTime(report.generated_at) })));

    const tiles = h('div', { class: 'tiles' });
    for (const verdict of VERDICTS) {
      tiles.append(h('div', { class: `tile v-${VERDICT_CLASS[verdict]}` }, h('b', { text: String(summary.by_verdict[verdict]) }), h('span', { text: verdict })));
    }
    tiles.append(h('div', { class: 'tile v-review' }, h('b', { text: String(summary.quote_check_failed) }), h('span', { text: '引述核對未通過' })));
    tiles.append(h('div', { class: 'tile v-review' }, h('b', { text: String(summary.judgement_failed_clauses) }), h('span', { text: '判定失敗的條文' })));
    body.append(tiles);

    const downloads = h('div', { class: 'downloads' });
    if (current.hasMarkdown) {
      downloads.append(h('button', { type: 'button', class: 'button is-small', text: '下載報告（Markdown .md）',
        on: { click: () => download('md') } }));
    }
    downloads.append(h('button', { type: 'button', class: 'button is-small', text: '下載報告（JSON .json）',
      on: { click: () => download('json') } }));
    body.append(downloads);
    if (!current.hasMarkdown) {
      body.append(h('p', { class: 'help', text: '這一次沒有 Markdown 報告：設定裡把「另外寫一份 Markdown 報告」關掉了。' }));
    }

    if (current.score) body.append(renderScore(current.score));

    body.append(renderNeedsReview(report));
    body.append(section('逐項結果（一個要求一筆）', h('div', { id: 'clause-area' })));
    renderClauses(report);

    body.append(section('送審機構的判斷依據',
      h('ul', null, report.agencies.map((agency) => h('li', null,
        h('strong', { text: `${agency.authority}（${agency.name}）` }), '：',
        agency.basis === 'user'
          ? '由使用者指定，沒有經過 AI 判斷。'
          : [`文件原句「${agency.evidence_quote}」（已由程式確認這句話逐字出現在文件裡）。`, agency.reason]))),
      report.agency_explanation ? h('p', { text: report.agency_explanation }) : null));

    body.append(section('使用者的補充說明（原文照錄）',
      report.note.trim()
        ? [h('p', { class: 'help', text: '這段文字只當作判定時參考的背景資料，不會改變判定的規則，也不會讓任何條文被略過。' }),
           h('div', { class: 'note-box', text: report.note })]
        : h('p', { text: '沒有。' })));

    body.append(renderVersions(report, changed));
    body.append(section('這次比對的限制', h('ol', { class: 'limits' }, report.limitations.map((text) => h('li', { text })))));
    $('result-card').hidden = false;
  }

  function renderScore(score) {
    const totals = score.totals;
    const labels = score.labels || { results: {}, statuses: {} };
    const rows = score.rows.map((row) => h('tr', null,
      h('td', { text: String(row.number) }), h('td', { text: row.citation }), h('td', { text: row.expected }),
      h('td', { text: row.acceptable.join('、') || '—' }), h('td', { text: row.found_verdict || '—' }),
      h('td', { text: labels.results[row.result] || row.result })));
    return section('用對照表評分',
      h('p', { text: '這份文件是內建的範例，裡面刻意安排了符合與不符合之處。報告產生之後，程式拿對照表逐項比對；對照表不會給大腦看。' }),
      score.brain && !score.brain.is_real
        ? h('p', { class: 'notice is-warning', text: '這份報告是假大腦產生的，分數沒有意義，只能用來確認評分程式本身跑得通。' }) : null,
      h('p', null, h('strong', { text: `${totals.items} 項裡：正確 ${totals.correct}、可接受 ${totals.acceptable}、錯誤 ${totals.wrong}、` +
        `報告裡沒有對應的判定 ${totals.missing}、引述核對未通過 ${totals.unverified}` })),
      h('details', null, h('summary', { text: '看每一項的結果' }),
        h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
          h('thead', null, h('tr', null, ['#', '依據', '預期', '也可接受', '報告的判定', '結果'].map((text) => h('th', { scope: 'col', text })))),
          h('tbody', null, rows)))),
      h('details', null, h('summary', { text: '看評分表的檢查點' }),
        h('ul', null, score.checkpoints.map((c) => h('li', null,
          h('strong', { text: `${labels.statuses[c.status] || c.status}　${c.name}` }), `：${c.detail}`)))));
  }

  function renderNeedsReview(report) {
    const flagged = [];
    const failed = [];
    for (const entry of report.clauses) {
      if (entry.status === 'judgement_failed') failed.push(entry);
      for (const finding of entry.findings) if (!finding.quote_check.passed) flagged.push([entry, finding]);
    }
    if (!flagged.length && !failed.length) {
      return section('需要人工確認的項目', h('p', { text: '沒有。每一段引述都通過了程式的逐字核對，每一條條文也都有判定結果。' }));
    }
    const parts = [];
    if (flagged.length) {
      parts.push(h('p', { text: `有 ${flagged.length} 筆判定的引述，在條文原文或文件裡找不到逐字相同的文字。它們沒有被計入上面的統計，也沒有被拿掉；請對照原文確認之後再決定要不要採用。` }));
      parts.push(h('ul', null, flagged.map(([entry, finding]) => h('li', null,
        h('strong', { text: entry.citation }), `：${finding.requirement}（大腦給的判定：${finding.verdict}）`))));
    }
    if (failed.length) {
      parts.push(h('p', { text: `有 ${failed.length} 條條文判定失敗（大腦沒有交回合格的結果）。這些條文等於沒有比對，需要重跑或人工判讀。` }));
      parts.push(h('ul', null, failed.map((entry) => h('li', null,
        h('strong', { text: entry.citation }), `：${(entry.failure || []).join('；')}`))));
    }
    return section('需要人工確認的項目', parts, h('p', { class: 'help', text: '在「逐項結果」按「需人工確認」可以只看這些項目。' }));
  }

  function findingMatches(finding, filter) {
    if (filter === 'all') return true;
    if (filter === 'review') return !finding.quote_check.passed;
    return finding.quote_check.passed && finding.verdict === filter;
  }

  function renderClauses(report) {
    const area = clear($('clause-area'));
    const filters = h('div', { class: 'filters', role: 'group', 'aria-label': '篩選判定' });
    const options = [['all', '全部'], ...VERDICTS.map((verdict) => [verdict, verdict]), ['review', '需人工確認']];
    for (const [value, label] of options) {
      filters.append(h('button', {
        type: 'button', 'aria-pressed': String(state.filter === value), text: label,
        on: { click: () => { state.filter = value; renderClauses(report); } },
      }));
    }
    const list = h('div');
    area.append(filters, h('div', { class: 'actions' },
      h('button', { type: 'button', class: 'button is-small', text: '全部展開',
        on: { click: () => list.querySelectorAll('details').forEach((item) => { item.open = true; }) } }),
      h('button', { type: 'button', class: 'button is-small', text: '全部收合',
        on: { click: () => list.querySelectorAll('details').forEach((item) => { item.open = false; }) } })), list);

    const sourceNames = Object.fromEntries(report.snapshot.sources.map((source) => [source.source_id, source.name]));
    let currentSource = null;
    let shown = 0;
    for (const entry of report.clauses) {
      const failed = entry.status === 'judgement_failed';
      const findings = entry.findings.filter((finding) => findingMatches(finding, state.filter));
      if (!(findings.length || (failed && (state.filter === 'all' || state.filter === 'review')))) continue;
      shown += 1;
      if (entry.source_id !== currentSource) {
        currentSource = entry.source_id;
        list.append(h('h4', { class: 'field-label', text: sourceNames[currentSource] || currentSource }));
      }
      const counts = {};
      for (const finding of findings) {
        const key = finding.quote_check.passed ? finding.verdict : '需人工確認';
        counts[key] = (counts[key] || 0) + 1;
      }
      const badges = h('span', { class: 'clause-badges' },
        Object.entries(counts).map(([verdict, count]) => verdictBadge(verdict, count)),
        failed ? h('span', { class: 'verdict v-review', text: '判定失敗' }) : null);
      const details = h('details', { class: 'clause' },
        h('summary', null, h('span', { class: 'clause-title', text: `${entry.citation}　${entry.heading || ''}` }), badges),
        h('div', { class: 'clause-body' },
          h('p', { class: 'clause-meta' },
            `版本日期：${versionText(entry)}｜修訂沿革註記：${entry.amendment_history_note || '來源未附'}｜`,
            entry.web_url ? h('a', { href: entry.web_url, target: '_blank', rel: 'noopener noreferrer', text: '打開官方頁面（會連到外部網站）' }) : '沒有官方頁面連結'),
          failed ? h('p', { class: 'notice is-error', text: `判定失敗，需人工處理：${(entry.failure || []).join('；')}` }) : null,
          findings.map(renderFinding)));
      list.append(details);
    }
    if (!shown) list.append(h('p', { class: 'muted', text: '沒有符合這個篩選條件的項目。' }));
  }

  function renderFinding(finding) {
    const passed = finding.quote_check.passed;
    const kind = passed ? (VERDICT_CLASS[finding.verdict] || 'review') : 'review';
    return h('div', { class: `finding v-edge-${kind}` },
      h('div', { class: 'finding-head' },
        passed ? verdictBadge(finding.verdict) : h('span', { class: 'verdict v-review', text: '引述核對未通過，需人工確認' }),
        h('strong', { text: finding.requirement })),
      passed ? null : h('p', { class: 'help', text: `大腦給的判定是「${finding.verdict}」，但它引用的文字和原文對不起來，所以這一筆不算數。` }),
      h('div', { class: 'quote-label', text: '條文原文' }),
      h('div', { class: 'quote', text: finding.clause_quote || '—' }),
      h('div', { class: 'quote-label', text: '文件原文' }),
      h('div', { class: 'quote', text: finding.document_quote || '—（文件裡沒有對應的句子）' }),
      h('div', { class: 'quote-label', text: '理由' }),
      h('p', { text: finding.reason || '—' }),
      finding.suggestion ? [h('div', { class: 'quote-label', text: '修改建議' }), h('p', { text: finding.suggestion })] : null);
  }

  function renderVersions(report, changed) {
    const snapshot = report.snapshot;
    const rows = snapshot.sources.map((source) => h('tr', null,
      h('td', { text: source.name }), h('td', { text: source.scopes.join('、') }), h('td', { text: String(source.clauses) }),
      h('td', { text: source.last_successful_check_at ? localTime(source.last_successful_check_at) : '—' }),
      h('td', { text: (source.days_since_success === null ? '從未成功' : `${source.days_since_success} 天`) + (source.stale ? '　⚠️ 已超過門檻' : '') })));
    return section('這次比對用的版本與設定',
      h('dl', { class: 'kv' },
        h('dt', { text: '大腦與模型' }), h('dd', { text: `${report.brain.name}／${report.brain.model}` }),
        h('dt', { text: '提示詞版本' }), h('dd', { text: report.brain.prompt_version }),
        h('dt', { text: '流程設定' }), h('dd', null, `版本 ${report.settings.config_version}（${report.settings.origin}）`),
        h('dt', { text: '設定的指紋' }), h('dd', null, h('code', { text: report.settings.fingerprint })),
        h('dt', { text: '分批方式' }), h('dd', { text: `每批 ${report.settings.clauses_per_batch} 條，同時最多 ${report.settings.concurrent_batches} 批` }),
        h('dt', { text: '法規快照的指紋' }), h('dd', null, h('code', { text: snapshot.fingerprint })),
        h('dt', { text: '文件的指紋' }), h('dd', null, h('code', { text: report.document.sha256 })),
        h('dt', { text: '流程外殼' }), h('dd', { text: report.engine }),
        h('dt', { text: '工具版本' }), h('dd', { text: report.tool_version })),
      changed.length
        ? [h('p', null, h('strong', { text: `和內建預設不同的設定（${changed.length} 項）：` })), changesTable(changed, '這次用的')]
        : h('p', { text: '流程設定和內建預設相同。' }),
      h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
        h('thead', null, h('tr', null, ['法源', '比對範圍', '條數', '最近一次成功向官方確認', '距今'].map((text) => h('th', { scope: 'col', text })))),
        h('tbody', null, rows))),
      h('p', { class: 'help', text: `引述的核對方式：${report.quote_comparison}` }));
  }

  function changesTable(changes, valueTitle) {
    return h('div', { class: 'table-scroll', tabindex: '0' }, h('table', null,
      h('thead', null, h('tr', null, ['項目', '內建預設', valueTitle].map((text) => h('th', { scope: 'col', text })))),
      h('tbody', null, changes.map((change) => h('tr', null,
        h('td', { text: change.item }), h('td', { text: change.default }), h('td', { text: change.value }))))));
  }

  // ════════════════════════════════════════════════════════════
  // 之前跑過的測試
  // ════════════════════════════════════════════════════════════

  async function loadHistory() {
    const result = await api('GET', '/api/runs');
    const box = clear($('history-list'));
    if (!result.ok) return box.append(h('p', { class: 'notice is-error', text: result.data.error }));
    const runs = result.data.runs;
    if (!runs.length) return box.append(h('p', { class: 'muted', text: '還沒有。跑過的測試會列在這裡。' }));
    box.append(h('ul', { class: 'history' }, runs.map((run) => {
      const tags = [];
      if (run.status === 'running') tags.push(h('span', { class: 'tag', text: '進行中' }));
      if (run.status === 'failed') tags.push(h('span', { class: 'tag is-bad', text: '沒有跑完' }));
      tags.push(h('span', { class: `tag${run.brain.is_real ? ' is-bad' : ''}`, text: run.brain.is_real ? `真的模型 ${run.brain.model}` : '假大腦' }));
      if (run.settings.changes_from_default.length) tags.push(h('span', { class: 'tag is-warn', text: '設定不是預設' }));
      let counts = '';
      if (run.result) {
        const by = run.result.summary.by_verdict;
        counts = `符合 ${by['符合']}・不符合 ${by['不符合']}・部分符合 ${by['部分符合']}・未提及 ${by['文件未提及']}・不適用 ${by['不適用']}`;
        const review = run.result.summary.quote_check_failed + run.result.summary.judgement_failed_clauses;
        if (review) tags.push(h('span', { class: 'tag is-review', text: `需人工確認 ${review}` }));
        if (run.result.score) tags.push(h('span', { class: 'tag', text: `評分 ${run.result.score.totals.score}/${run.result.score.totals.items}` }));
      }
      return h('li', null, h('button', {
        type: 'button', 'data-run': run.id, on: { click: () => openRun(run.id, { replay: true, focus: true }) },
      },
        h('span', { class: 'history-name', text: run.document_name }),
        h('span', { class: 'history-meta', text: `${localTime(run.started_at)}${counts ? `　${counts}` : ''}` }),
        h('span', { class: 'history-meta' }, tags)));
    })));
    markCurrentHistory();
  }

  function markCurrentHistory() {
    for (const button of document.querySelectorAll('.history button')) {
      if (state.run && button.dataset.run === state.run.id) button.setAttribute('aria-current', 'true');
      else button.removeAttribute('aria-current');
    }
  }

  // ════════════════════════════════════════════════════════════
  // 設定（後台）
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
    showSettingsInUse();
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
        ? `你存在這台瀏覽器的設定現在用不了，所以用的是網站的預設。原因：${data.problem} 下面顯示的是網站預設的值：按「儲存設定」會用畫面上的值取代它，按「恢復預設」會清掉它。`
        : `${data.problem} 下面顯示的是內建預設的值：按「儲存設定」會用畫面上的值蓋掉有問題的檔案，按「恢復預設」會刪掉它。`;
    } else if (data.using === 'browser') {
      status.classList.add('is-info');
      status.textContent = `目前使用：你在這台瀏覽器調整過的設定。有 ${data.changes.length} 項和網站的預設不同；只影響你自己的比對，報告裡會標明這一點。`;
      changes.append(changesTable(data.changes, '你的設定'));
    } else if (data.using === 'override') {
      status.classList.add('is-info');
      status.textContent = `目前使用：自訂設定（版本 ${data.config_version}）。有 ${data.changes.length} 項和內建預設不同，用它跑出來的報告會標明這一點。`;
      changes.append(changesTable(data.changes, '目前的設定'));
    } else {
      status.classList.add('is-ok');
      status.textContent = hosted()
        ? `目前使用：網站的預設（版本 ${data.config_version}）。`
        : `目前使用：內建預設（版本 ${data.config_version}）。`;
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
      const card = h('div', { class: 'card' }, h('h2', { text: group.title }), group.intro ? h('p', { text: group.intro }) : null);
      if (group.id === 'scope') renderScopeGroup(card, data);
      else if (group.id === 'locked') renderLockedGroup(card, data);
      else for (const field of data.fields.filter((item) => item.group === group.id)) card.append(renderField(field, data));
      root.append(card);
    }
    markChangedSettings();
  }

  function renderField(field, data) {
    const id = `setting-${field.section}-${field.key}`;
    const value = data.values[field.section][field.key];
    const fallback = data.defaults[field.section][field.key];
    const common = { id, 'data-section': field.section, 'data-key': field.key, 'data-kind': field.kind, 'aria-describedby': `${id}-help` };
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
        h('span', { class: 'tag is-warn', 'data-changed-for': id, hidden: true, text: '和預設不同' }),
        h('span', { class: 'setting-default', text: `內建預設：${showValue(fallback)}` })),
      h('div', { class: 'setting-control' }, control,
        h('p', { class: 'help', id: `${id}-help`, text: `${field.help}${range}` })));
  }

  function renderScopeGroup(card, data) {
    for (const agency of data.agencies) {
      card.append(h('h3', { text: `${agency.code}　${agency.name}` }));
      const current = (data.values.agencies[agency.code] || { sources: [] }).sources;
      const fallback = (data.defaults.agencies[agency.code] || { sources: [] }).sources;
      for (const source of agency.sources) {
        const chosen = current.find((item) => item.source_id === source.source_id);
        const scopes = chosen ? chosen.scopes : [];
        const defaults = (fallback.find((item) => item.source_id === source.source_id) || { scopes: [] }).scopes;
        const box = h('div', { class: 'scope-source', 'data-agency': agency.code, 'data-agency-name': agency.name, 'data-source': source.source_id });
        const total = source.options.reduce((sum, option) => sum + option.clauses, 0);
        box.dataset.defaultScopes = JSON.stringify(defaults);
        box.append(
          h('h4', null, source.name, ' ', h('span', { class: 'tag is-warn', 'data-role': 'changed', hidden: true, text: '和預設不同' })),
          h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'include', checked: Boolean(chosen) }),
            h('span', null, h('strong', { text: `選到 ${agency.code} 時，要比對這部法規` }))),
          h('p', { class: 'help', text: `內建預設：${defaults.length ? defaults.join('、') : '不比對'}` }));
        const options = h('div', { class: 'scope-options' });
        if (source.whole_law_allowed) {
          options.append(h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'scope', value: '*', checked: scopes.includes('*') }),
            h('span', null, '整部法規 ', h('small', { text: `（共 ${total} 條）` }))));
        }
        const known = new Set(source.options.map((option) => option.scope));
        for (const option of source.options) {
          options.append(h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'scope', value: option.scope, checked: scopes.includes(option.scope) }),
            h('span', null, option.label, ' ', h('small', { text: `（${option.clauses} 條）` }))));
        }
        for (const scope of scopes.filter((item) => item !== '*' && !known.has(item))) {
          options.append(h('label', { class: 'check' },
            h('input', { type: 'checkbox', 'data-role': 'scope', value: scope, checked: true }),
            h('span', null, scope, ' ', h('small', { text: '（設定檔裡自己寫的範圍，不在上面的清單裡）' }))));
        }
        if (!source.options.length) {
          options.append(h('p', { class: 'notice is-warning', text: '法規快照裡沒有這部法規的資料，所以列不出可以勾選的範圍。' }));
        }
        box.append(options);
        card.append(box);
        syncScopeBox(box);
      }
    }
  }

  // 沒有勾「要比對這部法規」時，底下的範圍不能勾；勾了「整部法規」時，其他範圍不用再勾。
  function syncScopeBox(box) {
    const include = box.querySelector('[data-role="include"]').checked;
    const whole = box.querySelector('[data-role="scope"][value="*"]');
    for (const input of box.querySelectorAll('[data-role="scope"]')) {
      input.disabled = !include || (whole && whole.checked && input !== whole);
    }
  }

  function renderLockedGroup(card, data) {
    for (const item of data.locked) {
      card.append(h('div', { class: 'locked-item' },
        h('span', { class: 'lock-mark', text: '鎖住・一定執行' }),
        h('div', null, h('strong', { text: item.label }), h('p', { class: 'help', text: `為什麼不能關：${item.why}。` }))));
    }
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

  function scopesOf(box) {
    if (!box.querySelector('[data-role="include"]').checked) return null;  // 不比對這部法規
    const whole = box.querySelector('[data-role="scope"][value="*"]');
    if (whole && whole.checked) return ['*'];
    return [...box.querySelectorAll('[data-role="scope"]:checked')].map((input) => input.value);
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
      const tag = document.querySelector(`[data-changed-for="${input.id}"]`);
      if (tag) tag.hidden = value === fallback;
    }
  }

  $('settings-form').addEventListener('change', (event) => {
    const box = event.target.closest('.scope-source');
    if (box) syncScopeBox(box);
    markChangedSettings();
    settingsMessage('', '');
  });
  $('settings-form').addEventListener('input', markChangedSettings);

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
    showSettingsInUse();
    if (!changed) {
      return settingsMessage('ok', '畫面上的設定和網站的預設完全相同，所以沒有另外儲存；目前使用的是網站的預設。');
    }
    return settingsMessage(stored ? 'ok' : 'warning', stored
      ? '已經存在這台瀏覽器裡。下一次比對開始就會用這份設定；只影響你自己，報告裡會標明它和預設不同。'
      : '這個瀏覽器不讓網站儲存資料（可能是無痕模式），所以這份設定只在這一頁開著的期間有效；重新整理之後會回到網站的預設。');
  }

  async function resetInBrowser() {
    const had = Boolean(state.ownSettings);
    browserSettings.clear();
    state.ownSettings = null;
    state.ownSettingsOk = false;
    await loadSettings();
    settingsMessage('ok', had ? '已經清掉這台瀏覽器裡的設定，回到網站的預設。' : '本來就是網站的預設，沒有東西需要恢復。');
  }

  $('settings-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (hosted()) return saveInBrowser(collectSettings());
    const result = await api('PUT', '/api/settings', { settings: collectSettings() });
    if (!result.ok) return settingsMessage('error', result.data.error);
    await Promise.all([loadSettings(), loadConfig()]);
    settingsMessage('ok', result.data.using === 'override'
      ? '已經儲存。下一次比對開始就會用這份設定，報告裡會標明它和內建預設不同。'
      : '畫面上的設定和內建預設完全相同，所以沒有另外存檔；目前使用的是內建預設。');
  });

  $('settings-reset').addEventListener('click', () => {
    const box = clear($('settings-message'));
    box.append(h('div', { class: 'notice is-warning' },
      h('p', { text: hosted()
        ? '確定要恢復預設嗎？存在這台瀏覽器裡的設定會被清掉。'
        : '確定要恢復預設嗎？你在這台電腦上改過的設定會被刪掉（已經產生的報告不受影響）。' }),
      h('div', { class: 'actions' },
        h('button', { type: 'button', class: 'button is-danger', id: 'settings-reset-confirm', text: '確定恢復預設', on: { click: async () => {
          if (hosted()) return resetInBrowser();
          const result = await api('DELETE', '/api/settings');
          if (!result.ok) return settingsMessage('error', result.data.error);
          await Promise.all([loadSettings(), loadConfig()]);
          settingsMessage('ok', result.data.had_override ? '已經恢復成內建預設。' : '本來就是內建預設，沒有東西需要恢復。');
        } } }),
        h('button', { type: 'button', class: 'button', text: '取消', on: { click: () => settingsMessage('', '') } }))));
    $('settings-reset-confirm').focus();
  });

  $('settings-undo').addEventListener('click', () => {
    if (state.settings) renderSettings(state.settings);
    settingsMessage('info', '已經放棄還沒儲存的修改，畫面回到目前生效的設定。');
  });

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
    showSettingsInUse();
  }

  async function start() {
    showDocumentSource();
    showAgencyChoices();
    const ready = await loadConfig();
    if (!ready) return;
    if (hosted()) {
      await useBrowserSettings();
    } else {
      await loadHistory();
      if (state.config.running) followExisting(state.config.running);
    }
    if (location.hash === '#settings') selectTab($('tab-settings'), false);
  }

  start();
})();
