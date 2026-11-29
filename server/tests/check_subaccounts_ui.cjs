// 不启动浏览器，验证管理页认证、CSRF、翻译和客户端唤回不会离开管理页。
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assert = require('node:assert/strict');
const {setImmediate: tick} = require('node:timers/promises');
const config = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = fs.readFileSync(path.join(__dirname, '../app/web/subaccounts.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../app/web/subaccounts.html'), 'utf8');
for (const match of html.matchAll(/data-(?:t|title|placeholder)="([\w_]+)"/g)) assert(config.messages[match[1]], match[1]);
const elements = new Map(), calls = [], frames = [], tabs = [];
const $ = id => {
  if (!elements.has(id)) elements.set(id, {value:'',textContent:'',innerHTML:'',hidden:false,disabled:false,open:false,
    dataset:{},addEventListener(){},querySelectorAll(){return [];},focus(){},showModal(){this.open=true;},close(){this.open=false;},setAttribute(key,value){this[key]=value;}});
  return elements.get(id);
};
let authenticated = false, allowOpen = false, allowPopup = true;
const owner = {username:'Main',provider:'Issuer',count:0,limit:2,enabled:true,csrf:'browser-csrf',passwordMinimum:8,clientReturn:''};
const context = vm.createContext({CONFIG:config, URL, URLSearchParams,
  window:{open(url){tabs.push(url); return allowPopup ? {} : null;}},
  document:{getElementById:$,querySelectorAll:()=>[],addEventListener(){},documentElement:{dataset:{}},
    createElement:()=>({remove(){}}),body:{appendChild(frame){frames.push(frame);}}},
  navigator:{language:'en'},localStorage:{getItem(){return null;},setItem(){}},
  location:{href:'https://service/accounts',assign(value){this.href=value;}},matchMedia:()=>({matches:false}),
  setTimeout:callback=>callback(),requestAnimationFrame:callback=>callback(),confirm:()=>allowOpen,
  fetch:async(url,options)=>{
    calls.push({url,options});
    const status = url.endsWith('/session') && !authenticated ? 401 : 200;
    const data=url.endsWith('/providers')?{items:[{id:'issuer',name:'Issuer',iconUrl:''}]}:
      url.includes('/login/')?{authorizationUrl:'https://service/auth/browser'}:
      url.endsWith('/session')?(authenticated?owner:{message:'login required'}):
      {items:[],total:0};
    return {status,ok:status===200,json:async()=>data};
  },
});
vm.runInContext(source, context);
(async()=>{
  await tick(); await tick();
  assert.equal($('login').hidden,false);
  assert.equal($('panel').hidden,true);
  assert($('providers').innerHTML.includes('data-provider="issuer"'));
  const loginButton={dataset:{provider:'issuer'},disabled:false};
  await $('providers').onclick({target:{closest:()=>loginButton}});
  assert.equal(context.location.href,'https://service/auth/browser');
  assert.equal(calls.at(-1).options.method,'POST');
  assert.equal(calls.at(-1).options.headers['X-OmiocLink-Request'],'1');
  authenticated=true;
  vm.runInContext('busy=false',context);
  await vm.runInContext('load()',context);
  assert.equal($('panel').hidden,false);
  for(const language of ['zh','en','ja','ko']){
    vm.runInContext(`lang='${language}'; translate()`,context);
    assert($('quota').textContent.includes('0 / 2'));
  }
  await vm.runInContext(`current.clientReturn='http://127.0.0.1:12345/oauth/complete?session=x&completion=y'; openApp()`,context);
  assert.equal(tabs.length,0,'拒绝唤回时不能把凭证交给客户端');
  allowOpen=true;
  const before=context.location.href;
  await vm.runInContext('openApp()',context);
  assert.equal(tabs.length,1,'桌面唤回要在新标签页里做顶层跳转');
  assert.equal(tabs[0],'http://127.0.0.1:12345/oauth/complete?session=x&completion=y');
  assert.equal(context.location.href,before,'桌面唤回必须保留管理页');
  await vm.runInContext(`current.clientReturn='https://evil.example/complete'; openApp()`,context);
  assert.equal(tabs.length,1);
  assert.equal(context.location.href,before);
  // 弹窗被拦截时退回同标签跳转：旧版就是这么跳的，登录照样能完成
  allowPopup=false;
  await vm.runInContext(`current.clientReturn='http://127.0.0.1:12345/oauth/complete?session=x&completion=y'; openApp()`,context);
  assert.equal(context.location.href,'http://127.0.0.1:12345/oauth/complete?session=x&completion=y','弹窗被拦时必须退回顶层跳转');
  allowPopup=true;
  await vm.runInContext(`current.clientReturn='omioclink://oauth/complete?session=x&completion=y'; openApp()`,context);
  assert(context.location.href.startsWith('omioclink:'));
  $('username').value='child';$('displayName').value='Child';$('password').value='secret-password';
  await $('form').onsubmit({preventDefault(){}});
  const create=calls.find(call=>call.url.endsWith('/subaccounts')&&call.options.method==='POST');
  assert.equal(create.options.headers['X-CSRF-Token'],'browser-csrf');
  assert(!create.options.headers.Authorization);
  const originalFetch=context.fetch;
  let finishList;
  context.fetch=async(url,options)=>url.includes('/subaccounts?')?
    new Promise(resolve=>{finishList=resolve;}):originalFetch(url,options);
  const pendingLoad=vm.runInContext('load()',context);
  await tick();
  assert.equal(typeof finishList,'function');
  await $('logout').onclick();
  finishList({status:200,ok:true,json:async()=>({items:[{id:1,username:'old tenant',displayName:'Old',disabled:false}],total:1})});
  await pendingLoad;
  assert.equal($('panel').hidden,true,'退出后在途列表不能重新显示租户数据');
  assert.equal($('rows').innerHTML,'');
  assert.equal(vm.runInContext('current',context),null);
  console.log('PASS: portal languages, login gate, CSRF, app return and logout race');
})().catch(error=>{console.error(error);process.exitCode=1;});
