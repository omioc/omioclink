// 身份源表单独立维护，服务端将其嵌入管理页，沿用已有鉴权与主题。
let accountSource = 'builtin';
let identityProviders = [];
let externalEnabled = false;
let editingProvider = null;
let roomLimitsProvider = null;
let providersLoading = null;
const expandedSubaccounts = new Set();
const subaccountOffsets = new Map();
// 每个主账号最近一次画出来的子账号区：父表重画时先同步画回去，再后台刷新
const subaccountHtml = new Map();

function bindSubaccountExpansions() {
  $('users').querySelectorAll('[data-expand-children]').forEach(button => {
    const id = button.dataset.expandChildren;
    let offset = subaccountOffsets.get(id) || 0;
    const container = $('users').querySelector(`[data-children="${id}"]`);
    const row = $('users').querySelector(`[data-children-row="${id}"]`);
    // 内容和上次一致时不动 DOM：父表每 10 秒重画一次，重复写 innerHTML 会让这一块闪
    const paint = html => {
      const stale = subaccountHtml.get(id) !== html;
      subaccountHtml.set(id, html);
      if (stale || !container.firstChild) container.innerHTML = html;
    };
    const load = async () => {
      const data = await api(`/users/${id}/subaccounts?limit=100&offset=${offset}`);
      if (!container.isConnected) return;
      if (offset && offset >= data.total) {
        offset = Math.max(0, offset - 100); subaccountOffsets.set(id, offset); return load();
      }
      paint(data.items.length ? `<table class="children-table"><thead><tr>
        <th scope="col">${esc(t('tabAccounts'))}</th><th scope="col">${esc(t('colNickname'))}</th>
        <th scope="col">${esc(t('colStatus'))}</th><th scope="col" class="actions">${esc(t('colActions'))}</th>
      </tr></thead><tbody>${data.items.map(user => `<tr>
        <td><span class="uid num">#${user.id}</span><span class="strong">${esc(user.username)}</span></td><td>${esc(user.displayName)}</td>
        <td>${user.disabled ? `<span class="pill off">${esc(t('userDisabled'))}</span>` : (user.online ? `<span class="pill on">${esc(t('userOnline'))}</span>` : `<span class="pill">${esc(t('userOffline'))}</span>`)}</td>
        <td class="actions"><button class="icon-action${user.disabled ? ' accent' : ''}" data-child-toggle="${user.id}" data-disabled="${user.disabled}" title="${esc(t(user.disabled ? 'userEnableTitle' : 'userDisableTitle'))}">${user.disabled ? ICON.check : ICON.ban}</button>
        <button class="icon-action danger" data-child-delete="${user.id}" title="${esc(t('userDeleteTitle'))}">${ICON.trash}</button></td></tr>`).join('')}</tbody></table>
        <div class="children-foot"><span>${offset + 1}–${offset + data.items.length} / ${data.total}</span><div class="spacer"></div>
          <div class="pager"><button class="page-btn" data-child-page="previous" ${offset === 0 ? 'disabled' : ''} aria-label="${esc(t('pagerPrev'))}">‹</button>
          <button class="page-btn" data-child-page="next" ${offset + 100 >= data.total ? 'disabled' : ''} aria-label="${esc(t('pagerNext'))}">›</button></div></div>`
        : `<div class="empty">${esc(t('idpSubaccountEmpty'))}</div>`);
      row.hidden = false;
      button.setAttribute('aria-expanded', 'true');
    };
    button.onclick = async () => {
      row.hidden = !row.hidden; button.setAttribute('aria-expanded', String(!row.hidden));
      if (row.hidden) expandedSubaccounts.delete(id); else expandedSubaccounts.add(id);
      if (!row.hidden) { try { await load(); } catch (_) { /* api 已显示错误 */ } }
    };
    container.onclick = async event => {
      const toggle = event.target.closest('[data-child-toggle]');
      const remove = event.target.closest('[data-child-delete]');
      const page = event.target.closest('[data-child-page]');
      try {
        if (page) {
          offset = Math.max(0, offset + (page.dataset.childPage === 'next' ? 100 : -100));
          subaccountOffsets.set(id, offset); await load(); return;
        }
        if (toggle) {
          const disabled = toggle.dataset.disabled !== 'true';
          if (!confirm(t(disabled ? 'userDisableConfirm' : 'userEnableConfirm', {id: toggle.dataset.childToggle}))) return;
          await api('/users/' + toggle.dataset.childToggle, {method: 'PATCH', body: JSON.stringify({disabled})});
        } else if (remove) {
          if (!confirm(t('userDeleteConfirm', {id: remove.dataset.childDelete}))) return;
          await api('/users/' + remove.dataset.childDelete, {method: 'DELETE'});
        } else return;
        await load();
      } catch (_) { /* api 已显示错误 */ }
    };
    // 管理台定时刷新会重画父列表，保留展开和分页；先把上次的内容画回去再刷新，
    // 否则重画后先是空行、内容到了才展开，看起来像自己在收起又展开。
    if (expandedSubaccounts.has(id)) {
      const cached = subaccountHtml.get(id);
      container.innerHTML = cached || '';
      row.hidden = !cached;
      button.setAttribute('aria-expanded', 'true');
      load().catch(() => {});
    }
  });
}

