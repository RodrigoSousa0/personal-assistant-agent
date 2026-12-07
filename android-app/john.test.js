// Run with `node john.test.js`. Synthetic addresses only.
'use strict';
const assert = require('node:assert/strict');
const J = require('./www/john.js');

for (const ip of ['10.0.0.1', '172.16.0.1', '172.31.255.255', '192.168.1.20']) {
  assert.ok(J.isPrivateIPv4(ip), ip);
}
for (const ip of ['8.8.8.8', '172.15.0.1', '172.32.0.1', '192.169.0.1', '127.0.0.1', '010.0.0.1',
  '10.0.0.256', '10.0.0', 'fe80::1', 'example.local', '']) {
  assert.ok(!J.isPrivateIPv4(ip), ip);
}

const ok = J.parsePairUrl('http://192.168.1.20:8765/pair#c=ABC123&s=s3cr3t');
assert.deepEqual(ok, { hostPort: '192.168.1.20:8765', url: 'http://192.168.1.20:8765/pair#c=ABC123&s=s3cr3t' });
for (const bad of [
  'https://192.168.1.20:8765/pair#c=a&s=b', // not http
  'http://8.8.8.8:8765/pair#c=a&s=b', // public
  'http://192.168.1.20/pair#c=a&s=b', // no port
  'http://3232235796:8765/pair#c=a&s=b', // numeric host spelling
  'http://user@192.168.1.20:8765/pair#c=a&s=b',
  'http://192.168.1.20:8765/pair?x=1#c=a&s=b',
  'http://192.168.1.20:8765/other#c=a&s=b',
  'http://192.168.1.20:8765/pair#c=a',
  'http://192.168.1.20:8765/pair#c=a&s=b&x=1',
  'http://192.168.1.20:8765/pair#s=b&c=a',
  'http://192.168.1.20:8765/pair#c=&s=b',
  'not a url',
]) {
  assert.equal(J.parsePairUrl(bad), null, bad);
}

const ts = 'https://example-pc.tail0000.ts.net/pair#c=ABC123&s=s3cr3t';
assert.equal(J.parsePairUrl(ts), null); // never opened by the app
assert.ok(J.isTailscalePairUrl(ts));
for (const notTs of ['http://example-pc.tail0000.ts.net/pair#c=a&s=b', 'https://ts.net.example.com/pair#c=a&s=b',
  'https://example-pc.tail0000.ts.net/other#c=a&s=b', 'https://example-pc.tail0000.ts.net/pair#c=a',
  'http://192.168.1.20:8765/pair#c=a&s=b', 'not a url']) {
  assert.ok(!J.isTailscalePairUrl(notTs), notTs);
}

const svc = { port: 8765, ipv4Addresses: ['192.168.1.20', '8.8.8.8'], txtRecord: { v: '1', path: '/' } };
assert.deepEqual(J.serviceHostPorts(svc), ['192.168.1.20:8765']);
assert.deepEqual(J.serviceHostPorts({ ...svc, txtRecord: { v: '2', path: '/' } }), []);
assert.deepEqual(J.serviceHostPorts({ ...svc, port: 0 }), []);
const fromTag = require('./scripts/version.js');
assert.deepEqual(fromTag('v2.5.0'), { code: 20500, name: '2.5.0' });
assert.deepEqual(fromTag('v1.1.0'), { code: 10100, name: '1.1.0' });
assert.deepEqual(fromTag('v10.0.1'), { code: 100001, name: '10.0.1' });
for (const bad of ['v2.5', '2.5.0', 'v2.5.0-rc1', 'v2.100.0', 'v2.5.100', 'v0.0.0', '', 'vx.y.z']) {
  assert.equal(fromTag(bad), null, bad);
}
console.log('john.test.js: all checks passed');
