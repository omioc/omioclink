// 页面只持有 CSRF 值；登录凭证留在 HttpOnly Cookie，不写 localStorage 或 URL。
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let lang = localStorage.getItem('omioclink.accountsLanguage') || navigator.language.split('-')[0];
if (!['zh','en','ja','ko'].includes(lang)) lang = 'en';
let current = null, items = [], offset = 0, total = 0, editing = null, busy = false;
let sessionGeneration = 0, loadGeneration = 0;
const ICON = {edit:'<path d="m16 4 4 4M4 20l4-1L20 7a2.8 2.8 0 0 0-4-4L5 15 4 20Z"/>',
  trash:'<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  disable:'<circle cx="12" cy="12" r="8"/><path d="m6 6 12 12"/>',
  enable:'<circle cx="12" cy="12" r="8"/><path d="m8 12 3 3 5-6"/>'};
function t(key, params = {}) { return CONFIG.messages[key][lang].replace(/\{(\w+)\}/g, (_, name) => params[name] ?? '{'+name+'}'); }
function translate() {
  document.documentElement.lang = lang;
  document.title = 'OmiocLink · ' + t('title');
  document.querySelectorAll('[data-t]').forEach(el => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll('[data-placeholder]').forEach(el => { el.placeholder = t(el.dataset.placeholder); el.setAttribute('aria-label', el.placeholder); });
  document.querySelectorAll('[data-title]').forEach(el => { el.title = t(el.dataset.title); el.setAttribute('aria-label', el.title); });
  $('language').value = lang;
  if (current) render();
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
  current = null; items = []; $('rows').innerHTML = ''; $('password').value = '';
  if($('editor').open) $('editor').close();
  $('login').hidden = false; $('panel').hidden = true; $('logout').hidden = true; $('appReturn').hidden = true;
}
function action(name, id) { return `<button type="button" data-action="${name}" data-id="${id}" title="${esc(t(name))}" aria-label="${esc(t(name))}" ${!current.enabled ? 'disabled':''}><svg viewBox="0 0 24 24" aria-hidden="true">${ICON[name === 'delete' ? 'trash' : name]}</svg></button>`; }
function render() {
  $('appReturn').hidden = !current.clientReturn;
  $('identity').textContent = current.username + ' · ' + current.provider;
  $('quota').textContent = t('quota', current);
  $('notAuthorized').hidden = current.enabled;
  $('create').disabled = busy || !current.enabled || current.count >= current.limit;
  $('rows').innerHTML = items.map(user => `<tr><td>${esc(user.username)}</td><td>${esc(user.displayName)}</td><td class="muted">${esc(t(user.disabled ? 'disabled':'enabled'))}</td><td><div class="actions">${action('edit',user.id)}${action(user.disabled?'enable':'disable',user.id)}${action('delete',user.id)}</div></td></tr>`).join('');
  $('empty').hidden = items.length > 0;
  $('page').textContent = t('page', {page:Math.floor(offset/20)+1,total});
  $('previous').disabled = offset === 0; $('next').disabled = offset+20 >= total;
  if ($('editor').open) $('editorTitle').textContent = t(editing ? 'edit':'create');
}
async function load() {
  const generation=++loadGeneration, session=sessionGeneration;
  const account = await api('/session');
  if(generation!==loadGeneration || session!==sessionGeneration) return;
  current=account;
  const data = await api('/subaccounts?' + new URLSearchParams({query:$('query').value,offset,limit:20}));
  if(generation!==loadGeneration || session!==sessionGeneration) return;
  if (offset && offset >= data.total) { offset = Math.max(0,offset-20); return load(); }
  items = data.items; total = data.total; $('panel').hidden = false; $('login').hidden = true; $('logout').hidden = false;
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
async function openApp() {
  const value = current?.clientReturn;
  if (!value) return;
  const url = new URL(value);
  // 独立会话凭证仍由服务端验证，页面只向允许的客户端返回地址发送通知。
  if (url.protocol === 'omioclink:' && url.hostname === 'oauth' && url.pathname === '/complete') {
    location.href = value;
  } else if (url.protocol === 'http:' && url.hostname === '127.0.0.1' && url.pathname === '/oauth/complete') {
    if (!confirm(t('open_confirm'))) return;
    const frame = document.createElement('iframe'); frame.src = value; document.body.appendChild(frame);
    setTimeout(() => frame.remove(), 10000);
  }
}
// 从后台标签回到管理页时刷新权限，避免管理员调整后继续显示过期额度。
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden && current && !$('editor').open && !busy) load().catch(fail);
});
$('openApp').onclick = () => openApp().catch(fail);
$('language').onchange = () => { lang = $('language').value; localStorage.setItem('omioclink.accountsLanguage',lang); translate(); };
const theme = localStorage.getItem('omioclink.accountsTheme') || (matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
document.documentElement.dataset.theme = theme;
$('theme').onclick = () => { const next = document.documentElement.dataset.theme==='dark'?'light':'dark'; document.documentElement.dataset.theme=next; localStorage.setItem('omioclink.accountsTheme',next); };
$('create').onclick = () => editor(); $('cancel').onclick = () => $('editor').close();
$('editor').addEventListener('close',()=>{ $('password').value=''; });
$('search').onclick = () => { offset=0; load().catch(fail); };
$('query').onkeydown = event => { if(event.key==='Enter') $('search').click(); };
$('previous').onclick = () => { offset=Math.max(0,offset-20); load().catch(fail); };
$('next').onclick = () => { offset+=20; load().catch(fail); };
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
  translate();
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
      $('appReturn').hidden=false;
      // 先让管理页完成一帧显示，再弹出唤回确认，避免提示挡住尚未绘制的空白页。
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      await openApp();
    }
  }
  catch(error) { if(error.status !== 401) fail(error); }
}
initialize().catch(fail);
