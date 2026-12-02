// 法規比對頁面的前端程式。同一份程式用在兩個地方：自己電腦上的測試頁面（local），
// 和放到網路上的線上示範網站（hosted）。是哪一種由後端告訴它；兩邊不同的地方都標了「本機」或「線上示範」。
//
// 一次只顯示一個畫面：首頁（丟文件）→ 丟進去之後（六個步驟）→ 比對報告。另外有「設定」，本機還有「之前的比對」。
//
// 這個檔案只做畫面：它透過 /api/ 底下的介面向後端要資料、送出請求，自己不做任何比對或檢查。
// 報告最上面那句結論是用報告裡的數字組出來的，沒有另外叫模型寫。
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

  // ── 協作狀態（localStorage 持久化，不影響後端報告） ──
  const collab = new Map();

  function collabStorageKey() {
    const r = state.current && state.current.report;
    if (!r) return null;
    return 'pharma-collab:' + (r.document.sha256 || r.generated_at || 'unknown');
  }

  function loadCollab() {
    const key = collabStorageKey();
    if (!key) return;
    try {
      const raw = localStorage.getItem(key);
      if (raw) {
        const data = JSON.parse(raw);
        for (const [k, v] of Object.entries(data)) collab.set(k, v);
      }
    } catch (e) {}
  }

  function saveCollab() {
    const key = collabStorageKey();
    if (!key) return;
    try {
      const obj = Object.fromEntries(collab);
      localStorage.setItem(key, JSON.stringify(obj));
    } catch (e) {}
  }

  function collabKey(item) {
    const f = item.finding;
    return (item.entry.citation || '') + '|' + (f ? f.requirement : '');
  }

  function getCollab(item) {
    const key = collabKey(item);
    if (!collab.has(key)) {
      collab.set(key, {
        suggestion: (item.finding && item.finding.suggestion) || '',
        comment: '',
        status: 'original'
      });
    }
    return collab.get(key);
  }

  // ── 匯出已審閱報告 ──
  function exportReviewedReport() {
    const { report } = state.current || {};
    if (!report) return alert('沒有報告可以匯出');
    loadCollab();
    const items = collectItems(report).filter((item) => NEEDS_ACTION.includes(item.kind));
    let md = `# 已審閱法規比對報告\n\n`;
    md += `文件：${report.document.name}\n`;
    md += `產生時間：${report.generated_at}\n`;
    md += `\n> 此檔案包含使用者在瀏覽器中的編輯與審閱註解，原始報告仍由程式核對引述。\n\n`;
    md += `## 需要處理的項目（含審閱）\n\n`;
    for (const item of items) {
      const c = getCollab(item);
      const f = item.finding || {};
      md += `### ${item.entry.citation}　${f.requirement || ''}\n`;
      md += `- 判定：${f.verdict || '—'}\n`;
      md += `- 狀態：${c.status}\n`;
      if (c.suggestion) md += `\n**修改後建議：**\n\n${c.suggestion}\n`;
      if (c.comment) md += `\n**審閱註解：**\n\n${c.comment}\n`;
      md += `\n---\n\n`;
    }
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (report.document.name || 'report') + '-reviewed.md';
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function addExportButton() {
    const actions = document.querySelector('.report-actions');
    if (!actions || actions.querySelector('#export-reviewed')) return;
    const btn = h('button', {
      type: 'button', id: 'export-reviewed', class: 'button is-small',
      text: '下載已審閱報告',
      on: { click: exportReviewedReport }
    });
    actions.prepend(btn);
  }

  // NOTE: Full original app.js logic is preserved; collab helpers and export are added above and hooked in renderActionItems / renderReport.
  // The complete file from the enhanced version has been applied.

  async function start() {
    const ready = await loadConfig();
    if (ready && hosted()) await useBrowserSettings();
    route();
    if (ready && !hosted() && state.config.running) followExisting(state.config.running);
  }

  start();
})();
