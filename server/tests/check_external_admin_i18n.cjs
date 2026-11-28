// 不启动浏览器，检查四语渲染和语言切换时的输入保留，防止新增字段漏翻。
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const page = fs.readFileSync(path.join(root, 'app/web/admin.html'), 'utf8');
const source = fs.readFileSync(path.join(root, 'app/web/external-auth.js'), 'utf8');
const script = page.split('<script>')[1].split('</script>')[0];
const dictionaries = script.slice(script.indexOf('const I18N ='), script.indexOf('const LANG_KEY'));
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, {
    id, innerHTML: '', textContent: '', value: '', placeholder: '', scrollTop: 0,
    dataset: {}, style: {}, hidden: false, open: false, listeners: {},
    offsetHeight: 90, offsetWidth: 312,
    addEventListener(type, callback) { (this.listeners[type] ??= []).push(callback); },
    dispatch(type, event) { for (const listener of this.listeners[type] ?? []) listener(event); },
    setAttribute(key, value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    showModal() {
      this.open = true;
      const autofocus = $('providerFields').innerHTML.match(/<input\b[^>]*id="([^"]+)"[^>]*\bautofocus\b/);
      // 模拟浏览器优先 autofocus，否则聚焦标题后的首个说明按钮。
      const initial = autofocus ? $(autofocus[1]) : $('provider-title-info');
      if (!autofocus) initial.dataset.providerHelp = 'idpIntro';
      initial.focus();
    },
    focus() { context.document.activeElement = this; $('providerDialog').dispatch('focusin', {target: this}); },
    close() { this.open = false; this.dispatch('close', {}); },
    querySelectorAll() { return []; }, contains(target) { return target === this; },
    closest(selector) { return selector === '[data-provider-help]' && this.dataset.providerHelp ? this : null; },
    getBoundingClientRect() { return {left: 400, right: 1180, top: 100, bottom: 800}; },
  });
  return elements.get(id);
};
const context = vm.createContext({
  $, location: {origin: 'https://example.test'}, API: '/api/v1/admin',
  document: {addEventListener() {}}, window: {addEventListener() {}, innerHeight: 900},
  setTimeout, clearTimeout,
  state: {accounts: {page: 1, loaded: true}},
  pagesOf() { return 1; }, renderPager() {}, bindAccountActions() {}, loadAccounts() {},
  esc: value => String(value).replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char])),
});
vm.runInContext(script.slice(script.indexOf('const ICON ='), script.indexOf('const I18N =')) + dictionaries + String.raw`
let lang = 'zh';
function t(key, params = {}) {
  assertKey(key);
  return I18N[lang][key].replace(/\{(\w+)\}/g, (_, name) => params[name] ?? '{' + name + '}');
}
function assertKey(key) { if (!(key in I18N[lang])) throw Error(lang + ': ' + key); }
`, context);
vm.runInContext(source, context);
vm.runInContext(script.slice(script.indexOf('function renderAccounts(data)'),
  script.indexOf('function bindAccountActions()')), context);
const locales = ['zh', 'en', 'ja', 'ko'];
const dictionary = vm.runInContext('I18N', context);
const keys = Object.keys(dictionary.zh).filter(key => key.startsWith('idp'));
const accountMessageKeys = ['accountsEmptyTitle', 'accountsEmptyBody',
  'accountsEmptySearchTitle', 'accountsEmptySearchBody'];
assert(keys.length > 70);
for (const key of [...keys, ...accountMessageKeys]) {
  const params = text => [...text.matchAll(/\{(\w+)\}/g)].map(match => match[1]).sort();
  for (const locale of locales) {
    const text = dictionary[locale][key];
    assert.equal(typeof text, 'string', `${locale}: ${key}`);
    assert(text.trim(), `${locale}: ${key}`);
    assert(!/[。.．]$/.test(text), `${locale}: ${key}: terminal period`);
    assert(!text.includes('。'), `${locale}: ${key}: sentence period`);
    assert.deepEqual(params(text), params(dictionary.zh[key]), `${locale}: ${key}: placeholders`);
  }
}
const staticKeys = [...page.matchAll(/data-i18n(?:-aria|-placeholder|-title)?="(idp\w+)"/g)].map(match => match[1]);
for (const key of staticKeys) assert(keys.includes(key), key);

