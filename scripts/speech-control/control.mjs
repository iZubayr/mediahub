// Single public speech control. No user input, login data or persistent state.
import { Innertube } from 'youtubei.js';
import { writeFile } from 'node:fs/promises';
import { performance } from 'node:perf_hooks';

const id = 'jNQXAC9IVRw';
const title = 'Me at the zoo';
const cap = 2 * 1024 * 1024;
let stage = 'bootstrap';
let last = performance.now();
function mark(status, fields = {}) {
  const now = performance.now();
  console.log('ZOO ' + JSON.stringify({stage, status, peak_kib:process.resourceUsage().maxRSS, ms: Math.round(now - last), ...fields}));
  last = now;
}
function reason(error) {
  const s = [error?.name, error?.message, error?.info?.reason, error?.cause?.code, error?.code, error?.reason, error?.status, String(error)].join(' ').toLowerCase();
  if (s.includes('not a bot') || s.includes('captcha')) return 'bot_check';
  if (s.includes('sign in') || s.includes('login_required')) return 'login_required';
  if (s.includes('unplayable')) return 'unplayable';
  if (s.includes('429') || s.includes('rate limit')) return 'rate_limit';
  if (s.includes('no valid url')) return 'no_player_url';
  if (s.includes('player script')) return 'player_runtime';
  if (s.includes('eval') || s.includes('execution environment')) return 'player_runtime';
  if (s.includes('decipher') || s.includes('could not extract') || s.includes('playererro')) return 'player_error';
  if (s.includes('403')) return 'forbidden';
  if (s.includes('timeout') || s.includes('abort')) return 'timeout';
  if (s.includes('fetch failed') || s.includes('enotfound') || s.includes('econn')) return 'network';
  if (s.includes('unexpected_source')) return 'unexpected_source';
  if (s.includes('not_audio')) return 'not_audio';
  if (s.includes('unavailable')) return 'unavailable';
  return 'client_error';
}
async function main() {
  mark("loaded");
  const yt = await Innertube.create({
    // The optional web player parser alone exceeds this shared hosting account's RAM.
    retrieve_player: false,
    fetch: async (target, options) => {
      const url = new URL(target instanceof Request ? target.url : target);
      if (url.protocol !== 'https:' || url.port || url.username || url.password ||
          (stage === 'audio' && !url.hostname.endsWith('.googlevideo.com'))) throw new Error('unexpected_source');
      const res = await fetch(target, {...options, redirect: 'manual'});
      if (stage === 'audio') {
        if (!res.ok) throw new Error('http_'+res.status);
        if (!/^audio\/(webm|mp4)/.test(res.headers.get('content-type') || '')) throw new Error('not_audio');
      }
      return res;
    }
  });
  mark('ok');
  stage = 'search';
  try {
    const page = await yt.search(title, { type: 'video' });
    const found = [...page.results].some(item => (item.video_id || item.id) === id);
    mark(found ? 'matched' : 'no_exact_match', {count: page.results.length});
  } catch (e) {
    const why = reason(e);
    mark(why);
    if (['bot_check', 'login_required', 'rate_limit', 'forbidden'].includes(why)) return;
  }
  stage = 'player';
  const info = await yt.getBasicInfo(id);
  const state = info.playability_status;
  const meta = info.basic_info;
  const audio = (info.streaming_data?.adaptive_formats || []).filter(f => f.has_audio && !f.has_video);
  const metaOk = meta?.id === id && meta?.title === title && [18,19,20].includes(meta?.duration);
  const stat = String(state?.status || 'MISSING');
  const flags = {metadata: metaOk, formats: audio.length, state: /^[A-Z_]{1,36}$/.test(stat) ? stat : 'OTHER'};
  if (stat !== 'OK') return mark(reason(state), flags);
  if (!metaOk) return mark('identity_mismatch', flags);
  mark('ok', {...flags, duration: meta.duration});
  stage = 'audio';
  if (!audio.length) return mark('no_audio');
  const candidates = audio.filter(f => !f.content_length || f.content_length <= cap);
  const direct = candidates.filter(f => f.url && !f.signature_cipher && !f.cipher).length;
  candidates.sort((a,b) => Number(!!b.url)-Number(!!a.url) || b.bitrate - a.bitrate);
  const format = candidates[0];
  if (!format) return mark('oversize');
  mark('selected', {itag:format.itag, direct});
  const body = await info.download({type:'audio', itag:format.itag});
  const wanted = [format.content_length].filter(x=> x > 0);
  let n = 0;
  const parts = [];
  for await (const part of body) {
    n += part.length;
    if (n > cap) return mark('oversize');
    parts.push(part);
  }
  if (!n || wanted.some(w=> w !== n)) return mark('incomplete');
  await writeFile('control.bin', Buffer.concat(parts,n), {flag:'wx', mode:0o600});
  const ms = Number(format.approx_duration_ms);
  mark('ok', {bytes:n, itag:format.itag, duration_ms: ms > 18000 && ms < 20500 ? ms : null});
}
main().catch(e => {
  const code = String(e?.cause?.code || e?.code || '');
  const http = e?.info?.response?.status || Number(e?.message?.match(/^http_(\d{3})$/)?.[1]);
  const kind = String(e?.name || '');
  const detail = ['nsig','signature','failed to decipher','not implemented','player script','no valid url','player data','no matching formats','javascript','platform.shim','network','fetch failed','streaming data not available'].filter(t=>String(e?.message||'').toLowerCase().includes(t));
  mark(reason(e), {kind:/^[A-Za-z]{2,30}$/.test(kind)?kind:null,detail,http: Number.isInteger(http) ? http : null, code: /^[A-Z0-9_]{1,42}$/.test(code) ? code : null});
});