const providerFields = [
  ['name', 'idpFieldName', 'text', ''], ['iconUrl', 'idpFieldIcon', 'url', ''],
  ['protocol', 'idpFieldProtocol', ['oidc', 'oauth2'], 'oidc'], ['enabled', 'idpFieldEnabled', 'checkbox', true],
  ['issuer', 'idpFieldIssuer', 'url', ''], ['discoveryUrl', 'idpFieldDiscovery', 'url', ''],
  ['clientId', 'idpFieldClientId', 'text', ''], ['clientSecret', 'idpFieldSecret', 'password', ''],
  ['redirectUri', 'idpFieldRedirect', 'url', location.origin + API.replace(/\/admin$/, '') + '/auth/external/callback'],
  ['authorizationEndpoint', 'idpFieldAuthorization', 'url', ''],
  ['tokenEndpoint', 'idpFieldToken', 'url', ''], ['userinfoEndpoint', 'idpFieldUserinfo', 'url', ''],
  ['jwksUri', 'idpFieldJwks', 'url', ''],
  ['scopes', 'idpFieldScopes', 'text', 'openid profile email'],
  ['tokenAuthMethod', 'idpFieldTokenAuth', ['client_secret_basic', 'client_secret_post', 'none'], 'client_secret_basic'],
  ['pkce', 'idpFieldPkce', 'checkbox', true],
  ['subjectClaim', 'idpFieldSubject', 'text', 'sub'],
  ['nameClaim', 'idpFieldDisplayName', 'text', 'name'],
  ['userinfoMethod', 'idpFieldUserinfoMethod', ['GET', 'POST'], 'GET'],
  ['userinfoTokenMethod', 'idpFieldUserinfoToken', ['header', 'query'], 'header'],
  ['idTokenAlgorithms', 'idpFieldAlgorithms', 'json', ['RS256']],
  ['authorizationParams', 'idpFieldAuthParams', 'json', {}],
  ['tokenParams', 'idpFieldTokenParams', 'json', {}],
  ['userinfoParams', 'idpFieldUserinfoParams', 'json', {}],
  ['tokenHeaders', 'idpFieldTokenHeaders', 'json', {}],
  ['userinfoHeaders', 'idpFieldUserinfoHeaders', 'json', {}],
  ['allowHttp', 'idpFieldHttp', 'checkbox', false],
  ['clearSecret', 'idpFieldClearSecret', 'checkbox', false],
];

