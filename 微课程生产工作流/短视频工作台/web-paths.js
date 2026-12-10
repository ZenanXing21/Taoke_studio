const base = new URL('.', import.meta.url).pathname;
export const studioSpace = new URLSearchParams(globalThis.location?.search || '').get('space') || '';
const cookieCsrf = () => globalThis.document?.cookie.match(/(?:^|;\s*)__Host-studio-csrf=([A-Za-z0-9_-]{43})(?:;|$)/)?.[1];
const pageCsrf = cookieCsrf();
const authEvents = globalThis.window && window === window.top && typeof BroadcastChannel === 'function'
  ? new BroadcastChannel('taoke-studio:auth') : null;
authEvents?.addEventListener('message',event=>{
  if(event.data==='signed-out'&&!cookieCsrf())location.replace(studioPath('/login'));
});
globalThis.window?.addEventListener('pageshow', event => {
  if (event.persisted && pageCsrf !== cookieCsrf()) location.reload();
});
let accountId = '';

export function setStudioAccount(account) {
  accountId = account?.id ? account.id + (studioSpace ? ':' + studioSpace : '') : '';
}
export const studioAccount = () => accountId;
export const chatScopeKey = id => 'taoke-studio:editor-chat-scope:' + (accountId ? accountId + ':' : '') + id;

export function checkStudioSession(status) {
  if (status !== 401) return;
  const next = '/' + location.pathname.slice(base.length) + location.search;
  window.top.location.assign(studioPath('/login?' + new URLSearchParams({next})));
}

export function studioCsrf() {
  return pageCsrf;
}

export async function studioFetch(url, options) {
  const headers = new Headers(options?.headers);
  if (pageCsrf) headers.set('X-Studio-CSRF', pageCsrf);
  const response = await fetch(url, {...options, headers});
  checkStudioSession(response.status);
  return response;
}

export async function signOutStudio() {
  const token = cookieCsrf();
  const headers = {'Content-Type':'application/json'};
  if (token) headers['X-Studio-CSRF'] = token;
  const response = await fetch(studioPath('/api/auth/logout'), {method:'POST', headers, body:'{}'});
  if (!response.ok) throw Error((await response.json()).error || '退出 Studio 失败');
  authEvents?.postMessage('signed-out');
  window.top.location.replace(studioPath('/login'));
}

export function newId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
}

export function studioPath(path) {
  if (!path?.startsWith('/') || path.startsWith('//')) return path;
  const resolved=path.startsWith(base)?path:base+path.slice(1);
  if(!studioSpace)return resolved;
  const url=new URL(resolved,location.origin);
  const route='/' + url.pathname.slice(base.length);
  if(route==='/'||route==='/editor'||route.startsWith('/api/')||route.startsWith('/media/')||
      route.startsWith('/preview/')||route.startsWith('/export/')||route.startsWith('/review-asset/')){
    if(!url.searchParams.has('space'))url.searchParams.set('space',studioSpace);
  }
  return url.pathname+url.search+url.hash;
}
