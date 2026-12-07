// Pure checks for John addresses. No I/O here, so `node john.test.js` can run them.
'use strict';

/** True for a dotted IPv4 address in 10/8, 172.16/12 or 192.168/16, nothing else. */
function isPrivateIPv4(host) {
  if (typeof host !== 'string' || !/^\d{1,3}(\.\d{1,3}){3}$/.test(host)) return false;
  const p = host.split('.').map(Number);
  if (p.some((n, i) => n > 255 || String(n) !== host.split('.')[i])) return false;
  return p[0] === 10 || (p[0] === 172 && p[1] >= 16 && p[1] <= 31) || (p[0] === 192 && p[1] === 168);
}

function isPort(port) {
  return Number.isInteger(port) && port > 0 && port < 65536;
}

/** "ip:port" when both are acceptable, else null. */
function hostPort(ip, port) {
  return isPrivateIPv4(ip) && isPort(port) ? `${ip}:${port}` : null;
}

function johnUrl(hp) {
  return `http://${hp}/`;
}

/**
 * Accept only `http://<private-ip>:<port>/pair#c=<code>&s=<secret>` exactly.
 * Returns { hostPort, url } or null.
 */
function parsePairUrl(text) {
  let url;
  try {
    url = new URL(String(text).trim());
  } catch {
    return null;
  }
  const hp = hostPort(url.hostname, Number(url.port));
  if (!hp || url.protocol !== 'http:' || url.username || url.password) return null;
  // URL() normalises odd host spellings (e.g. a bare number); demand the literal form.
  if (!String(text).trim().startsWith(`http://${hp}/pair#`)) return null;
  if (url.pathname !== '/pair' || url.search) return null;
  const params = new URLSearchParams(url.hash.slice(1));
  const keys = [...params.keys()];
  if (keys.length !== 2 || keys[0] !== 'c' || keys[1] !== 's') return null;
  if (!params.get('c') || !params.get('s')) return null;
  return { hostPort: hp, url: url.href };
}

/**
 * True for John's away-from-home code, `https://<name>.ts.net/pair#c=..&s=..`. The app never opens
 * it (ts.net is not in allowNavigation); it only lets the page explain why it refuses.
 */
function isTailscalePairUrl(text) {
  let url;
  try {
    url = new URL(String(text).trim());
  } catch {
    return false;
  }
  const params = new URLSearchParams(url.hash.slice(1));
  return (
    url.protocol === 'https:' &&
    url.hostname.endsWith('.ts.net') &&
    url.pathname === '/pair' &&
    Boolean(params.get('c')) &&
    Boolean(params.get('s'))
  );
}

/** Addresses ("ip:port") of a resolved `_john._tcp` service that follows the v=1, path=/ contract. */
function serviceHostPorts(service) {
  if (!service || typeof service !== 'object') return [];
  const txt = service.txtRecord || {};
  if (txt.v !== '1' || txt.path !== '/') return [];
  const port = Number(service.port);
  return (service.ipv4Addresses || []).map((ip) => hostPort(ip, port)).filter(Boolean);
}

const John = { isPrivateIPv4, hostPort, johnUrl, parsePairUrl, isTailscalePairUrl, serviceHostPorts };
if (typeof module !== 'undefined') module.exports = John;
else globalThis.John = John;
