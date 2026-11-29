// 页面只持有 CSRF 值；登录凭证留在 HttpOnly Cookie，不写 localStorage 或 URL。
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// 与 /admin 共用同一套语言标记、徽标和自绘下拉：两页的头部控件要长得一模一样。
const LANG_KEY = 'omioclink.accountsLanguage';
const THEME_KEY = 'omioclink.accountsTheme';
const LANGS = [
  {code:'auto', label:'lang_auto'},
  {code:'zh', label:'lang_zh'},
  {code:'en', label:'lang_en'},
  {code:'ja', label:'lang_ja'},
  {code:'ko', label:'lang_ko'},
];
const LANG_TAG = {zh:'zh-CN', en:'en', ja:'ja', ko:'ko'};
// 语言按钮是 32×32 的 .icon-btn，只放得下两个字符以内的短标记
const LANG_BADGE = {zh:'中', en:'EN', ja:'日', ko:'한'};
// 与 /admin 的账号分页同一组档位；接口 limit 上限 100
const PAGE_SIZES = [20, 50, 100];

let langPref = 'auto';
let lang = 'en';
let current = null, items = [], offset = 0, size = 20, total = 0, editing = null, busy = false;
let langMenuOpen = false, sizeMenuOpen = false;
let sessionGeneration = 0, loadGeneration = 0;

// 行尾操作图标：与 /admin 的账号表同一批路径，描边由 CSS 统一给
const ICON = {
  edit:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m16 4 4 4M4 20l4.5-1 12-12a2.8 2.8 0 0 0-4-4l-12 12L4 20Z"/></svg>',
  trash:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16"/><path d="M9.5 7V4.8h5V7"/><path d="M6.4 7l.9 12.2h9.4L17.6 7"/></svg>',
  ban:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M6.4 6.4l11.2 11.2"/></svg>',
  check:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M8.4 12.2l2.6 2.6 4.6-5"/></svg>',
  caret:'<svg class="select-caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>',
};