function renderAccountSources() {
  const available = identityProviders.filter(p => externalEnabled && p.enabled);
  if (accountSource !== 'builtin' && !available.some(p => p.id === accountSource)) {
    accountSource = 'builtin';
    state.accounts.page = 1;
    state.accounts.loaded = false;
  }
  const tabs = [{id: 'builtin', name: t('idpBuiltin')}, ...available];
  $('accountSources').innerHTML = tabs.map(p => `<button role="tab" class="source-tab" data-source="${esc(p.id)}" aria-selected="${accountSource === p.id}">${esc(p.name)}</button>`).join('');
  $('newUserBtn').style.display = accountSource === 'builtin' ? '' : 'none';
  $('registrationControl').style.display = accountSource === 'builtin' ? '' : 'none';
}
$('accountSources').addEventListener('click', event => {
  const button = event.target.closest('[data-source]');
  if (!button) return;
  accountSource = button.dataset.source;
  state.accounts.page = 1;
  renderAccountSources();
  loadAccounts();
});
$('accountSources').addEventListener('keydown', event => {
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
  event.preventDefault();
  const tabs = [...$('accountSources').querySelectorAll('[data-source]')];
  const current = tabs.findIndex(tab => tab.dataset.source === accountSource);
  const next = tabs[(current + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
  next.click(); next.focus();
});

async function loadIdentityProviders() {
  if (providersLoading) return providersLoading;
  providersLoading = (async () => {
    const data = await api('/identity-providers');
    identityProviders = data.items;
    externalEnabled = data.enabled;
    $('externalEnabled').checked = data.enabled;
    renderAccountSources();
    renderIdentityProviders();
  })();
  try { await providersLoading; } finally { providersLoading = null; }
}

function renderIdentityProviders() {
  $('providers').innerHTML = identityProviders.length ? `<table><thead><tr>
    <th>${esc(t('idpName'))}</th><th>${esc(t('idpProtocolIssuer'))}</th>
    <th>${esc(t('colStatus'))}</th><th class="actions">${esc(t('colActions'))}</th>
    </tr></thead><tbody>${identityProviders.map(p => `<tr><td>${esc(p.name)}</td>
    <td>${esc(p.protocol.toUpperCase())}<br><span class="dim">${esc(p.issuer || p.userinfoEndpoint)}</span></td>
    <td>${esc(t(p.enabled ? 'idpEnabled' : 'idpDisabled'))}</td>
    <td class="actions"><button type="button" class="icon-action" data-edit-provider="${esc(p.id)}"
      title="${esc(t('idpEdit'))}" aria-label="${esc(t('idpEdit'))}">${ICON.edit}</button>
    <button type="button" class="icon-action" data-authorize-provider="${esc(p.id)}"
      title="${esc(t('idpAuthorize'))}" aria-label="${esc(t('idpAuthorize'))}">${ICON.authorize}</button>
    <button type="button" class="icon-action danger" data-delete-provider="${esc(p.id)}"
      title="${esc(t('idpDelete'))}" aria-label="${esc(t('idpDelete'))}">${ICON.trash}</button></td>
    </tr>`).join('')}</tbody></table>` : `<div class="empty">${esc(t('idpEmpty'))}</div>`;
}

const providerOptionLabels = {
  oidc: 'idpProtocolOidc', oauth2: 'idpProtocolOauth',
  client_secret_basic: 'idpAuthBasic', client_secret_post: 'idpAuthPost', none: 'idpAuthNone',
  header: 'idpTokenHeader', query: 'idpTokenQuery',
};
const providerFieldHints = {
  iconUrl: 'idpHelpIcon', issuer: 'idpHelpIssuer', clientSecret: 'idpHelpSecret',
  redirectUri: 'idpHelpRedirect', subjectClaim: 'idpHelpSubject', nameClaim: 'idpHelpDisplayName',
  allowHttp: 'idpHelpHttp', clearSecret: 'idpHelpClearSecret',
};
function providerOptionLabel(value) {
  return providerOptionLabels[value] ? t(providerOptionLabels[value]) : value;
}

function providerHelpIcon(hint, id) {
  return `<button type="button" class="provider-info" data-provider-help="${hint}"
    aria-label="${esc(t('idpHelpAria'))}" data-i18n-aria="idpHelpAria" aria-describedby="${id}">
    <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
      <circle cx="10" cy="10" r="7"/><path d="M10 9v5"/><circle cx="10" cy="6.3" r=".7" fill="currentColor" stroke="none"/>
    </svg></button><span class="provider-sr-only" id="${id}" data-i18n="${hint}">${esc(t(hint))}</span>`;
}
const providerLongFields = new Set([
  'iconUrl', 'issuer', 'enabled', 'discoveryUrl',
  'authorizationEndpoint', 'tokenEndpoint', 'userinfoEndpoint', 'jwksUri',
  'pkce', 'allowHttp', 'clearSecret',
]);
const providerShortFields = new Set([
  'protocol', 'scopes', 'subjectClaim', 'nameClaim',
  'userinfoMethod', 'userinfoTokenMethod', 'idTokenAlgorithms',
]);

function updateProviderEndpointPlaceholders() {
  const oidc = $('provider-protocol').value === 'oidc';
  const issuer = $('provider-issuer').value.trim().replace(/\/+$/, '') || '{issuer}';
  const placeholders = {
    discoveryUrl: oidc ? t('idpPlaceholderDiscovery', {url: issuer + '/.well-known/openid-configuration'}) : t('idpPlaceholderNoDiscovery'),
    authorizationEndpoint: oidc ? t('idpPlaceholderDiscovered', {field: 'authorization_endpoint'}) : t('idpPlaceholderAuthorization'),
    tokenEndpoint: oidc ? t('idpPlaceholderDiscovered', {field: 'token_endpoint'}) : t('idpPlaceholderToken'),
    userinfoEndpoint: oidc ? t('idpPlaceholderUserinfo') : t('idpPlaceholderUserinfoRequired'),
    jwksUri: oidc ? t('idpPlaceholderDiscovered', {field: 'jwks_uri'}) : t('idpPlaceholderNoJwks'),
  };
  for (const [key, placeholder] of Object.entries(placeholders)) {
    $('provider-' + key).placeholder = placeholder;
  }
}

function renderProviderField(key, provider) {
  const [, originalLabel, kind, fallback] = providerFields.find(field => field[0] === key);
  const value = provider?.[key] ?? fallback;
  const id = 'provider-' + key;
  const label = t(originalLabel);
  const hint = providerFieldHints[key];
  const help = hint ? providerHelpIcon(hint, id + '-help') : '';
  const describedBy = hint ? `aria-describedby="${id}-help"` : '';
  if (kind === 'checkbox') {
    return `<div class="provider-toggle provider-long">
      <div class="provider-label-row provider-toggle-copy">
        <label id="${id}-label" for="${id}" data-i18n="${originalLabel}">${esc(label)}</label>${help}
      </div>
      <label class="switch" for="${id}">
        <input id="${id}" type="checkbox" ${value ? 'checked' : ''} ${describedBy} aria-labelledby="${id}-label">
        <span class="track" aria-hidden="true"></span>
      </label>
    </div>`;
  }
  let input;
  if (Array.isArray(kind)) {
    input = `<input id="${id}" type="hidden" value="${esc(value)}">
      <button type="button" id="${id}-trigger" class="provider-select" role="combobox"
        aria-expanded="false" aria-haspopup="listbox" aria-controls="providerSelectMenu"
        aria-labelledby="${id}-label ${id}-value" data-provider-select="${key}">
        <span class="select-value" id="${id}-value">${esc(providerOptionLabel(value))}</span>
        <svg class="select-caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg>
      </button>`;
  } else if (kind === 'json') {
    input = `<textarea class="provider-control" id="${id}" rows="3" spellcheck="false" aria-label="${esc(t('idpJsonLabel', {label}))}" data-provider-json-label="${originalLabel}">${esc(JSON.stringify(value, null, 2))}</textarea>`;
  } else {
    input = `<input class="provider-control" id="${id}" type="${kind}" value="${esc(value)}" autocomplete="off"
      ${key === 'name' ? 'autofocus' : ''}
      ${describedBy} ${['name', 'clientId', 'redirectUri'].includes(key) ? 'required' : ''}
      ${key === 'clientSecret' && provider?.hasSecret ? `placeholder="${esc(t('idpSecretSaved'))}" data-i18n-placeholder="idpSecretSaved"` : ''}>`;
  }
  const labelTarget = Array.isArray(kind) ? id + '-trigger' : id;
  const size = key === 'redirectUri' ? 'provider-full' :
    providerLongFields.has(key) ? 'provider-long' : providerShortFields.has(key) ? 'provider-short' : '';
  // 请求方式另起一行，与上一行的两项用户字段对齐，避免短控件挤成三列。
  const row = key === 'userinfoMethod' ? ' provider-row-start' : '';
  return `<div class="provider-field ${size}${row}">
    <div class="provider-label-row"><label class="provider-label" id="${id}-label" for="${labelTarget}"
      data-i18n="${originalLabel}">${esc(label)}</label>${help}</div>${input}
  </div>`;
}

function editProvider(provider) {
  closeProviderSelect();
  closeProviderTooltip();
  editingProvider = provider?.id || null;
  $('providerError').textContent = '';
  $('providerTitle').dataset.name = provider?.name || '';
  $('providerTitle').textContent = provider ? t('idpEditTitle', {name: provider.name}) : t('idpAdd');
  delete $('providerError').dataset.i18n;
  const section = (title, keys) => `<section class="provider-section"><h4 data-i18n="${title}">${esc(t(title))}</h4>
    <div class="provider-grid">${keys.map(key => renderProviderField(key, provider)).join('')}</div></section>`;
  $('providerFields').innerHTML = [
    section('idpSectionBasic', ['name', 'protocol', 'iconUrl', 'enabled']),
    section('idpSectionConnection', ['issuer', 'clientId', 'clientSecret', 'redirectUri', 'scopes', 'tokenAuthMethod']),
    section('idpSectionEndpoints', ['discoveryUrl', 'authorizationEndpoint', 'tokenEndpoint', 'userinfoEndpoint', 'jwksUri']),
    section('idpSectionUserinfo', ['subjectClaim', 'nameClaim', 'userinfoMethod', 'userinfoTokenMethod']),
    section('idpSectionSecurity', ['pkce', 'idTokenAlgorithms', 'allowHttp', 'clearSecret']),
    `<details class="provider-advanced"><summary><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m9 5 7 7-7 7"/></svg><span data-i18n="idpSectionAdvanced">${esc(t('idpSectionAdvanced'))}</span>${providerHelpIcon('idpAdvancedHint', 'provider-advanced-help')}</summary>`,
    section('idpSectionExtras', ['authorizationParams', 'tokenParams', 'userinfoParams', 'tokenHeaders', 'userinfoHeaders']),
    '</details>',
  ].join('');
  // 附加参数仅少数提供方需要，单独折叠；端点和账号映射始终可见。
  updateProviderEndpointPlaceholders();
  $('providerDialog').showModal();
  // 标题说明按钮排在首位，默认焦点会误触发 tooltip；初始焦点应进入可编辑字段。
  $('provider-name').focus({preventScroll: true});
  $('providerFields').scrollTop = 0;
}

function redrawIdentityTexts() {
  renderAccountSources();
  renderIdentityProviders();
  closeProviderSelect();
  closeProviderTooltip();
  if ($('providerRoomLimitsDialog').open) {
    $('providerRoomLimitsTitle').textContent = t('idpRoomLimitsTitle', {
      name: $('providerRoomLimitsTitle').dataset.name,
    });
  }
  if (!$('providerDialog').open) return;
  $('providerTitle').textContent = editingProvider
    ? t('idpEditTitle', {name: $('providerTitle').dataset.name}) : t('idpAdd');
  for (const [key, , kind] of providerFields) {
    if (Array.isArray(kind)) {
      $('provider-' + key + '-value').textContent = providerOptionLabel($('provider-' + key).value);
    }
  }
  $('providerFields').querySelectorAll('[data-provider-json-label]').forEach(input => {
    input.setAttribute('aria-label', t('idpJsonLabel', {label: t(input.dataset.providerJsonLabel)}));
  });
  updateProviderEndpointPlaceholders();
}

let providerSelectTrigger = null;
let providerSelectIndex = 0;
let providerSelectSearch = '';
let providerSelectSearchAt = 0;

function closeProviderSelect(restoreFocus = false) {
  const trigger = providerSelectTrigger;
  $('providerSelectMenu').hidden = true;
  if (trigger) {
    trigger.setAttribute('aria-expanded', 'false');
    trigger.removeAttribute('aria-activedescendant');
    if (restoreFocus) trigger.focus();
  }
  providerSelectTrigger = null;
}

function highlightProviderOption(index) {
  const options = [...$('providerSelectMenu').querySelectorAll('[role="option"]')];
  providerSelectIndex = (index + options.length) % options.length;
  options.forEach((option, i) => { option.dataset.active = String(i === providerSelectIndex); });
  const active = options[providerSelectIndex];
  providerSelectTrigger.setAttribute('aria-activedescendant', active.id);
  // 只滚动选项列表，避免 scrollIntoView 连带滚动表单并触发菜单关闭。
  const menu = $('providerSelectMenu');
  if (active.offsetTop < menu.scrollTop) menu.scrollTop = active.offsetTop;
  else if (active.offsetTop + active.offsetHeight > menu.scrollTop + menu.clientHeight) {
    menu.scrollTop = active.offsetTop + active.offsetHeight - menu.clientHeight;
  }
}

function openProviderSelect(trigger) {
  closeProviderTooltip();
  closeProviderSelect();
  providerSelectTrigger = trigger;
  providerSelectSearch = '';
  const key = trigger.dataset.providerSelect;
  const choices = providerFields.find(field => field[0] === key)[2];
  const value = $('provider-' + key).value;
  const menu = $('providerSelectMenu');
  menu.setAttribute('aria-labelledby', 'provider-' + key + '-label');
  menu.innerHTML = choices.map((option, index) => `<button type="button" class="select-option" role="option"
    id="provider-option-${index}" tabindex="-1" data-value="${esc(option)}" aria-selected="${option === value}">
    <span>${esc(providerOptionLabel(option))}</span>
    <svg class="provider-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m5 12 4 4L19 6"/></svg>
  </button>`).join('');
  const rect = trigger.getBoundingClientRect();
  const dialog = $('providerDialog').getBoundingClientRect();
  const topEdge = Math.max(8, dialog.top + 8);
  const bottomEdge = Math.min(window.innerHeight - 8, dialog.bottom - 8);
  const below = bottomEdge - rect.bottom - 6;
  const above = rect.top - topEdge - 6;
  const naturalHeight = choices.length * 34 + 10;
  const opensBelow = below >= naturalHeight || below >= above;
  const height = Math.min(naturalHeight, Math.max(0, opensBelow ? below : above));
  menu.style.width = rect.width + 'px';
  menu.style.left = rect.left + 'px';
  menu.style.top = (opensBelow ? rect.bottom + 6 : rect.top - height - 6) + 'px';
  menu.style.maxHeight = height + 'px';
  menu.hidden = false;
  trigger.setAttribute('aria-expanded', 'true');
  highlightProviderOption(Math.max(0, choices.indexOf(value)));
}

function chooseProviderOption(value) {
  const key = providerSelectTrigger.dataset.providerSelect;
  $('provider-' + key).value = value;
  $('provider-' + key + '-value').textContent = providerOptionLabel(value);
  if (key === 'protocol') updateProviderEndpointPlaceholders();
  closeProviderSelect(true);
}

$('providerFields').addEventListener('input', event => {
  if (event.target.id === 'provider-issuer') updateProviderEndpointPlaceholders();
});
$('providerFields').addEventListener('click', event => {
  const trigger = event.target.closest('[data-provider-select]');
  if (!trigger) return;
  if (providerSelectTrigger === trigger) closeProviderSelect();
  else openProviderSelect(trigger);
});
$('providerFields').addEventListener('keydown', event => {
  const trigger = event.target.closest('[data-provider-select]');
  if (!trigger) return;
  const isOpen = providerSelectTrigger === trigger;
  if (event.key === 'Tab') { closeProviderSelect(); return; }
  if (event.key === 'Escape' && isOpen) {
    event.preventDefault(); event.stopPropagation(); closeProviderSelect(true); return;
  }
  if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
    event.preventDefault();
    if (!isOpen) openProviderSelect(trigger);
    const count = $('providerSelectMenu').children.length;
    if (event.key === 'Home') highlightProviderOption(0);
    else if (event.key === 'End') highlightProviderOption(count - 1);
    else if (isOpen) highlightProviderOption(providerSelectIndex + (event.key === 'ArrowDown' ? 1 : -1));
    return;
  }
  if (isOpen && ['Enter', ' '].includes(event.key)) {
    event.preventDefault();
    chooseProviderOption($('providerSelectMenu').children[providerSelectIndex].dataset.value);
    return;
  }
  if (event.key.length === 1 && event.key !== ' ' && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    if (!isOpen) openProviderSelect(trigger);
    const now = Date.now();
    providerSelectSearch = (now - providerSelectSearchAt > 700 ? '' : providerSelectSearch) + event.key.toLowerCase();
    providerSelectSearchAt = now;
    const options = [...$('providerSelectMenu').children];
    const match = options.findIndex(option => option.textContent.trim().toLowerCase().startsWith(providerSelectSearch));
    if (match >= 0) highlightProviderOption(match);
  }
});
$('providerSelectMenu').addEventListener('click', event => {
  const option = event.target.closest('[role="option"]');
  if (option && providerSelectTrigger) chooseProviderOption(option.dataset.value);
});
document.addEventListener('pointerdown', event => {
  if (providerSelectTrigger && !providerSelectTrigger.contains(event.target) &&
      !$('providerSelectMenu').contains(event.target)) closeProviderSelect();
});
document.addEventListener('focusin', event => {
  if (providerSelectTrigger && event.target !== providerSelectTrigger &&
      !$('providerSelectMenu').contains(event.target)) closeProviderSelect();
});
$('providerFields').addEventListener('scroll', () => closeProviderSelect());
window.addEventListener('resize', () => closeProviderSelect());
$('providerDialog').addEventListener('close', () => closeProviderSelect());
$('providerDialog').addEventListener('cancel', event => {
  if (providerSelectTrigger) { event.preventDefault(); closeProviderSelect(true); }
});
// 高级区包含原生必填/URL 校验项，提交失败时先展开，浏览器才能定位并展示原因。
$('providerForm').addEventListener('invalid', event => {
  const advanced = event.target.closest('details');
  if (advanced) advanced.open = true;
}, true);

let providerTooltipTrigger = null;
let providerTooltipCloseTimer = null;

function closeProviderTooltip() {
  clearTimeout(providerTooltipCloseTimer);
  $('providerTooltip').hidden = true;
  $('providerRoomLimitsTooltip').hidden = true;
  providerTooltipTrigger = null;
}

function openProviderTooltip(trigger) {
  clearTimeout(providerTooltipCloseTimer);
  closeProviderSelect();
  providerTooltipTrigger = trigger;
  const dialog = trigger.closest('dialog') || $('providerDialog');
  const tooltip = $(dialog.id === 'providerRoomLimitsDialog' ? 'providerRoomLimitsTooltip' : 'providerTooltip');
  tooltip.textContent = t(trigger.dataset.providerHelp);
  tooltip.hidden = false;
  const rect = trigger.getBoundingClientRect();
  const bounds = dialog.getBoundingClientRect();
  const top = Math.max(8, bounds.top + 8);
  const bottom = Math.min(window.innerHeight - 8, bounds.bottom - 8);
  const height = tooltip.offsetHeight;
  const width = tooltip.offsetWidth;
  tooltip.style.left = Math.max(bounds.left + 8,
    Math.min(rect.left - 8, bounds.right - width - 8)) + 'px';
  const below = rect.bottom + 6;
  tooltip.style.top = Math.max(top,
    below + height <= bottom ? below : rect.top - height - 6) + 'px';
}

function providerTooltipContains(target) {
  return target && (providerTooltipTrigger?.contains(target) || $('providerTooltip').contains(target) ||
    $('providerRoomLimitsTooltip').contains(target));
}

// 提示层放在弹窗顶层，避免被表单滚动容器裁切；图标与提示之间移动时保持可读。
for (const dialog of [$('providerDialog'), $('providerRoomLimitsDialog')]) {
  dialog.addEventListener('pointerover', event => {
    if (providerTooltipContains(event.target)) clearTimeout(providerTooltipCloseTimer);
    const trigger = event.target.closest('[data-provider-help]');
    if (trigger && providerTooltipTrigger !== trigger) openProviderTooltip(trigger);
  });
  dialog.addEventListener('pointerout', event => {
    if (providerTooltipContains(event.target) && !providerTooltipContains(event.relatedTarget) &&
        document.activeElement !== providerTooltipTrigger) {
      providerTooltipCloseTimer = setTimeout(closeProviderTooltip, 120);
    }
  });
  dialog.addEventListener('focusin', event => {
    const trigger = event.target.closest('[data-provider-help]');
    if (trigger) openProviderTooltip(trigger);
  });
  dialog.addEventListener('focusout', event => {
    if (event.target === providerTooltipTrigger && !providerTooltipContains(event.relatedTarget)) {
      closeProviderTooltip();
    }
  });
  dialog.addEventListener('click', event => {
    const trigger = event.target.closest('[data-provider-help]');
    if (trigger) {
      // 说明图标不是 label 或 summary 的操作，点击不能误切开关、折叠高级区或提交。
      event.preventDefault();
      event.stopPropagation();
      openProviderTooltip(trigger);
    } else if (!providerTooltipContains(event.target)) closeProviderTooltip();
  });
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Escape' && providerTooltipTrigger) {
      // 说明层不消费 Esc，让浏览器继续执行 dialog 的默认关闭行为。
      closeProviderTooltip();
    }
  });
  dialog.addEventListener('close', () => closeProviderTooltip());
}
$('providerFields').addEventListener('scroll', () => closeProviderTooltip());
window.addEventListener('resize', () => closeProviderTooltip());
$('providerClose').onclick = () => $('providerDialog').close();
function editProviderRoomLimits(provider) {
  if (!provider) return;
  closeProviderTooltip();
  roomLimitsProvider = provider.id;
  $('providerRoomLimitsTitle').dataset.name = provider.name;
  $('providerRoomLimitsTitle').textContent = t('idpRoomLimitsTitle', {name: provider.name});
  $('providerPrivateRoomLimit').value = String(provider.roomLimits?.privateRooms ?? 1);
  $('providerPublicRoomLimit').value = String(provider.roomLimits?.publicRooms ?? 2);
  $('providerSubaccountsEnabled').checked = provider.subaccounts?.enabled ?? false;
  $('providerSubaccountLimit').value = String(provider.subaccounts?.limit ?? 1);
  $('providerSubaccountLimitField').hidden = !$('providerSubaccountsEnabled').checked;
  $('providerPortalLink').href = API.replace(/\/admin$/, '') + '/accounts';
  $('providerRoomLimitsError').textContent = '';
  delete $('providerRoomLimitsError').dataset.i18n;
  $('providerRoomLimitsDialog').showModal();
  // 不能让标题后的说明图标成为初始焦点，否则打开弹窗就会展开提示。
  $('providerPrivateRoomLimit').focus({preventScroll: true});
}
$('providerRoomLimitsClose').onclick = () => $('providerRoomLimitsDialog').close();
$('providerSubaccountsEnabled').onchange = () => {
  $('providerSubaccountLimitField').hidden = !$('providerSubaccountsEnabled').checked;
};
$('providerRoomLimitsForm').onsubmit = async event => {
  event.preventDefault();
  if ($('providerRoomLimitsSave').disabled || !roomLimitsProvider) return;
  const privateRooms = Number($('providerPrivateRoomLimit').value);
  const publicRooms = Number($('providerPublicRoomLimit').value);
  const subaccountsEnabled = $('providerSubaccountsEnabled').checked;
  const subaccountLimit = Number($('providerSubaccountLimit').value);
  if (![privateRooms, publicRooms, subaccountLimit].every(value => Number.isInteger(value) && value >= 0 && value <= 2147483647) ||
      !$('providerPrivateRoomLimit').value.trim() || !$('providerPublicRoomLimit').value.trim() ||
      !$('providerSubaccountLimit').value.trim()) {
    $('providerRoomLimitsError').dataset.i18n = 'idpRoomLimitsInvalid';
    $('providerRoomLimitsError').textContent = t('idpRoomLimitsInvalid');
    return;
  }
  const providerId = roomLimitsProvider;
  $('providerRoomLimitsSave').disabled = true;
  $('providerRoomLimitsError').textContent = '';
  delete $('providerRoomLimitsError').dataset.i18n;
  try {
    const updated = await api('/identity-providers/' + providerId + '/room-limits', {
      method: 'PUT', body: JSON.stringify({privateRooms, publicRooms, subaccountsEnabled, subaccountLimit}),
    });
    identityProviders = identityProviders.map(provider => provider.id === updated.id ? updated : provider);
    renderIdentityProviders();
    if (roomLimitsProvider === providerId) $('providerRoomLimitsDialog').close();
    banner(t('idpRoomLimitsSaved'), true);
  } catch (_) {
    $('providerRoomLimitsError').dataset.i18n = 'idpSaveError';
    $('providerRoomLimitsError').textContent = t('idpSaveError');
  } finally { $('providerRoomLimitsSave').disabled = false; }
};
$('newProvider').onclick = () => editProvider(null);
$('externalEnabled').onchange = async event => {
  const enabled = event.target.checked;
  try {
    await api('/identity-providers/settings', {method: 'PUT', body: JSON.stringify({enabled})});
    await loadIdentityProviders();
    await loadAccounts();
    banner(enabled ? t('idpTurnedOn') : t('idpTurnedOff'), true);
  } catch (_) { event.target.checked = !enabled; }
};
$('providers').onclick = async event => {
  const edit = event.target.closest('[data-edit-provider]');
  if (edit) { editProvider(identityProviders.find(p => p.id === edit.dataset.editProvider)); return; }
  const authorize = event.target.closest('[data-authorize-provider]');
  if (authorize) {
    editProviderRoomLimits(identityProviders.find(p => p.id === authorize.dataset.authorizeProvider)); return;
  }
  const remove = event.target.closest('[data-delete-provider]');
  if (!remove || !confirm(t('idpDeleteConfirm'))) return;
  try {
    await api('/identity-providers/' + remove.dataset.deleteProvider, {method: 'DELETE'});
    await loadIdentityProviders(); await loadAccounts();
  } catch (_) { /* api 已展示原因 */ }
};
$('providerForm').onsubmit = async event => {
  event.preventDefault();
  $('providerError').textContent = '';
  delete $('providerError').dataset.i18n;
  const payload = {};
  try {
    for (const [key, , kind] of providerFields) {
      const input = $('provider-' + key);
      if (kind === 'json') {
        try { payload[key] = JSON.parse(input.value); }
        catch (error) {
          const advanced = input.closest('details');
          if (advanced) advanced.open = true;
          input.focus();
          throw error;
        }
      } else {
        payload[key] = kind === 'checkbox' ? input.checked : key === 'clientSecret' ? input.value : input.value.trim();
      }
    }
    if (!payload.clientSecret && !payload.clearSecret) delete payload.clientSecret;
    if (payload.clearSecret) payload.clientSecret = '';
    delete payload.clearSecret;
    $('providerSave').disabled = true;
    await api('/identity-providers' + (editingProvider ? '/' + editingProvider : ''), {
      method: editingProvider ? 'PUT' : 'POST', body: JSON.stringify(payload),
    });
    $('providerDialog').close();
    await loadIdentityProviders(); await loadAccounts();
    banner(t('idpSaved'), true);
  } catch (error) {
    const key = error instanceof SyntaxError ? 'idpJsonError' : 'idpSaveError';
    $('providerError').dataset.i18n = key;
    $('providerError').textContent = t(key);
  } finally { $('providerSave').disabled = false; }
};
