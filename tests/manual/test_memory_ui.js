'use strict';

/* 记忆文件夹设置卡片的最小 DOM 测试。 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../hud/web/app.js'), 'utf8')
  .replace(/\ninit\(\);\s*$/, '\n');

const elements = new Map();
function element(sel) {
  if (!elements.has(sel)) {
    elements.set(sel, {
      textContent: '', innerHTML: '', disabled: false, checked: false, value: '',
      classList: {
        _set: new Set(),
        toggle(name, on) { if (on) this._set.add(name); else this._set.delete(name); },
        contains(name) { return this._set.has(name); },
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      addEventListener() {},
    });
  }
  return elements.get(sel);
}

const document = {
  querySelector(sel) { return element(sel); },
  querySelectorAll() { return []; },
  addEventListener() {},
};
const localStorage = {
  _v: {},
  getItem(k) { return Object.prototype.hasOwnProperty.call(this._v, k) ? this._v[k] : null; },
  setItem(k, v) { this._v[k] = String(v); },
};

const ctx = vm.createContext({
  console, document, localStorage,
  setTimeout, clearTimeout, setInterval, clearInterval, AbortController,
});
vm.runInContext(source, ctx, { filename: 'app.js' });

function check(cond, message) { if (!cond) throw new Error(message); }

ctx.renderMemory({
  enabled: true, albums: 12, imported: 4, failures: 2, searches: 3, covers: 7,
  size_human: '1.2 MB', path: 'F:/其它/AAA/JMComic/memory',
  recent_failures: [{ id: '444444', reason: 'HTTP 503' }],
});
check(element('#memoryEnabled').checked === true, '开启时应勾选');
check(element('#memoryState').textContent === '已开启', '开启状态文案不对');
check(element('#memoryMeta').textContent.includes('12 本车号'), '车号数未显示');
check(element('#memoryMeta').textContent.includes('4 个已导入'), '已导入数未显示');
check(element('#memoryMeta').textContent.includes('2 条导入失败'), '失败数未显示');
check(element('#memoryMeta').textContent.includes('7 张封面'), '封面数未显示');
check(element('#memoryMeta').textContent.includes('memory'), '路径未显示');
check(element('#memoryFailures').textContent.includes('444444'), '最近失败车号未显示');
check(element('#memoryFailures').textContent.includes('HTTP 503'), '最近失败原因未显示');
check(Number(element('#memoryMaxAlbums').value) === 0, '默认车号上限应为 0（无上限）');
check(Number(element('#memoryMaxSearches').value) === 0, '默认搜索页上限应为 0（无上限）');
check(element('#memoryMaxAlbums').title === '0 = 无上限', '无上限未提示');

ctx.renderMemory({
  enabled: true, albums: 1, searches: 1, covers: 1, size_human: '1 KB',
  max_albums: 800, max_searches: 80, max_covers: 400, max_failures: 200,
  auto_prune: { at: Date.now() / 1000 - 120, removed: { albums: 2, covers: 3 } },
  limit_ranges: {
    max_albums: [0, 50000], max_searches: [0, 2000],
    max_covers: [0, 20000], max_failures: [0, 5000],
  },
});
check(Number(element('#memoryMaxAlbums').value) === 800, '车号上限未回填');
check(Number(element('#memoryMaxCovers').value) === 400, '封面上限未回填');
check(Number(element('#memoryMaxFailures').value) === 200, '失败上限未回填');
check(String(element('#memoryMaxAlbums').min) === '0', '车号下限未设置');
check(String(element('#memoryMaxCovers').max) === '20000', '封面上限范围未设置');
check(element('#memoryMeta').textContent.includes('上次清理'), '清理时间未显示');
check(element('#memoryMeta').textContent.includes('5 条'), '清理条数合计未显示');

ctx.renderMemory({ enabled: false, albums: 0, searches: 0, covers: 0, size_human: '0 B' });
check(element('#memoryEnabled').checked === false, '关闭时应取消勾选');
check(element('#memoryState').textContent === '已关闭', '关闭状态文案不对');

console.log('ALL OK');