function t(key, params = {}) { return CONFIG.messages[key][lang].replace(/\{(\w+)\}/g, (_, name) => params[name] ?? '{'+name+'}'); }
function detectLang() {
  const primary = String(navigator.language || 'en').split('-')[0];
  return LANG_TAG[primary] ? primary : 'en';
}
function syncLangMenu() {
  $('langMenu').hidden = !langMenuOpen;
  $('langBtn').setAttribute('aria-expanded', String(langMenuOpen));
}
function renderLangMenu() {
  $('langMenu').innerHTML = LANGS.map(option =>
    `<button type="button" class="select-option" data-lang="${option.code}" aria-selected="${option.code === langPref}">${esc(t(option.label))}</button>`).join('');
}
function translate() {
  document.documentElement.lang = LANG_TAG[lang];
  document.title = 'OmiocLink · ' + t('title');
  document.querySelectorAll('[data-t]').forEach(el => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll('[data-placeholder]').forEach(el => { el.placeholder = t(el.dataset.placeholder); el.setAttribute('aria-label', el.placeholder); });
  document.querySelectorAll('[data-title]').forEach(el => { el.title = t(el.dataset.title); el.setAttribute('aria-label', el.title); });
  $('langBtn').textContent = LANG_BADGE[lang];
  syncLangMenu();
  renderLangMenu();
  renderPageSize();
  if (current) render();
}
function setLangPref(pref) {
  langPref = (pref === 'auto' || LANG_TAG[pref]) ? pref : 'auto';
  lang = langPref === 'auto' ? detectLang() : langPref;
  localStorage.setItem(LANG_KEY, langPref);
  langMenuOpen = false;
  translate();
}
async function api(path, options = {}) {
  const response = await fetch(CONFIG.api + '/accounts' + path, {...options, credentials:'same-origin',
    headers:{'Accept-Language':lang,'X-OmiocLink-Request':'1',...(current ? {'X-CSRF-Token':current.csrf}:{}),
      ...(options.body ? {'Content-Type':'application/json'}:{}),...options.headers}});
  if (response.status === 204) return null;
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 || response.status === 403 && path === '/session') showLogin();
    const error = Error(data.message || t('error')); error.status=response.status; throw error;
  }
  return data;
}
function fail(error) { $('message').textContent = error.message || t('error'); }
function showLogin() {
  sessionGeneration++; loadGeneration++;
  current = null; items = []; total = 0;
  $('rows').innerHTML = ''; $('summary').textContent = ''; $('pager').innerHTML = '';
  $('empty').hidden = true; $('table').hidden = false; $('password').value = '';
  if($('editor').open) $('editor').close();
  $('login').hidden = false; $('panel').hidden = true;
  $('whoami').hidden = true; $('refreshBtn').hidden = true; $('logout').hidden = true;
}
function action(name, id) {
  // 动作名与图标名不是一套：禁用用 ban、启用用绿勾、删除用垃圾桶，和 /admin 账号表同一批路径
  const icon = {edit:'edit', disable:'ban', enable:'check', delete:'trash'}[name];
  const tone = name === 'delete' ? ' danger' : name === 'enable' ? ' accent' : '';
  return `<button type="button" class="icon-action${tone}" data-action="${name}" data-id="${id}" title="${esc(t(name))}" aria-label="${esc(t(name))}" ${!current.enabled ? 'disabled':''}>${ICON[icon]}</button>`;
}
function pages() { return Math.max(1, Math.ceil(total / size)); }
function renderPager() {
  const page = Math.floor(offset / size) + 1, count = pages();
  const control = [`<button type="button" class="page-btn" data-go="prev" ${page <= 1 ? 'disabled' : ''} aria-label="${esc(t('previous'))}">‹</button>`];
  let gap = false;
  // 页数多时只留首页尾页和当前页附近，中间用省略号收掉
  for (let p = 1; p <= count; p += 1) {
    const near = Math.abs(p - page) <= 1, edge = p <= 2 || p > count - 2;
    if (count > 7 && !near && !edge) {
      if (!gap) { control.push('<span class="page-gap">…</span>'); gap = true; }
      continue;
    }
    gap = false;
    control.push(`<button type="button" class="page-btn${p === page ? ' active' : ''}" data-go="${p}" ${p === page ? 'aria-current="page"' : ''}>${p}</button>`);
  }
  control.push(`<button type="button" class="page-btn" data-go="next" ${page >= count ? 'disabled' : ''} aria-label="${esc(t('next'))}">›</button>`);
  $('pager').innerHTML = control.join('');
}
function renderPageSize() {
  $('pageSize').innerHTML = `<span class="select-value">${size}</span>${ICON.caret}
    <div class="select-menu"${sizeMenuOpen ? '' : ' hidden'}>${PAGE_SIZES.map(value =>
      `<button type="button" class="select-option" data-size="${value}" aria-selected="${value === size}">${value}</button>`).join('')}</div>`;
}
function render() {
  // 主账号与身份源只在右上角出现一次，卡片里不再重复
  const identity = current.username + ' · ' + current.provider;
  $('whoami').textContent = t('signed_in', {user: identity});
  $('whoami').title = identity;
  $('quota').textContent = t('quota', current);
  $('notAuthorizedBar').hidden = current.enabled;
  $('create').disabled = busy || !current.enabled || current.count >= current.limit;
  $('rows').innerHTML = items.map(user => `<tr><td><span class="strong">${esc(user.username)}</span></td><td>${esc(user.displayName || '—')}</td><td>${user.disabled
    ? `<span class="pill off">${esc(t('disabled'))}</span>`
    : `<span class="pill on">${esc(t('enabled'))}</span>`}</td><td class="actions">${action('edit',user.id)}${action(user.disabled?'enable':'disable',user.id)}${action('delete',user.id)}</td></tr>`).join('');
  $('table').hidden = items.length === 0;
  $('empty').hidden = items.length > 0;
  $('summary').textContent = t('summary', {total});
  renderPager();
  if ($('editor').open) $('editorTitle').textContent = t(editing ? 'edit':'create');
}
async function load() {
  const generation=++loadGeneration, session=sessionGeneration;
  const account = await api('/session');
  if(generation!==loadGeneration || session!==sessionGeneration) return;
  current=account;
  const data = await api('/subaccounts?' + new URLSearchParams({query:$('query').value,offset,limit:size}));
  if(generation!==loadGeneration || session!==sessionGeneration) return;
  if (offset && offset >= data.total) { offset = Math.max(0, offset - size); return load(); }
  items = data.items; total = data.total;
  $('panel').hidden = false; $('login').hidden = true;
  $('whoami').hidden = false; $('refreshBtn').hidden = false; $('logout').hidden = false;
  render();
}
function editor(user = null) {
  editing = user;
  $('username').value = user?.username || ''; $('username').disabled = !!user;
  $('displayName').value = user?.displayName || ''; $('password').value = '';
  $('password').required = !user; $('password').minLength = current.passwordMinimum;
  $('password').placeholder = user ? t('password_keep') : '';
  $('formError').textContent = ''; $('editorTitle').textContent = t(user?'edit':'create');
  $('editor').showModal(); $(user ? 'displayName':'username').focus();
}
// 浏览器把一次性凭证交回本机客户端。只有顶层跳转才可靠：隐藏帧在部分浏览器会被
// 本地网络访问策略挡掉，点了允许也没有请求到达客户端（1.0.10 的顶层跳转一直可用）。
// 所以开在新标签页，管理页留在原处；被弹窗拦截时退回同标签跳转。
async function openApp() {
  const value = current?.clientReturn;
  if (!value) return;
  const url = new URL(value);
  // 独立会话凭证仍由服务端验证，页面只向允许的客户端返回地址发送通知。
  if (url.protocol === 'omioclink:' && url.hostname === 'oauth' && url.pathname === '/complete') {
    location.href = value;
  } else if (url.protocol === 'http:' && url.hostname === '127.0.0.1' && url.pathname === '/oauth/complete') {
    if (!confirm(t('open_confirm'))) return;
    const tab = window.open(value, '_blank');
    if (!tab) { location.href = value; return; }
    // 客户端领到凭证后这个标签页就是空白了，稍等一下替用户关掉
    setTimeout(() => { try { tab.close(); } catch (_) { /* 浏览器拒绝时留着即可 */ } }, 2500);
  }
}
function search() { offset = 0; load().catch(fail); }
function syncSearchClear() { $('queryClear').dataset.visible = $('query').value ? 'true' : 'false'; }

