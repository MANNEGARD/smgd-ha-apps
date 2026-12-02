#!/usr/bin/env node
// SMGD BLE-relä. Utgående agent i Home Assistant som låter SMGD Portals BLE-panel nå åtkomst-addonets BLE-verktyg
// utan att öppna hemnätet. Gör BARA utgående HTTP:
//   1) long-pollar portalen:  GET  {portal_url}/api/android/ble-rela/next    (Bearer rela_nyckel)
//   2) utför jobbet mot addonet: POST {addon_url} (MCP tools/call, Bearer addon_nyckel, INGEN Origin)
//   3) lämnar svaret:         POST {portal_url}/api/android/ble-rela/result  (Bearer rela_nyckel)
// Ett jobb i taget (BLE ansluter en enhet åt gången). Addonets token ligger bara här, lämnar aldrig hemmet.
// Node 22+: inbyggd fetch/AbortSignal. Inga beroenden.
import { readFileSync, writeFileSync, statSync } from 'node:fs';

const DATA = process.env.SMGD_BLE_RELA_DATA_DIR || '/data';
const HALSA = `${DATA}/halsa`;
const NIVAER = { debug: 0, info: 1, warn: 2, error: 3 };

function laddaOptions() {
  try {
    return JSON.parse(readFileSync(`${DATA}/options.json`, 'utf8'));
  } catch (e) {
    console.error(`[rela] kan inte läsa ${DATA}/options.json: ${e.message}`);
    return {};
  }
}

// --- hälsa (HEALTHCHECK): processen ska ha haft kontakt med portalen nyligen ---
function rorHalsa() { try { writeFileSync(HALSA, String(Date.now())); } catch { /* strunt */ } }
function halsokoll() {
  try {
    const alder = Date.now() - statSync(HALSA).mtimeMs;
    process.exit(alder < 120_000 ? 0 : 1);
  } catch {
    process.exit(1);
  }
}

if (process.argv.includes('--healthcheck')) halsokoll();

const opt = laddaOptions();
const NIVA = NIVAER[opt.log_niva] ?? 1;
const logg = (niva, t) => { if (NIVAER[niva] >= NIVA) console.log(`[rela] ${t}`); };

const PORTAL = String(opt.portal_url || '').replace(/\/+$/, '');
const RELA_NYCKEL = String(opt.rela_nyckel || '');
const ADDON_URL = String(opt.addon_url || '');
const ADDON_NYCKEL = String(opt.addon_nyckel || '');

if (!PORTAL || !RELA_NYCKEL || !ADDON_URL || !ADDON_NYCKEL) {
  console.error('[rela] saknar inställning: portal_url, rela_nyckel, addon_url och addon_nyckel krävs. Fyll i dem under Konfiguration och starta om appen.');
  process.exit(1);
}

// Hur länge addon-anropet får ta, per verktyg (addonets egna gränser + marginal; portalen väntar ännu lite längre).
function addonTimeoutMs(name, args) {
  if (name === 'andra_ble_gatt') return 115_000;
  if (name === 'andra_ble_session') return (60 + (Number(args?.duration ?? 10) || 0) + 55) * 1000;
  return 28_000; // las_ble_enheter / las_ble_adaptrar
}

// Ett MCP tools/call mot addonet (en POST, JSON-svar, ingen initialize – addonet kör stateless). Returnerar
// { result } (tolkad JSON ur verktygets text) eller { fel }.
async function anropaAddon(name, args, timeoutMs) {
  let svar;
  try {
    svar = await fetch(ADDON_URL, {
      method: 'POST',
      headers: {
        'authorization': `Bearer ${ADDON_NYCKEL}`,
        'content-type': 'application/json',
        'accept': 'application/json, text/event-stream',
        // Ingen Origin: addonet avvisar webbläsaranrop. Node sätter ingen för en server-fetch.
      },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name, arguments: args } }),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (e) {
    const avbrott = e?.name === 'TimeoutError';
    return { fel: avbrott ? 'addonet svarade inte i tid' : `kunde inte nå addonet: ${e?.message || e}` };
  }
  const text = await svar.text().catch(() => '');
  if (!svar.ok) {
    let detalj = text.slice(0, 300);
    try { const o = JSON.parse(text); detalj = o.fel ?? o.error?.message ?? detalj; } catch { /* råtext */ }
    return { fel: `addonet nekade (${svar.status}): ${detalj}` };
  }
  let kropp;
  try { kropp = JSON.parse(text); } catch { return { fel: 'oväntat svar från addonet (inte JSON)' }; }
  if (kropp.error) return { fel: `MCP-fel: ${kropp.error.message || 'okänt'}` };
  const innehall = kropp.result?.content?.find((c) => c.type === 'text')?.text ?? '';
  if (kropp.result?.isError) return { fel: innehall || 'verktyget gav ett fel' };
  try { return { result: JSON.parse(innehall) }; } catch { return { result: innehall }; }
}

async function lamnaResultat(id, result, fel) {
  try {
    const r = await fetch(`${PORTAL}/api/android/ble-rela/result`, {
      method: 'POST',
      headers: { 'authorization': `Bearer ${RELA_NYCKEL}`, 'content-type': 'application/json' },
      body: JSON.stringify(fel !== undefined ? { id, fel } : { id, result }),
      signal: AbortSignal.timeout(15_000),
    });
    if (!r.ok) logg('warn', `kunde inte lämna resultat (${r.status})`);
  } catch (e) {
    logg('warn', `fel när resultat skulle lämnas: ${e?.message || e}`);
  }
}

let avbryt = false;
process.on('SIGTERM', () => { avbryt = true; });
process.on('SIGINT', () => { avbryt = true; });

async function loop() {
  logg('info', `startar: portal ${PORTAL}, addon ${ADDON_URL.replace(/\/\/.*@/, '//')}`);
  let fel_i_rad = 0;
  while (!avbryt) {
    let jobb = null;
    try {
      const r = await fetch(`${PORTAL}/api/android/ble-rela/next`, {
        headers: { 'authorization': `Bearer ${RELA_NYCKEL}` },
        signal: AbortSignal.timeout(35_000),
      });
      rorHalsa();
      fel_i_rad = 0;
      if (r.status === 204) continue;
      if (r.status === 401) { logg('error', 'portalen nekade relänyckeln (401). Kontrollera rela_nyckel.'); await paus(10_000); continue; }
      if (!r.ok) { logg('warn', `oväntat svar från portalen (${r.status})`); await paus(5_000); continue; }
      jobb = await r.json();
    } catch (e) {
      // Tidsgräns på long-poll är normalt; annat fel backar av.
      if (e?.name !== 'TimeoutError') {
        fel_i_rad++;
        logg('warn', `når inte portalen: ${e?.message || e}`);
        await paus(Math.min(2_000 * fel_i_rad, 30_000));
      }
      continue;
    }
    if (!jobb || typeof jobb.id !== 'string' || typeof jobb.name !== 'string') continue;
    logg('info', `jobb ${jobb.id}: ${jobb.name}`);
    const { result, fel } = await anropaAddon(jobb.name, jobb.arguments || {}, addonTimeoutMs(jobb.name, jobb.arguments));
    if (fel !== undefined) logg('warn', `jobb ${jobb.id} fel: ${fel}`);
    await lamnaResultat(jobb.id, result, fel);
  }
  logg('info', 'stoppar.');
}

function paus(ms) { return new Promise((r) => setTimeout(r, ms)); }

loop().catch((e) => { console.error(`[rela] oväntat fel: ${e?.stack || e}`); process.exit(1); });
