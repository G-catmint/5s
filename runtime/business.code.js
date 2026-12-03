// Business identifiers from the recorded public Wego bundle, independent of the challenge VM.
// Source: main.465e2bba.bundle.js, SHA256 c4d861c0c29acadff15ddb3177e65cc8f7b2cb70af12bcf93db36ed2ff97f6e3.
// Modules: 62674 (UUID/client/session), 60235 (bucketing), 76403 (JSON storage),
// 79673 (cookie helpers), 23565 (Genzo selector), 12836 (storage key names).
// Only current input state, current clock and native cryptographic randomness are used.
const path = require('node:path');
const { webcrypto } = require('node:crypto');

// ===== 00 rtproxy / log / native protection =====
process.env.PROXYLOG_PATH = path.resolve(__dirname, '../live/business.proxylog.jsonl');
require('../assets/rtproxy.js');
const { rtwatch, rt_log, fun_to_native } = global;

function protect(object) {
    for (const descriptor of Object.values(Object.getOwnPropertyDescriptors(object))) {
        for (const fn of [descriptor.value, descriptor.get, descriptor.set]) {
            if (typeof fn === 'function') fun_to_native(fn);
        }
    }
    return object;
}

function get_business_context(input) {
    const currentUrl = new URL(input.url);
    if (currentUrl.protocol !== 'https:' || currentUrl.hostname !== 'www.wego.com') {
        throw new Error('Business runtime requires the current Wego HTTPS page URL');
    }
    const cookieJar = (input.cookies || []).map(cookie => ({ ...cookie }));
    const cookieWrites = [];
    const storage = new Map(Object.entries(input.localStorage || {}));
    const events = [];

    // ===== location 区 =====
    const location = rtwatch(protect({
        get hostname() { return currentUrl.hostname; },
        get search() { return currentUrl.search; },
    }), 'business.location');

    // ===== storage 区 =====
    const localStorage = rtwatch(protect({
        getItem: function getItem(key) { rt_log('business.localStorage.getItem', key); return storage.has(String(key)) ? storage.get(String(key)) : null; },
        setItem: function setItem(key, value) { rt_log('business.localStorage.setItem', key, value); storage.set(String(key), String(value)); },
        removeItem: function removeItem(key) { rt_log('business.localStorage.removeItem', key); storage.delete(String(key)); },
    }), 'business.localStorage');

    // ===== document 区 / cookie 与事件宿主 =====
    const document = rtwatch(protect({
        get cookie() {
            const now = Date.now() / 1000;
            return cookieJar.filter(cookie => {
                const domain = (cookie.domain || currentUrl.hostname).replace(/^\./, '');
                return !cookie.httpOnly && (!cookie.expires || cookie.expires > now) &&
                    (currentUrl.hostname === domain || currentUrl.hostname.endsWith('.' + domain)) &&
                    currentUrl.pathname.startsWith(cookie.path || '/');
            }).map(cookie => cookie.name + '=' + cookie.value).join('; ');
        },
        set cookie(raw) {
            rt_log('business.document.cookie.set', raw);
            const parts = String(raw).split(';').map(part => part.trim());
            const split = parts[0].indexOf('=');
            if (split < 1) throw new Error('Invalid cookie assignment');
            const cookie = { name: parts[0].slice(0, split), value: parts[0].slice(split + 1),
                domain: currentUrl.hostname, path: '/', secure: false, httpOnly: false };
            for (const part of parts.slice(1)) {
                const at = part.indexOf('=');
                const key = (at < 0 ? part : part.slice(0, at)).toLowerCase();
                const value = at < 0 ? '' : part.slice(at + 1);
                if (key === 'domain' || key === 'path') cookie[key] = value;
                else if (key === 'secure') cookie.secure = true;
                else if (key === 'samesite') cookie.sameSite = value;
                else if (key === 'expires') cookie.expires = Date.parse(value) / 1000;
            }
            const index = cookieJar.findIndex(old => old.name === cookie.name &&
                (old.domain || currentUrl.hostname).replace(/^\./, '') === cookie.domain.replace(/^\./, '') &&
                (old.path || '/') === cookie.path);
            if (index < 0) cookieJar.push(cookie); else cookieJar[index] = cookie;
            cookieWrites.push(cookie);
        },
        dispatchEvent: function dispatchEvent(event) { rt_log('business.document.dispatchEvent', event.type); events.push(event.type); return true; },
    }), 'business.document');

    // ===== window 区 =====
    const crypto = webcrypto;
    const window = rtwatch(protect({ location, localStorage }), 'business.window');

    // ===== navigator 区 =====
    // No witnessed business selector dependency; no navigator fields are fabricated.
    // ===== screen 区 =====
    // No witnessed business selector dependency.
    // ===== history 区 =====
    // No history mutation in this business entry.
    // ===== performance 区 =====
    // Identifiers use current Date.now/native crypto; no historical timing is loaded.
    // ===== 事件 / Worker / 异步区 =====
    // document.dispatchEvent above records actual initialization events; no synthetic user activity.
    // ===== canvas / WebGL / audio 区 =====
    // No dependency in these original business modules.
    // ===== network / fetch / XHR / URL / Blob 区 =====
    // Python owns HTTP; initResponse contains only this run's current response.
    // ===== 构造器 / 原型链 / native 外观收口区 =====
    // Host methods alone are protected by fun_to_native; original business functions are not.
    // ===== window/globalThis 绑定区 =====
    // Business functions close over the explicit window/document/crypto hosts above.

    // 目标js
    // ===== 05 original cookie/storage helper logic =====
    // main line 14:22355, module 79673. Statements retained from the source.
    const cookies = (() => {
        function n(e,t,r,n,a){var o;let i,s=`${e}=${t}; domain=${(i=(o=window.location.hostname).match(/[\w-]+\.((com?\.?)?(\w+)?)$/i))?i[0]:o}; path=/;`;if(void 0!==r){let e=new Date(r);s=`${s} expires=${e.toUTCString()};`}void 0!==n&&(s=`${s} samesite=${n};`),a&&(s=`${s} secure`),document.cookie=s}
        function a(e){let t=document.cookie.split('; ').find(t=>t.startsWith(`${e}=`));if(t)return t.split('=')[1]}
        return { Ri:a, q5:n };
    })();
    // main line 14:41136, module 76403. JSON storage is distinct from the HttpOnly cookie.
    const store = (() => {
        let n=(e,t)=>{try{window.localStorage.setItem(e,JSON.stringify(t))}catch(e){}},a=e=>{try{let t=window.localStorage.getItem(e);if(t)return JSON.parse(t)}catch(e){}return null};
        return { cJ:n, LQ:a };
    })();

    // ===== 06 original UUID logic =====
    // main line 14:38369, module 62674. Native crypto.randomUUID, else RFC4122 v4.
    const uuid = (() => {
        let n,c='u'>typeof crypto&&crypto.randomUUID&&crypto.randomUUID.bind(crypto),u=new Uint8Array(16),d=[];
        for(let e=0;e<256;++e)d.push((e+256).toString(16).slice(1));
        let f=function(e,t,r){if(c&&!t&&!e)return c();let a=(e=e||{}).random??e.rng?.()??function(){if(!n){if('u'<typeof crypto||!crypto.getRandomValues)throw Error('crypto.getRandomValues() not supported');n=crypto.getRandomValues.bind(crypto)}return n(u)}();if(a.length<16)throw Error('Random bytes length must be >= 16');if(a[6]=15&a[6]|64,a[8]=63&a[8]|128,t){if((r=r||0)<0||r+16>t.length)throw RangeError(`UUID byte range ${r}:${r+15} is out of buffer bounds`);for(let e=0;e<16;++e)t[r+e]=a[e];return t}return function(e,t=0){return(d[e[t+0]]+d[e[t+1]]+d[e[t+2]]+d[e[t+3]]+'-'+d[e[t+4]]+d[e[t+5]]+'-'+d[e[t+6]]+d[e[t+7]]+'-'+d[e[t+8]]+d[e[t+9]]+'-'+d[e[t+10]]+d[e[t+11]]+d[e[t+12]]+d[e[t+13]]+d[e[t+14]]+d[e[t+15]]).toLowerCase()}(a)};
        return f;
    })();

    // ===== 07 client/session initialization and bucketing state =====
    let clientId = cookies.Ri('wego_analytics_client_id');
    let sessionId = cookies.Ri('wego_analytics_client_session_id');
    const mintBeforeInit = input.action === 'bootstrap' && clientId === undefined;
    const sources = { clientId:'current cookie', sessionId:'current cookie' };
    if (input.action === 'bootstrap') {
        // 62674.rv: the same client cookie selection and 2-year persistence.
        const e=Date.now(),t=cookies.Ri('wego_analytics_client_id'),h=new Date(e+63072e6),r=uuid();
        cookies.q5('wego_analytics_client_id',t??r,h.getTime(),'lax',!0);
        if (void 0===t) document.dispatchEvent(new CustomEvent('newWegoClient',{detail:{wegoAnalyticsClientId:r}}));
        clientId=t??r;
        sources.clientId = t === undefined ? 'current crypto UUID; module 62674' : 'current cookie';
        const n=cookies.Ri('wego_analytics_client_session_id'),p=new Date(e+18e5);
        const s=(new URLSearchParams(window.location.search).get('session_id')||cookies.Ri('wego_analytics_client_session_id'))??uuid();
        cookies.q5('wego_analytics_client_session_id',s,p.getTime(),'lax',!0);
        if (void 0===n) document.dispatchEvent(new CustomEvent('newWegoSession',{detail:{wegoAnalyticsClientSessionId:s}}));
        sessionId=s;
        sources.sessionId = new URLSearchParams(window.location.search).get('session_id') ? 'current URL session_id' : n === undefined ? 'current crypto UUID; module 62674' : 'current cookie';
        const l=cookies.Ri('wego_visits_cnt'),m=new Date(e+63072e6);
        cookies.q5('wego_visits_cnt',l?(parseInt(l,10)+1).toString():'1',m.getTime(),'lax',!0);
        const c=cookies.Ri('wego_ts_code'),u=new Date(e+2592e6),d=new URLSearchParams(window.location.search).get('ts_code');
        if (c||d) cookies.q5('wego_ts_code',d??c,u.getTime(),'lax',!0);
    }
    // 60235: original validation, mint and persist expressions. No old identifiers.
    const m='0123456789abcdefghijklmnopqrstuvwxyz',g=/^[0-9a-z]+_[0-9A-Za-z._-]+$/;
    const valid=e=>'string'==typeof e&&e.length<=255&&g.test(e);
    const mint=e=>{if(e)return`${Array.from(crypto.getRandomValues(new Uint8Array(12)),e=>m[e%m.length]).join('')}_${e}`};
    let bucketingId=store.LQ('wego_bucketing_id');
    if (!valid(bucketingId)) {
        if (bucketingId !== null) window.localStorage.removeItem('wego_bucketing_id');
        bucketingId=null;
    }
    const fromServer=input.initResponse?.data?.bucketingId;
    if (valid(fromServer)) { bucketingId=fromServer; sources.bucketingId='current init response'; }
    else if (!bucketingId && clientId && (mintBeforeInit || input.action !== 'bootstrap')) { bucketingId=mint(clientId); sources.bucketingId='current crypto bytes + current clientId; module 60235'; }
    else sources.bucketingId='current localStorage';
    if (bucketingId) {
        store.cJ('wego_bucketing_id',bucketingId);
        if (cookies.Ri('wego_bucketing_id') !== bucketingId) cookies.q5('wego_bucketing_id',bucketingId,Date.now()+63072e6,'lax',!0);
    }

    // ===== 08 original Genzo header selector =====
    // main line 14:213716, module 23565.U. The fallback is a source-code constant,
    // not a recorded successful token. Server identifiers enter current localStorage
    // through module 51576's response-header update, implemented by the HTTP owner.
    const genzoIdentifierId = (() => {
        const n=store,a={Ge:'genzoIdentifierId'};
        function o(){return(0,n.LQ)(a.Ge)||'00000000-0000-0000-0000-900000000000'}
        return o();
    })();
    sources.genzoIdentifierId = store.LQ('genzoIdentifierId') ? 'current localStorage JSON value' : 'module 23565 fixed initial sentinel';
    if (!clientId || !sessionId || (!bucketingId && input.action !== 'bootstrap')) throw new Error('Current business state is incomplete; bootstrap must run first');
    return { status:'ok', business_context:{clientId,sessionId,bucketingId,genzoIdentifierId},
        cookies:cookieWrites, localStorage:Object.fromEntries(storage), sources, events };
}

module.exports = { get_business_context };
if (require.main === module) {
    let input='';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', chunk => input += chunk);
    process.stdin.on('end', () => {
        try { process.stdout.write(JSON.stringify(get_business_context(JSON.parse(input)))+'\n'); }
        catch (error) { process.stdout.write(JSON.stringify({status:'runtime_gap',error:{name:error.name,message:error.message}})+'\n'); process.exitCode=2; }
    });
}