// 主题与语言：初值跟系统走，用户手动选过就记住（localStorage 键与 /admin 各自独立）
(function initTheme() {
  const saved = localStorage.getItem(THEME_KEY);
  applyTheme(saved === 'light' || saved === 'dark' ? saved
    : (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'), false);
})();
function applyTheme(theme, persist = true) {
  document.documentElement.dataset.theme = theme;
  $('themeBtn').textContent = theme === 'dark' ? '☀' : '◐';
  if (persist) localStorage.setItem(THEME_KEY, theme);
}
(function initLang() {
  const saved = localStorage.getItem(LANG_KEY);
  langPref = (saved === 'auto' || LANG_TAG[saved]) ? saved : 'auto';
  lang = langPref === 'auto' ? detectLang() : langPref;
})();
translate();

// 从后台标签回到管理页时刷新权限，避免管理员调整后继续显示过期额度。
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden && current && !$('editor').open && !busy) load().catch(fail);
});
$('langBtn').onclick = () => { langMenuOpen = !langMenuOpen; syncLangMenu(); };
$('langMenu').onclick = event => {
  const option = event.target.closest('[data-lang]');
  if (!option) return;
  setLangPref(option.dataset.lang);
};
$('themeBtn').onclick = () => applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
$('refreshBtn').onclick = () => load().catch(fail);
$('pageSize').onclick = event => {
  const option = event.target.closest('[data-size]');
  if (option) {
    size = Number(option.dataset.size); sizeMenuOpen = false; renderPageSize(); search(); return;
  }
  sizeMenuOpen = !sizeMenuOpen; renderPageSize();
};
$('pageSize').onkeydown = event => {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  sizeMenuOpen = !sizeMenuOpen; renderPageSize();
};
$('pager').onclick = event => {
  const button = event.target.closest('[data-go]');
  if (!button || button.disabled) return;
  const go = button.dataset.go, page = Math.floor(offset / size) + 1;
  const next = go === 'prev' ? Math.max(1, page - 1) : go === 'next' ? Math.min(pages(), page + 1) : Number(go);
  if (next === page) return;
  offset = (next - 1) * size;
  load().catch(fail);
};
// 点空白处 / 按 Esc 收起两个下拉，和 /admin 的下拉行为一致
document.addEventListener('click', event => {
  if (!event.target.closest) return;
  if (langMenuOpen && !event.target.closest('.lang-wrap')) { langMenuOpen = false; syncLangMenu(); }
  if (sizeMenuOpen && !event.target.closest('#pageSize')) { sizeMenuOpen = false; renderPageSize(); }
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (langMenuOpen) { langMenuOpen = false; syncLangMenu(); }
  if (sizeMenuOpen) { sizeMenuOpen = false; renderPageSize(); }
});
$('create').onclick = () => editor(); $('cancel').onclick = () => $('editor').close();
$('editor').addEventListener('close',()=>{ $('password').value=''; });
$('query').addEventListener('input', syncSearchClear);
$('query').onkeydown = event => { if(event.key==='Enter') search(); };
$('queryClear').onclick = () => { $('query').value=''; syncSearchClear(); search(); $('query').focus(); };
syncSearchClear();
$('logout').onclick = async () => {
  const pending=api('/logout',{method:'POST'});
  showLogin();
  try { await pending; } catch(error) { fail(error); }
};
$('form').onsubmit = async event => {
  event.preventDefault(); if (busy) return; busy=true; $('save').disabled=true;
  const session=sessionGeneration;
  const body = {displayName:$('displayName').value.trim() || $('username').value};
  if ($('password').value) body.password=$('password').value;
  if (!editing) body.username=$('username').value;
  try { await api('/subaccounts'+(editing?'/'+editing.id:''),{method:editing?'PATCH':'POST',body:JSON.stringify(body)}); if(session!==sessionGeneration) return; $('editor').close(); await load(); $('message').textContent=''; }
  catch(error) { $('formError').textContent=error.message; }
  finally { busy=false; $('save').disabled=false; if(current) render(); }
};
$('rows').onclick = async event => {
  const button=event.target.closest('[data-action]'); if(!button || busy) return;
  const user=items.find(item=>item.id===Number(button.dataset.id)); if(!user) return;
  const action=button.dataset.action;
  const session=sessionGeneration;
  if(action==='edit') return editor(user);
  if(action==='delete' && !confirm(t('delete_confirm'))) return;
  busy=true; button.disabled=true;
  try { await api('/subaccounts/'+user.id,{method:action==='delete'?'DELETE':'PATCH',...(action==='delete'?{}:{body:JSON.stringify({disabled:action==='disable'})})}); if(session!==sessionGeneration) return; await load(); }
  catch(error) { fail(error); }
  finally { busy=false; if(current) render(); }
};
async function initialize() {
  const data=await api('/providers');
  $('noProviders').hidden=data.items.length>0;
  $('providers').innerHTML=data.items.map(p=>`<button type="button" data-provider="${esc(p.id)}" title="${esc(p.name)}" aria-label="${esc(p.name)}">${p.iconUrl?`<img src="${esc(p.iconUrl)}" alt="${esc(p.name)}" referrerpolicy="no-referrer">`:'<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/></svg>'}</button>`).join('');
  $('providers').querySelectorAll('img').forEach(image => {
    image.onerror=()=>{ const name=image.alt; image.replaceWith(document.createTextNode(name.slice(0,1))); };
  });
  $('providers').onclick=async event=>{const button=event.target.closest('[data-provider]');if(!button||busy)return;busy=true;button.disabled=true;try{const flow=await api('/login/'+button.dataset.provider,{method:'POST'});location.assign(flow.authorizationUrl);}catch(error){busy=false;button.disabled=false;fail(error);}};
  try {
    await load();
    if(current?.clientReturn){
      // 先让管理页完成一帧显示，再弹出唤回确认，避免提示挡住尚未绘制的空白页。
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      await openApp();
    }
  }
  catch(error) { if(error.status !== 401) fail(error); }
}
initialize().catch(fail);