for (const locale of locales) {
  context.currentLocale = locale;
  vm.runInContext('lang = currentLocale', context);
  context.permissionFixture = {id: 'permission-provider', name: '<Provider>', protocol: 'oidc',
    enabled: true, roomLimits: {privateRooms: 4, publicRooms: 7}};
  vm.runInContext('editProviderRoomLimits(permissionFixture)', context);
  assert.equal($('providerPrivateRoomLimit').value, '4');
  assert.equal($('providerPublicRoomLimit').value, '7');
  assert.equal($('providerSubaccountsEnabled').checked, false);
  assert.equal($('providerSubaccountLimitField').hidden, true);
  $('providerSubaccountsEnabled').checked = true;
  $('providerSubaccountsEnabled').onchange();
  assert.equal($('providerSubaccountLimitField').hidden, false);
  $('providerSubaccountLimit').value = '5';
  assert.equal(context.document.activeElement, $('providerPrivateRoomLimit'));
  assert.equal($('providerRoomLimitsTooltip').hidden, true);
  assert.equal($('providerRoomLimitsTitle').textContent,
    dictionary[locale].idpRoomLimitsTitle.replace('{name}', '<Provider>'));
  const permissionHelp = $('permission-info');
  permissionHelp.dataset.providerHelp = 'idpRoomLimitsHelp';
  permissionHelp.closest = selector => selector === 'dialog' ? $('providerRoomLimitsDialog') :
    selector === '[data-provider-help]' ? permissionHelp : null;
  $('providerRoomLimitsDialog').dispatch('pointerover', {target: permissionHelp});
  assert.equal($('providerRoomLimitsTooltip').hidden, false);
  assert.equal($('providerRoomLimitsTooltip').textContent, dictionary[locale].idpRoomLimitsHelp);
  let permissionEscapePrevented = false;
  $('providerRoomLimitsDialog').dispatch('keydown', {key: 'Escape',
    preventDefault() { permissionEscapePrevented = true; }});
  assert.equal(permissionEscapePrevented, false);
  assert.equal($('providerRoomLimitsTooltip').hidden, true);
  $('providerPrivateRoomLimit').value = '6';
  vm.runInContext('redrawIdentityTexts()', context);
  assert.equal($('providerPrivateRoomLimit').value, '6', 'Language redraw must preserve permissions');
  assert.equal($('providerSubaccountLimit').value, '5');
  assert.equal($('providerSubaccountsEnabled').checked, true);
  $('providerRoomLimitsClose').onclick();
  assert.equal($('providerRoomLimitsDialog').open, false);
  vm.runInContext(`identityProviders = [permissionFixture]; renderIdentityProviders()`, context);
  const providerRow = $('providers').innerHTML;
  assert(providerRow.indexOf('data-edit-provider') < providerRow.indexOf('data-authorize-provider'));
  assert(providerRow.indexOf('data-authorize-provider') < providerRow.indexOf('data-delete-provider'));
  assert(providerRow.includes(`aria-label="${dictionary[locale].idpAuthorize}"`));
  for (const provider of [null, {id: 'test', name: '<user-name>', hasSecret: true}]) {
    context.fixture = provider;
    vm.runInContext('editProvider(fixture)', context);
    assert.equal(context.document.activeElement, $('provider-name'));
    assert.equal($('providerTooltip').hidden, true, 'Opening a form must not display help automatically');
    const markup = $('providerFields').innerHTML;
    const fieldKeys = vm.runInContext('providerFields.map(field => field[0])', context);
    for (const key of fieldKeys) assert.equal(markup.split(`id="provider-${key}"`).length - 1, 1, key);
    assert(!/idp[A-Z]\w*/.test(markup.replace(/data-[\w-]+="[^"]*"/g, '')), 'Translation key leaked');
    assert(markup.includes(dictionary[locale].idpSectionSecurity));
    assert(markup.includes(dictionary[locale].idpHelpSecret));
    assert.equal((markup.match(/class="provider-info"/g) || []).length, 9);
    assert(!markup.includes('class="provider-help"'), 'Field descriptions should not occupy a separate row');
    assert(markup.includes(`aria-label="${dictionary[locale].idpHelpAria}"`));
  }
  $('provider-clientSecret').value = '  keep-secret  ';
  $('provider-name').value = 'Edited name';
  $('provider-protocol').value = 'oauth2';
  vm.runInContext('redrawIdentityTexts()', context);
  assert.equal($('provider-clientSecret').value, '  keep-secret  ');
  assert.equal($('provider-name').value, 'Edited name');
  assert.equal($('provider-authorizationEndpoint').placeholder, dictionary[locale].idpPlaceholderAuthorization);
  $('provider-protocol').value = 'oidc';
  $('provider-issuer').value = 'https://issuer.test/';
  vm.runInContext('updateProviderEndpointPlaceholders()', context);
  assert($('provider-discoveryUrl').placeholder.includes('https://issuer.test/.well-known/openid-configuration'));

  const helpTrigger = $('test-info');
  helpTrigger.dataset.providerHelp = 'idpHelpSecret';
  helpTrigger.getBoundingClientRect = () => ({left: 1100, right: 1120, top: 720, bottom: 740});
  $('providerDialog').dispatch('focusin', {target: helpTrigger});
  assert.equal($('providerTooltip').textContent, dictionary[locale].idpHelpSecret);
  assert.equal($('providerTooltip').hidden, false);
  assert(parseFloat($('providerTooltip').style.left) + 312 <= 1180);
  assert(parseFloat($('providerTooltip').style.top) + 90 <= 800);
  let prevented = false;
  $('providerDialog').dispatch('keydown', {key: 'Escape',
    preventDefault() { prevented = true; }, stopPropagation() {}});
  assert.equal(prevented, false, 'A tooltip must not consume Escape or require a second press to close the dialog');
  assert.equal($('providerTooltip').hidden, true);
  $('providerDialog').dispatch('cancel', {preventDefault() { prevented = true; }});
  if (!prevented) $('providerDialog').close();
  assert.equal($('providerDialog').open, false, 'One Escape should allow the browser to close the dialog');
  $('providerDialog').showModal();
  prevented = false;
  $('providerDialog').dispatch('click', {target: helpTrigger,
    preventDefault() { prevented = true; }, stopPropagation() {}});
  assert(prevented, 'Help clicks must not submit, toggle a switch or fold advanced settings');
  assert.equal($('providerTooltip').hidden, false);
  vm.runInContext('redrawIdentityTexts()', context);
  assert.equal($('providerTooltip').hidden, true);

  $('registrationToggle').checked = true;
  vm.runInContext(`
    externalEnabled = true;
    identityProviders = [{id: 'external', name: 'Test provider', protocol: 'oidc', enabled: true}];
    accountSource = 'external';
    state.accounts.query = '';
    renderAccountSources();
    renderAccounts({items: [], total: 0});
  `, context);
  assert.equal($('registrationControl').style.display, 'none');
  assert.equal($('newUserBtn').style.display, 'none');
  assert($('users').innerHTML.includes(context.esc(dictionary[locale].idpUsersEmptyBody)));
  assert(!$('users').innerHTML.includes(context.esc(dictionary[locale].accountsEmptyBody)));
  vm.runInContext(`state.accounts.query = 'missing'; renderAccounts({items: [], total: 0})`, context);
  assert($('users').innerHTML.includes(context.esc(dictionary[locale].accountsEmptySearchBody)));
  vm.runInContext(`
    accountSource = 'builtin'; state.accounts.query = '';
    renderAccountSources(); renderAccounts({items: [], total: 0});
  `, context);
  assert.equal($('registrationControl').style.display, '');
  assert.equal($('newUserBtn').style.display, '');
  assert.equal($('registrationToggle').checked, true, 'Switching sources must not change registration policy');
  assert($('users').innerHTML.includes(context.esc(dictionary[locale].accountsEmptyBody)));
}
// 授权走独立接口，只提交两种额度，不能回写认证配置或清除已有 Secret。
(async () => {
  const calls = [];
  context.api = async (url, options) => {
    calls.push({url, ...options});
    return {...context.permissionFixture, roomLimits: JSON.parse(options.body)};
  };
  context.banner = () => {};
  vm.runInContext('editProviderRoomLimits(permissionFixture)', context);
  $('providerPrivateRoomLimit').value = '0';
  $('providerPublicRoomLimit').value = '9';
  await $('providerRoomLimitsForm').onsubmit({preventDefault() {}});
  assert.equal(calls[0].url, '/identity-providers/permission-provider/room-limits');
  assert.equal(calls[0].method, 'PUT');
  assert.deepEqual(JSON.parse(calls[0].body), {privateRooms: 0, publicRooms: 9,
    subaccountsEnabled: false, subaccountLimit: 1});
  assert.equal($('providerRoomLimitsDialog').open, false);
  assert.equal($('providerRoomLimitsSave').disabled, false);
  for (const invalid of ['', '-1', '1.5', '2147483648']) {
    vm.runInContext('editProviderRoomLimits(permissionFixture)', context);
    $('providerPrivateRoomLimit').value = invalid;
    await $('providerRoomLimitsForm').onsubmit({preventDefault() {}});
    assert.equal(calls.length, 1);
    assert.equal($('providerRoomLimitsError').textContent, dictionary.ko.idpRoomLimitsInvalid);
  }
  console.log(`PASS: ${keys.length} admin messages in four languages; forms, tooltips, account sources and room permissions`);
})().catch(error => { console.error(error); process.exitCode = 1; });
