// Start page: find John on the Wi-Fi (mDNS + remembered addresses) or pair by QR,
// then hand the whole WebView to John's own web app with a full page load.
'use strict';

const { registerPlugin } = window.Capacitor;
const ZeroConf = registerPlugin('ZeroConf');
const Preferences = registerPlugin('Preferences');
const BarcodeScanner = registerPlugin('BarcodeScanner');

const BROWSE_MS = 5000;
const PROBE_MS = 2500;
const KNOWN_KEY = 'johnAddresses';
const MAX_KNOWN = 10;

const $ = (id) => document.getElementById(id);
const statusEl = $('status');
const foundEl = $('found');
const retryBtn = $('retry');

async function loadKnown() {
  const { value } = await Preferences.get({ key: KNOWN_KEY });
  try {
    const list = JSON.parse(value || '[]');
    // Stored values are re-checked: only "private-ip:port" strings survive.
    return list.filter((hp) => typeof hp === 'string' && John.hostPort(...splitHp(hp)) === hp);
  } catch {
    return [];
  }
}

function splitHp(hp) {
  const i = hp.lastIndexOf(':');
  return [hp.slice(0, i), Number(hp.slice(i + 1))];
}

async function remember(hp) {
  const list = [hp, ...(await loadKnown()).filter((x) => x !== hp)].slice(0, MAX_KNOWN);
  await Preferences.set({ key: KNOWN_KEY, value: JSON.stringify(list) });
}

async function go(hp, url) {
  await remember(hp);
  await ZeroConf.close().catch(() => {}); // releases the multicast lock
  window.location.href = url || John.johnUrl(hp);
}

/** Something answers HTTP at this remembered address (no-cors: we never read John's data here). */
async function probe(hp) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), PROBE_MS);
  try {
    await fetch(John.johnUrl(hp), { mode: 'no-cors', cache: 'no-store', signal: ctl.signal });
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(t);
  }
}

function render(found, known, searching) {
  foundEl.replaceChildren(
    ...[...found].map((hp) => {
      const li = document.createElement('li');
      const label = document.createElement('span');
      label.textContent = hp;
      const btn = document.createElement('button');
      btn.type = 'button';
      // John's device key lives in this WebView's storage for http://<hp>, so only an address this
      // phone opened before can be paired; opening a new one would show John's page with no key.
      if (known.includes(hp)) {
        btn.textContent = 'Open';
        btn.setAttribute('aria-label', `Open John AI at ${hp}`);
        btn.addEventListener('click', () => go(hp));
      } else {
        btn.textContent = 'Pair with QR';
        btn.setAttribute('aria-label', `Pair with John AI at ${hp} by QR`);
        btn.addEventListener('click', pair);
      }
      li.append(label, btn);
      return li;
    }),
  );
  if (found.size && ![...found].some((hp) => known.includes(hp)))
    statusEl.textContent =
      'John AI found on this Wi-Fi, but this phone is not paired with it yet. On the computer, ' +
      'open More → Devices → Pair a phone, then tap Pair with QR.';
  else if (found.size === 1) statusEl.textContent = 'John AI found on this Wi-Fi.';
  else if (found.size > 1) statusEl.textContent = 'More than one John AI found. Choose one.';
  else if (searching) statusEl.textContent = 'Looking for John AI on this Wi-Fi…';
  else
    statusEl.textContent =
      'John AI was not found. Make sure this phone and the computer are on the same Wi-Fi and ' +
      'John is running. Campus Wi-Fi may block this: put both on the phone’s hotspot and pair there.';
  retryBtn.hidden = searching;
}

async function search() {
  const found = new Set();
  const announced = new Set(); // seen by mDNS with the v=1, path=/ TXT, not just a probe answer
  const known = await loadKnown();
  render(found, known, true);
  const add = (hp) => {
    found.add(hp);
    render(found, known, true);
  };

  const browse = (async () => {
    try {
      await ZeroConf.close().catch(() => {});
      await ZeroConf.watch({ type: '_john._tcp.', domain: 'local.' }, (res) => {
        if (res && res.action === 'resolved') John.serviceHostPorts(res.service).forEach((hp) => {
          announced.add(hp);
          add(hp);
        });
      });
      await new Promise((r) => setTimeout(r, BROWSE_MS));
    } catch (e) {
      console.warn('mDNS browse failed', e);
    } finally {
      await ZeroConf.close().catch(() => {});
    }
  })();
  const probes = known.map(async (hp) => {
    if (await probe(hp)) add(hp);
  });
  await Promise.all([browse, ...probes]);
  render(found, known, false);

  // Auto-open once per app start, only for a John this phone opened before AND that announced
  // itself by mDNS now: any HTTP server at a remembered ip:port on another Wi-Fi is the same
  // origin as John and could read the stored key, so a probe answer alone waits for a tap.
  const scanning = document.documentElement.classList.contains('scanning');
  if (found.size === 1 && !scanning && !sessionStorage.getItem('autoOpened')) {
    const [hp] = found;
    if (known.includes(hp) && announced.has(hp)) {
      sessionStorage.setItem('autoOpened', '1');
      go(hp);
    }
  }
}

async function scanQr() {
  const perm = await BarcodeScanner.requestPermissions();
  if (perm.camera !== 'granted' && perm.camera !== 'limited') {
    statusEl.textContent = 'Camera permission is needed to scan the pairing QR code.';
    return;
  }
  const stop = async () => {
    document.documentElement.classList.remove('scanning');
    $('scanbar').hidden = true;
    await BarcodeScanner.removeAllListeners();
    await BarcodeScanner.stopScan();
  };
  $('cancel-scan').onclick = stop;
  document.documentElement.classList.add('scanning');
  $('scanbar').hidden = false;
  await BarcodeScanner.addListener('barcodesScanned', async (event) => {
    const raw = event.barcodes && event.barcodes[0] && event.barcodes[0].rawValue;
    if (!raw) return;
    await stop();
    const pair = John.parsePairUrl(raw);
    if (!pair && John.isTailscalePairUrl(raw)) {
      statusEl.textContent =
        'This code is for away-from-home access (Tailscale). The app pairs on the same Wi-Fi only: ' +
        'turn off away access on the computer while pairing, then make a new code.';
      return;
    }
    if (!pair) {
      statusEl.textContent = 'That QR code is not a John AI pairing code. Use More → Devices → Pair a phone on the computer.';
      return;
    }
    go(pair.hostPort, pair.url);
  });
  await BarcodeScanner.startScan({ formats: ['QR_CODE'] });
}

function pair() {
  scanQr().catch((e) => {
    console.warn('scan failed', e);
    document.documentElement.classList.remove('scanning');
    $('scanbar').hidden = true;
    statusEl.textContent = 'The camera could not start. Try again.';
  });
}

retryBtn.addEventListener('click', search);
$('pair').addEventListener('click', pair);
search();
