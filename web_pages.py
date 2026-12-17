"""Embedded, dependency-free HTML/CSS/JS pages for the NAVDAT web GUIs."""

from __future__ import annotations

_COMMON_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.5 "Segoe UI", "Microsoft YaHei", Arial, sans-serif;
       color: #1c2430; background: #eef2f7; }
header { background: #15324f; color: #fff; padding: 14px 22px; display: flex;
         align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
header h1 { font-size: 19px; margin: 0; font-weight: 600; letter-spacing: .3px; }
header .hint { font-size: 12px; color: #b9cbe0; }
.pill { background: #1f6feb; color: white; padding: 3px 10px; border-radius: 12px;
        font-size: 12px; }
.layout { display: grid; grid-template-columns: minmax(320px, 360px) minmax(0, 1fr);
          gap: 12px; padding: 12px; align-items: start; }
.card { background: white; border: 1px solid #d9e1ea; border-radius: 8px;
        padding: 14px; box-shadow: 0 1px 3px rgba(20,40,70,.06); }
.card h2 { font-size: 14px; margin: 0 0 12px; color: #15324f; }
.row { display: grid; grid-template-columns: 42% 1fr; gap: 6px 8px; align-items: center;
       margin-bottom: 6px; }
.row label { color: #4a5b6d; font-size: 13px; }
input, select, textarea { width: 100%; padding: 5px 7px; border: 1px solid #c8d3de;
                          border-radius: 4px; font: inherit; color: #1c2430; background: #fff; }
textarea { resize: vertical; min-height: 92px; }
input:focus, select:focus, textarea:focus { outline: 2px solid #8db6ee; border-color: #1f6feb; }
.full { grid-column: 1 / -1; }
.buttons { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
button { padding: 7px 13px; border: 1px solid #1f6feb; border-radius: 5px;
         background: #1f6feb; color: white; font: inherit; cursor: pointer; }
button.secondary { background: white; color: #1f6feb; }
button:hover { filter: brightness(.94); }
button:active { transform: translateY(1px); }
.wide { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
        gap: 8px; }
.metric { background: #f6f9fc; border: 1px solid #e1e8f0; border-radius: 6px; padding: 8px 10px; }
.metric span { display: block; color: #66788a; font-size: 12px; }
.metric strong { font-size: 16px; font-variant-numeric: tabular-nums; }
pre.log { background: #111b26; color: #cfe3ff; border-radius: 6px; padding: 10px;
          height: 150px; overflow: auto; margin: 0; font: 12px/1.45 Consolas, monospace; }
img.plot { width: 100%; height: auto; display: block; border: 1px solid #e1e8f0;
           border-radius: 6px; background: white; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e7edf4; }
th { background: #f6f9fc; color: #4a5b6d; font-weight: 600; position: sticky; top: 0; }
tr.msg { cursor: pointer; }
tr.msg:hover { background: #eef5ff; }
.msgwrap { max-height: 330px; overflow: auto; border: 1px solid #e1e8f0; border-radius: 6px; }
.detail { white-space: pre-wrap; min-height: 95px; background: #f8fafc; border: 1px solid #e1e8f0;
          border-radius: 6px; padding: 8px; font: 12px/1.5 Consolas, monospace; }
a { color: #1f6feb; }
@media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
"""

_COMMON_JS = """
const $ = id => document.getElementById(id);
let lastSeq = -1, running = false, online = false;
async function post(path, data) {
  const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json'},
                               body: JSON.stringify(data || {})});
  const j = await r.json();
  if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  return j;
}
function stamp(s) { const d = new Date(s * 1000); return d.toLocaleTimeString(); }
function setOnline(ok) {
  online = ok;
  $('conn').textContent = ok ? 'connected' : 'server unreachable';
  $('conn').style.background = ok ? '#1f6feb' : '#a94442';
}
function showLog(lines) { $('log').textContent = (lines || []).slice(-60).join('\\n'); }
function maybePlot(seq) {
  if (seq !== lastSeq) { lastSeq = seq; $('plot').src = '/plot.png?t=' + Date.now(); }
}
function statusError(e) { setOnline(false); $('log').textContent = String(e); }
"""


def _page(title: str, body: str, script: str) -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>__TITLE__</title><style>" + _COMMON_CSS + "</style></head><body>"
            + body + "<script>" + _COMMON_JS + script + "</script></body></html>").replace(
                "__TITLE__", title)


TX_BODY = """
<header><h1>NAVDAT Web Transmitter</h1><div><span class="hint">Baseband IQ over UDP &middot; 48 kHz</span>
  <span class="pill" id="conn" style="margin-left:10px">connecting...</span></div></header>
<div class="layout">
  <div>
    <section class="card">
      <h2>Modulation / Baseband Output</h2>
      <form id="cfg" onsubmit="return false">
        <div class="row"><label>Propagation mode</label><select name="mode">
          <option>A</option><option>B</option></select></div>
        <div class="row"><label>Bandwidth (kHz)</label><select name="bw">
          <option>1</option><option>3</option><option>5</option><option selected>10</option></select></div>
        <div class="row"><label>DS modulation</label><select name="mod">
          <option selected>4QAM</option><option>16QAM</option><option>64QAM</option></select></div>
        <div class="row"><label>LDPC rate</label><select name="rate">
          <option value="0.5" selected>0.5</option><option value="0.75">0.75</option></select></div>
        <div class="row"><label>TX level</label><input name="gain" type="number" min="0.05" max="1" step="0.05" value="0.6"></div>
        <div class="row"><label>Target IP</label><input name="ip" value="127.0.0.1"></div>
        <div class="row"><label>Target port</label><input name="port" type="number" min="1" max="65535" value="5000"></div>
        <div class="row"><label>Interval (s)</label><input name="interval" type="number" min="0.05" step="0.05" value="0.4"></div>
        <div class="row"><label>Priority</label><select name="priority">
          <option>Routine</option><option>Safety</option><option>Urgency</option><option>Distress</option></select></div>
        <div class="row"><label>Broadcast</label><select name="broadcast">
          <option>General</option><option>Selective ship</option><option>Group of ships</option><option>Selective area</option></select></div>
        <div class="row"><label>Subject</label><input name="subject" type="number" min="1" max="63" value="1"></div>
        <div class="row"><label>Number</label><input name="number" type="number" min="1" max="999" value="1"></div>
        <div class="row"><label>Station ID</label><input name="station" value="ID" maxlength="8"></div>
        <div class="row"><label>NAV area</label><input name="area" type="number" min="0" max="31" value="3"></div>
        <div class="row"><label>Station no.</label><input name="station_no" type="number" min="0" max="2047" value="85"></div>
        <div class="row full"><label>Message text (UTF-8)</label>
          <textarea name="text">NAVDAT baseband loopback test: this message was sent by the transmitter.</textarea></div>
      </form>
      <div class="buttons">
        <button id="send">Send One Frame</button>
        <button id="cont" class="secondary">Start Continuous TX</button>
        <a id="saveiq" class="secondary" href="/api/iq.npy" download="navdat_tx.npy">Save IQ</a>
      </div>
    </section>
    <section class="card" style="margin-top:12px"><h2>Run Log</h2><pre class="log" id="log"></pre></section>
  </div>
  <div>
    <section class="card"><h2>Baseband / DS Constellation</h2>
      <img id="plot" class="plot" alt="baseband plots"></section>
    <section class="card wide" style="margin-top:12px">
      <div class="metric"><span>Frames sent</span><strong id="st_frame">0</strong></div>
      <div class="metric"><span>State</span><strong id="st_state">idle</strong></div>
      <div class="metric"><span>Current profile</span><strong id="st_profile">--</strong></div>
      <div class="metric"><span>Frame capacity</span><strong id="st_cap">-- bytes</strong></div>
    </section>
  </div>
</div>
"""

_TX_SCRIPT = """
function formConfig() {
  const f = $('cfg').elements;
  return {mode:f.mode.value, bw:Number(f.bw.value), mod:f.mod.value, rate:Number(f.rate.value),
    gain:Number(f.gain.value), ip:f.ip.value, port:Number(f.port.value),
    interval:Number(f.interval.value), priority:f.priority.value, broadcast:f.broadcast.value,
    subject:Number(f.subject.value), number:Number(f.number.value), station:f.station.value,
    area:Number(f.area.value), station_no:Number(f.station_no.value), text:f.text.value};
}
function fillForm(c) {
  const f = $('cfg').elements;
  for (const k of ['mode','bw','mod','rate','gain','ip','port','interval','priority',
                   'broadcast','subject','number','station','area','station_no','text']) {
    if (c[k] !== undefined && document.activeElement !== f[k]) f[k].value = c[k];
  }
}
async function refresh() {
  try {
    const r = await fetch('/api/status'); const s = await r.json();
    if (s.error) throw new Error(s.error);
    setOnline(true); fillForm(s.cfg || {});
    $('st_frame').textContent = s.frame_no;
    $('st_state').textContent = s.running ? 'continuous' : 'idle';
    $('st_profile').textContent = s.profile || '--';
    $('st_cap').textContent = (s.payload_bytes || '--') + ' bytes';
    running = !!s.running;
    $('cont').textContent = running ? 'Stop Continuous TX' : 'Start Continuous TX';
    showLog(s.logs); maybePlot(s.plot_seq);
  } catch (e) { statusError(e); }
}
$('send').onclick = async () => {
  try { await post('/api/send', formConfig()); await refresh(); }
  catch (e) { alert(e.message); }
};
$('cont').onclick = async () => {
  try { await post('/api/continuous', {start: !running}); await refresh(); }
  catch (e) { alert(e.message); }
};
setInterval(refresh, 700); refresh();
"""

RX_BODY = """
<header><h1>NAVDAT Web Receiver</h1><div><span class="hint">Live baseband over UDP &middot; 48 kHz</span>
  <span class="pill" id="conn" style="margin-left:10px">connecting...</span></div></header>
<div class="layout">
  <div>
    <section class="card"><h2>Receiver Settings</h2>
      <div class="row"><label>Listen IP</label><input id="ip" value="0.0.0.0"></div>
      <div class="row"><label>UDP port</label><input id="port" type="number" min="1" max="65535" value="5000"></div>
      <div class="row"><label>Mode</label><select id="mode"><option>A</option><option>B</option></select></div>
      <div class="row"><label>Bandwidth</label><select id="bw">
        <option>1</option><option>3</option><option>5</option><option selected>10</option></select></div>
      <div class="row"><label>DS modulation</label><select id="mod">
        <option>4QAM</option><option>16QAM</option><option>64QAM</option></select></div>
      <div class="row"><label>Code rate</label><select id="rate">
        <option value="0.5">0.5</option><option value="0.75">0.75</option></select></div>
      <div class="row"><label>Sync threshold</label><input id="threshold" type="number" min="0.05" max="1" step="0.05" value="0.25"></div>
      <div class="row full"><label style="display:flex;gap:6px;align-items:center">
        <input id="auto" type="checkbox" checked style="width:auto"> Auto detect (mode/BW from sync, modulation/rate from MIS)</label></div>
      <div class="buttons"><button id="apply">Apply Settings</button>
        <button id="clear" class="secondary">Clear Messages</button>
        <a id="export" class="secondary" href="/api/messages.txt" download="navdat_messages.txt">Export</a></div>
      <p style="margin:10px 0 0;color:#66788a;font-size:12px">Listener: <strong id="listen">starting...</strong>
        &nbsp;(changes are applied automatically)</p>
    </section>
    <section class="card wide" style="margin-top:12px">
      <div class="metric"><span>Listener</span><strong id="st_listen">--</strong></div>
      <div class="metric"><span>Sync</span><strong id="st_sync">--</strong></div>
      <div class="metric"><span>SNR</span><strong id="st_snr">-- dB</strong></div>
      <div class="metric"><span>CFO / EVM</span><strong id="st_cfo">--</strong></div>
      <div class="metric"><span>Frames</span><strong id="st_frames">OK 0 / Failed 0</strong></div>
    </section>
  </div>
  <div>
    <section class="card"><h2>Equalized Constellation / Spectrum / Waterfall</h2>
      <img id="plot" class="plot" alt="receiver plots"></section>
    <section class="card" style="margin-top:12px"><h2>Received Messages</h2>
      <div class="msgwrap"><table><thead><tr><th>Time</th><th>Prio</th><th>Subj</th>
        <th>Station</th><th>Content</th></tr></thead><tbody id="msgs"></tbody></table></div>
      <h2 style="margin-top:12px">Message Details</h2><div class="detail" id="detail">Select a message above.</div>
    </section>
  </div>
</div>
<section class="card" style="margin:0 12px 12px"><h2>Run Log</h2><pre class="log" id="log"></pre></section>
"""

_RX_SCRIPT = """
let messages = [];
function formConfig() {
  return {ip:$('ip').value, port:Number($('port').value), mode:$('mode').value,
    bw:Number($('bw').value), mod:$('mod').value, rate:Number($('rate').value),
    threshold:Number($('threshold').value), auto:$('auto').checked};
}
function fillForm(c) {
  for (const k of ['ip','port','mode','bw','mod','rate','threshold','auto']) {
    if (c[k] === undefined) continue;
    if (k === 'auto') $('auto').checked = !!c[k];
    else if (document.activeElement !== $(k)) $(k).value = c[k];
  }
}
function renderMessages(list) {
  if (JSON.stringify(list.map(m => m.time)) === JSON.stringify(messages.map(m => m.time)) &&
      list.length === messages.length) return;
  messages = list;
  const body = $('msgs'); body.innerHTML = '';
  list.forEach((m, i) => {
    const tr = document.createElement('tr'); tr.className = 'msg';
    for (const v of [m.time.slice(11,19) || m.time, m.priority, m.subject, m.station, m.text]) {
      const td = document.createElement('td'); td.textContent = v; tr.appendChild(td);
    }
    tr.onclick = () => { $('detail').textContent = m.detail; };
    body.appendChild(tr);
  });
}
async function refresh() {
  try {
    const r = await fetch('/api/status'); const s = await r.json();
    if (s.error) throw new Error(s.error);
    setOnline(true); fillForm(s.cfg || {});
    $('st_listen').textContent = s.listener || '--';
    $('listen').textContent = s.listener || '--';
    $('st_sync').textContent = s.sync || '--';
    $('st_snr').textContent = s.snr || '-- dB';
    $('st_cfo').textContent = (s.cfo || '--') + ' / ' + (s.evm || '--');
    $('st_frames').textContent = s.frames;
    renderMessages(s.messages || []);
    showLog(s.logs); maybePlot(s.plot_seq);
  } catch (e) { statusError(e); }
}
$('apply').onclick = async () => {
  try { await post('/api/config', formConfig()); await refresh(); }
  catch (e) { alert(e.message); }
};
$('clear').onclick = async () => {
  try { await post('/api/clear', {}); await refresh(); }
  catch (e) { alert(e.message); }
};
for (const id of ['mode','bw','mod','rate','auto']) {
  $(id).onchange = () => $('apply').click();
}
setInterval(refresh, 500); refresh();
"""

TX_PAGE = _page("NAVDAT Web Transmitter", TX_BODY, _TX_SCRIPT)
RX_PAGE = _page("NAVDAT Web Receiver", RX_BODY, _RX_SCRIPT)
