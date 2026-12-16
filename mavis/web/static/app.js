// Mavis web UI: setup wizard, settings, talk test, status. No build step, no CDN.
'use strict';

const MASK = '********';
let S = null;            // last /api/state
const $main = document.getElementById('main');

// ------------------------------------------------------------------ helpers

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'html') el.innerHTML = v;
    else if (k === 'value') el.value = v;
    else if (k === 'checked') el.checked = !!v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}

async function api(path, opts = {}) {
  const init = {method: opts.method || (opts.body !== undefined ? 'POST' : 'GET'), headers: {}};
  if (opts.form) init.body = opts.form;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(path, init);
  if (r.status === 401 && !path.includes('login')) { location.href = '/login'; throw new Error('login required'); }
  if (opts.raw) { if (!r.ok) throw new Error((await r.json()).detail || r.statusText); return r; }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || data.error || r.statusText);
  return data;
}

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove('show'), 2500);
}

async function refresh() { S = await api('/api/state'); return S; }

const clone = (o) => JSON.parse(JSON.stringify(o));

// A text-ish field bound to obj[key].
function field(obj, key, label, opts = {}) {
  const type = opts.type || 'text';
  const input = h(type === 'textarea' ? 'textarea' : 'input', {
    type: type === 'textarea' ? null : type, value: obj[key] ?? '', placeholder: opts.placeholder,
    step: opts.step, min: opts.min, list: opts.list, autocomplete: type === 'password' ? 'new-password' : 'off',
    oninput: (e) => { obj[key] = type === 'number' ? Number(e.target.value) : e.target.value; }});
  return h('label', {}, label, opts.hint ? h('span', {class: 'hint'}, opts.hint) : null, input);
}

function check(obj, key, label, hint, onchange) {
  return h('label', {class: 'check'},
    h('input', {type: 'checkbox', checked: obj[key], onchange: (e) => { obj[key] = e.target.checked; onchange && onchange(e.target.checked); }}),
    h('span', {}, label, hint ? h('span', {class: 'hint'}, hint) : null));
}

function select(obj, key, label, options, hint, onchange) {
  const sel = h('select', {onchange: (e) => { obj[key] = e.target.value; onchange && onchange(e.target.value); }},
    options.map(([v, t]) => h('option', {value: v, selected: String(obj[key]) === String(v) ? 'selected' : null}, t)));
  return h('label', {}, label, hint ? h('span', {class: 'hint'}, hint) : null, sel);
}

function resultBox() { return h('div', {class: 'result'}); }
function show(box, ok, text) { box.className = 'result ' + (ok ? 'good' : 'bad'); box.textContent = text; }

async function runTest(box, fn) {
  box.className = 'result muted'; box.textContent = 'Testing…';
  try { await fn(); } catch (e) { show(box, false, e.message); }
}

// Watch a background job; calls done() when it finishes.
function jobView(jobId, done) {
  const bar = h('div'); const log = h('div', {class: 'joblog'}); const title = h('div', {class: 'muted'}, 'Starting…');
  const box = h('div', {class: 'item'}, title, h('div', {class: 'progress'}, bar), log);
  const tick = async () => {
    let j; try { j = await api('/api/jobs/' + jobId); } catch (e) { title.textContent = e.message; return; }
    title.textContent = `${j.title}: ${j.state}`;
    bar.style.width = (j.progress ?? (j.state === 'done' ? 100 : 5)) + '%';
    log.textContent = j.log.slice(-6).join('\n'); log.scrollTop = 1e6;
    if (j.state === 'running') setTimeout(tick, 1000);
    else { title.className = j.state === 'done' ? 'good' : 'bad'; await refresh(); done && done(j); }
  };
  tick();
  return box;
}

async function save(section, data, quiet) {
  await api('/api/config/' + section, {body: data});
  await refresh();
  if (!quiet) toast('Saved');
}

// ------------------------------------------------------------------ recorder (push to talk)

const Recorder = {
  async start() {
    if (!navigator.mediaDevices?.getUserMedia)
      throw new Error('The browser only allows the microphone on https:// or http://localhost. Open Mavis that way, or use the text box.');
    this.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}});
    this.ctx = new AudioContext();
    const src = this.ctx.createMediaStreamSource(this.stream);
    this.proc = this.ctx.createScriptProcessor(4096, 1, 1);
    this.chunks = [];
    this.proc.onaudioprocess = (e) => this.chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
    src.connect(this.proc); this.proc.connect(this.ctx.destination);
  },
  async stop() {
    this.proc.disconnect(); this.stream.getTracks().forEach((t) => t.stop());
    const rate = this.ctx.sampleRate; await this.ctx.close();
    const n = this.chunks.reduce((a, c) => a + c.length, 0);
    const all = new Float32Array(n); let o = 0;
    for (const c of this.chunks) { all.set(c, o); o += c.length; }
    // downsample to 16 kHz
    const ratio = rate / 16000, out = new Int16Array(Math.floor(n / ratio));
    for (let i = 0; i < out.length; i++) {
      const s = Math.max(-1, Math.min(1, all[Math.floor(i * ratio)]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return wav(out, 16000);
  },
};

function wav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
  const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, 'RIFF'); v.setUint32(4, 36 + samples.length * 2, true); w(8, 'WAVE'); w(12, 'fmt ');
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data');
  v.setUint32(40, samples.length * 2, true);
  new Int16Array(buf, 44).set(samples);
  return new Blob([buf], {type: 'audio/wav'});
}

function pttButton(label, onBlob) {
  const b = h('button', {class: 'ptt', type: 'button'}, label);
  let active = false;
  const down = async (e) => {
    e.preventDefault(); if (active) return;
    try { await Recorder.start(); active = true; b.classList.add('rec'); b.textContent = 'Listening… release to send'; }
    catch (err) { toast(err.message); }
  };
  const up = async () => {
    if (!active) return; active = false; b.classList.remove('rec'); b.textContent = label;
    onBlob(await Recorder.stop());
  };
  b.addEventListener('pointerdown', down);
  ['pointerup', 'pointerleave'].forEach((ev) => b.addEventListener(ev, up));
  return b;
}

function playB64(b64) { new Audio('data:audio/wav;base64,' + b64).play(); }

// ------------------------------------------------------------------ sections
// Each section: {id, title, guide (HTML), render(ctx) -> element}. ctx.done() saves and moves on.

const SECTIONS = [
{
  id: 'welcome', title: 'Welcome',
  guide: `<h3>What to do</h3><ol>
    <li>Choose the admin password for this page. Anyone who can open it can change the assistant, so make it a real password.</li>
    <li>Check the hardware report. It tells you which speech and model sizes this machine can handle.</li></ol>
    <p>Mavis is a voice assistant server. You point it at a language model, pick a speech recognizer and a voice,
    and connect microphones (Wyoming satellites) or talk to it in this browser. Nothing is downloaded until you choose it.</p>`,
  render(ctx) {
    const hw = S.hardware;
    const el = h('div');
    if (!S.has_password) {
      const f = {password: '', again: ''};
      const box = resultBox();
      el.append(h('h3', {}, 'Admin password'),
        field(f, 'password', 'Password', {type: 'password', hint: 'At least 8 characters.'}),
        field(f, 'again', 'Again', {type: 'password'}),
        h('div', {class: 'actions'}, h('button', {class: 'primary', onclick: async () => {
          if (f.password !== f.again) return show(box, false, 'The two passwords differ.');
          try { await api('/api/first-run', {body: {password: f.password}}); await refresh(); ctx.next(); }
          catch (e) { show(box, false, e.message); }
        }}, 'Set password and continue')), box);
    }
    el.append(h('h3', {}, 'This machine'), h('table', {},
      h('tr', {}, h('th', {}, 'CPU'), h('td', {}, `${hw.cpu || 'unknown'} (${hw.cpus} available)`)),
      h('tr', {}, h('th', {}, 'Vector units'), h('td', {}, hw.avx2 ? (hw.avx512 ? 'AVX2 + AVX-512' : 'AVX2') : 'no AVX2')),
      h('tr', {}, h('th', {}, 'Memory'), h('td', {}, `${hw.ram_gb} GB (${hw.ram_free_gb} GB free)`)),
      h('tr', {}, h('th', {}, 'Disk free for /data'), h('td', {}, `${hw.disk_free_gb} GB`))),
      hw.tips.length ? h('ul', {class: 'warn'}, hw.tips.map((t) => h('li', {}, t))) : h('p', {class: 'good'}, 'This machine can run every part of Mavis.'));
    if (S.has_password) el.append(ctx.nav(() => true));
    return el;
  },
},
{
  id: 'llm', title: 'Language model',
  guide: `<h3>What to do</h3><ol>
    <li>Add the model server Mavis should talk to: anything with an OpenAI-style API (Ollama, llama.cpp, vLLM, LM Studio, a hosted API).
      For Ollama on the same host use <code>http://host.docker.internal:11434/v1</code>; from another machine use its address.</li>
    <li>Press <b>Test</b>. A good endpoint answers and <i>calls a tool</i>: voice control needs tool calls.</li>
    <li>Optional: add more endpoints. Mavis tries them top to bottom, so a busy or sleeping GPU server falls back to the next one.</li>
    <li>No model server? Turn on the <b>built-in model</b>: a small CPU model downloaded from Hugging Face into <code>/data</code>.</li></ol>`,
  render(ctx) {
    const d = clone(S.config.llm);
    const el = h('div');
    const list = h('div');
    const draw = () => {
      list.replaceChildren(...d.endpoints.map((ep, i) => {
        const box = resultBox();
        const dl = h('datalist', {id: 'models' + i});
        return h('div', {class: 'item'},
          h('header', {}, `${i + 1}. ${ep.name || 'endpoint'}`, h('span', {class: 'spacer'}),
            i > 0 ? h('button', {type: 'button', onclick: () => { d.endpoints.splice(i - 1, 0, d.endpoints.splice(i, 1)[0]); draw(); }}, '↑') : null,
            h('button', {type: 'button', class: 'danger', onclick: () => { d.endpoints.splice(i, 1); draw(); }}, 'Remove')),
          h('div', {class: 'row'},
            field(ep, 'name', 'Name', {hint: 'For you, e.g. "GPU box".'}),
            field(ep, 'url', 'Base URL', {placeholder: 'http://192.168.1.20:11434/v1'})),
          h('div', {class: 'row'},
            field(ep, 'model', 'Model', {list: 'models' + i, hint: 'Test fills the list with what the server offers.'}),
            field(ep, 'api_key', 'API key', {type: 'password', hint: 'Blank if the server needs none.'})),
          dl,
          details('More', h('div', {class: 'row'},
            field(ep, 'timeout', 'Timeout (s)', {type: 'number', min: 5}),
            field(ep, 'result_chars', 'Cut tool results at (chars)', {type: 'number', min: 0, hint: '0 = no limit. Helps slow CPU models.'})),
            check(ep, 'small', 'Small model', 'Offer it only the built-in and Home Assistant tools, not MCP servers.'),
            check(ep, 'enabled', 'Enabled')),
          h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(box, async () => {
            const r = await api('/api/test/llm', {body: ep});
            dl.replaceChildren(...(r.models || []).map((m) => h('option', {value: m})));
            if (!r.ok) return show(box, false, 'No answer: ' + r.error + (r.models_error ? `\n(models: ${r.models_error})` : ''));
            show(box, r.tool_call, `Answered in ${r.seconds} s. ` + (r.tool_call ? 'It called the test tool: good.' :
              'It did not call the tool, so device control and lookups will not work with this model.') +
              (r.models?.length ? `\nModels on this server: ${r.models.slice(0, 12).join(', ')}` : ''));
          })}, 'Test')), box);
      }));
    };
    draw();
    el.append(list, h('div', {class: 'actions'},
      h('button', {type: 'button', onclick: () => { d.endpoints.push({name: 'Ollama', url: 'http://host.docker.internal:11434/v1', model: '', api_key: '', timeout: 120, result_chars: 0, enabled: true}); draw(); }}, '+ Ollama'),
      h('button', {type: 'button', onclick: () => { d.endpoints.push({name: 'Endpoint', url: '', model: '', api_key: '', timeout: 120, result_chars: 0, enabled: true}); draw(); }}, '+ Other OpenAI-compatible')));

    // built-in model
    const b = d.builtin, st = S.builtin, bbox = resultBox(), jobs = h('div');
    const models = Object.entries(S.builtin_models);
    el.append(h('h3', {}, 'Built-in model (optional)'));
    if (!st.available) el.append(h('p', {class: 'muted'}, 'This image was built without the built-in engine.'));
    else {
      el.append(h('p', {class: 'muted'}, 'openset-llm runs a ternary Bonsai model on the CPU. It is used after every endpoint above, or alone. ' +
        'It is slow to read long prompts, so it gets the small tool set.'),
        select(b, 'model', 'Model', models.map(([k, m]) => [k, `${m.label}: ${m.note} (needs ~${m.ram_gb} GB RAM, ${m.disk_gb} GB disk)${st.installed.includes(k) ? ': downloaded' : ''}`])),
        h('div', {class: 'row'},
          field(b, 'threads', 'CPU threads', {type: 'number', min: 0, hint: '0 = let it decide.'}),
          field(b, 'ctx', 'Context (tokens)', {type: 'number', min: 2048, step: 1024})),
        check(b, 'enabled', 'Use the built-in model', st.running ? (st.ready ? 'Running and ready.' : 'Starting… (loading takes a minute)') : 'Only starts once its model is downloaded.'),
        h('div', {class: 'actions'},
          h('button', {type: 'button', onclick: async () => {
            try { const r = await api('/api/builtin/install', {body: {model: b.model}}); jobs.append(jobView(r.job, () => toast('Model downloaded'))); }
            catch (e) { show(bbox, false, e.message); }
          }}, 'Download selected model'),
          h('button', {type: 'button', onclick: () => runTest(bbox, async () => {
            await save('llm', d, true);
            const r = await api('/api/test/builtin', {body: {}});
            show(bbox, r.ok && r.tool_call, r.ok ? `Answered in ${r.seconds} s; tool call: ${r.tool_call ? 'yes' : 'no'}.` : r.error);
          })}, 'Save and test')),
        jobs, bbox);
      if (st.log?.length) el.append(details('Built-in model log', h('div', {class: 'joblog'}, st.log.join('\n'))));
    }
    el.append(ctx.nav(async () => {
      if (!d.endpoints.length && !b.enabled) { toast('Add an endpoint or turn on the built-in model'); return false; }
      await save('llm', d); return true;
    }));
    return el;
  },
},
{
  id: 'stt', title: 'Speech recognition',
  guide: `<h3>What to do</h3><ol>
    <li>Pick a Whisper model size. <code>base.en</code> is a good start on a CPU; the <code>.en</code> models are English only and more accurate for it.</li>
    <li>Press <b>Download</b> (from Hugging Face into <code>/data/models/whisper</code>).</li>
    <li>Hold <b>Test</b> and say a sentence. You should see your words within a few seconds.</li></ol>
    <p class="muted">The microphone test needs this page on https:// or http://localhost.</p>`,
  render(ctx) {
    const d = clone(S.config.stt), box = resultBox(), jobs = h('div');
    const inst = S.stt.installed;
    return h('div', {},
      select(d, 'model', 'Model', Object.entries(S.stt.models).map(([k, v]) => [k, `${k}: ${v}${inst.includes(k) ? ' ✓ downloaded' : ''}`])),
      h('div', {class: 'row'},
        field(d, 'language', 'Language code', {hint: 'For multilingual models, e.g. de, fr. Blank = detect.'}),
        select(d, 'compute_type', 'Precision', [['int8', 'int8 (fast, CPU)'], ['float32', 'float32 (slower, exact)']])),
      h('div', {class: 'actions'},
        h('button', {type: 'button', onclick: async () => {
          try { const r = await api('/api/stt/download', {body: {model: d.model}}); jobs.append(jobView(r.job)); }
          catch (e) { show(box, false, e.message); }
        }}, 'Download')),
      jobs,
      h('h3', {}, 'Test'),
      pttButton('Hold to test speech recognition', (blob) => runTest(box, async () => {
        await save('stt', d, true);
        const fd = new FormData(); fd.append('audio', blob, 'test.wav');
        const r = await api('/api/test/stt', {form: fd});
        show(box, !!r.text, r.text ? `“${r.text}” (${r.seconds} s)` : 'Heard nothing. Check the microphone and try again.');
      })), box,
      ctx.nav(async () => {
        if (!S.stt.installed.includes(d.model)) toast('Model not downloaded yet: it will download on first use');
        await save('stt', d); return true;
      }));
  },
},
{
  id: 'voice', title: 'Voice',
  guide: `<h3>What to do</h3><ol>
    <li>Find a voice in the <b>Piper voice catalog</b> below and press <b>Download</b>, or upload your own Piper voice: the
      <code>.onnx</code> file and its <code>.onnx.json</code> config.</li>
    <li>Press <b>Play</b> on a voice to hear it, then <b>Use</b> it.</li></ol>
    <p>Each voice has its own license (shown on its model card). Only upload voices you have the right to use. Voices trained to
    imitate a real person or a film character usually come without one.</p>`,
  render(ctx) {
    const d = clone(S.config.tts), el = h('div'), box = resultBox(), jobs = h('div');
    const installed = h('div');
    const drawInstalled = () => installed.replaceChildren(S.voices.length ? h('table', {},
      h('tr', {}, h('th', {}, ''), h('th', {}, 'Voice'), h('th', {}, 'Language'), h('th', {}, 'Size'), h('th', {}, '')),
      S.voices.map((v) => h('tr', {},
        h('td', {}, h('input', {type: 'radio', name: 'voice', checked: d.voice === v.name, disabled: !v.ok,
          onchange: () => { d.voice = v.name; }})),
        h('td', {}, v.name, v.ok ? null : h('span', {class: 'bad'}, ' (missing .onnx.json)'),
          v.card ? details('Model card / license', h('div', {class: 'joblog'}, v.card)) : null),
        h('td', {}, v.language || ''), h('td', {}, v.size_mb + ' MB'),
        h('td', {}, h('button', {type: 'button', onclick: () => runTest(box, async () => {
          const r = await api('/api/test/tts', {body: {voice: v.name, text: d.sample || ''}, raw: true});
          new Audio(URL.createObjectURL(await r.blob())).play(); show(box, true, 'Playing ' + v.name);
        })}, 'Play'), ' ',
        h('button', {type: 'button', class: 'danger', onclick: async () => {
          if (!confirm('Delete voice ' + v.name + '?')) return;
          await api('/api/voices/' + encodeURIComponent(v.name), {method: 'DELETE'}); await refresh(); drawInstalled();
        }}, 'Delete'))))) : h('p', {class: 'muted'}, 'No voices yet. Download one below or upload your own.'));
    drawInstalled();

    // upload
    const up = {model: null, meta: null}, ubox = resultBox();
    const upload = h('div', {class: 'item'},
      h('header', {}, 'Upload a Piper voice'),
      h('div', {class: 'row'},
        h('label', {}, 'Voice model (.onnx)', h('input', {type: 'file', accept: '.onnx', onchange: (e) => { up.model = e.target.files[0]; }})),
        h('label', {}, 'Voice config (.onnx.json)', h('input', {type: 'file', accept: '.json', onchange: (e) => { up.meta = e.target.files[0]; }}))),
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(ubox, async () => {
        if (!up.model || !up.meta) return show(ubox, false, 'Choose both files.');
        const fd = new FormData(); fd.append('model', up.model); fd.append('meta', up.meta);
        ubox.textContent = 'Uploading…';
        const r = await api('/api/voices/upload', {form: fd});
        await refresh(); d.voice = d.voice || r.name; drawInstalled(); show(ubox, true, `Uploaded ${r.name} (${r.rate} Hz).`);
      })}, 'Upload')), ubox);

    // catalog
    const cat = h('div', {class: 'catalog'}, h('p', {class: 'muted', style: 'padding:.5rem'}, 'Press “Show catalog”.'));
    const filt = {q: '', lang: (navigator.language || 'en').split('-')[0]};
    let rows = [];
    const drawCat = () => {
      const q = filt.q.toLowerCase();
      const hits = rows.filter((v) => (!filt.lang || v.lang.startsWith(filt.lang)) && (!q || v.key.toLowerCase().includes(q) || v.country.toLowerCase().includes(q)));
      cat.replaceChildren(h('table', {}, hits.slice(0, 200).map((v) => h('tr', {},
        h('td', {}, v.key), h('td', {}, `${v.lang_name} (${v.country})`), h('td', {}, v.quality + (v.speakers > 1 ? `, ${v.speakers} speakers` : '')),
        h('td', {}, v.mb + ' MB'),
        h('td', {}, S.voices.some((x) => x.name === v.key) ? h('span', {class: 'good'}, 'installed') :
          h('button', {type: 'button', onclick: async () => {
            const r = await api('/api/voices/download', {body: {key: v.key}});
            jobs.append(jobView(r.job, () => { if (!d.voice) d.voice = v.key; drawInstalled(); drawCat(); }));
          }}, 'Download'))))));
    };
    el.append(
      h('h3', {}, 'Installed voices'), installed, box,
      h('div', {class: 'row'},
        field(d, 'sample', 'Preview text', {placeholder: `Hello, I'm ${S.config.assistant.name}.`}),
        field(d, 'length_scale', 'Speed', {type: 'number', step: 0.05, min: 0.5, hint: '1.0 normal, 0.9 faster, 1.2 slower.'}),
        field(d, 'speaker', 'Speaker id', {type: 'number', min: 0, hint: 'Only for multi-speaker voices.'})),
      jobs,
      h('h3', {}, 'Piper voice catalog'),
      h('div', {class: 'row'},
        field(filt, 'lang', 'Language code', {hint: 'e.g. en, de, es; blank = all'}),
        field(filt, 'q', 'Search', {placeholder: 'name or country'})),
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: async () => {
        cat.replaceChildren(h('p', {class: 'muted', style: 'padding:.5rem'}, 'Loading catalog…'));
        try { rows = await api('/api/voices/catalog'); drawCat(); } catch (e) { cat.replaceChildren(h('p', {class: 'bad'}, e.message)); }
      }}, 'Show catalog'), h('button', {type: 'button', onclick: () => rows.length && drawCat()}, 'Filter')),
      cat, upload,
      ctx.nav(async () => {
        if (!d.voice) { toast('Pick a voice first'); return false; }
        delete d.sample; await save('tts', d); return true;
      }));
    return el;
  },
},
{
  id: 'wake', title: 'Wake word', optional: true,
  guide: `<h3>What to do</h3>
    <p><b>Most satellites listen for their own wake word</b> (an ESP32 with micro-wake-word, wyoming-satellite with a local
    openWakeWord). Then skip this step.</p>
    <p>Set one up here only for satellites that stream audio all the time and expect the server to spot the wake word
    (wyoming-satellite's <code>--wake-uri</code> left out, or Echo firmware with <code>-w remote</code>).</p><ol>
    <li>Download a ready-made openWakeWord model, or upload your own <code>.onnx</code> (you can train one for “hey Mavis”
      with the openWakeWord training notebook).</li>
    <li>Pick it and save. Raise the threshold if it wakes by mistake; lower it if it misses you.</li></ol>`,
  render(ctx) {
    const d = clone(S.config.wake), jobs = h('div'), box = resultBox(), w = S.wake;
    const pre = {name: w.pretrained[0]};
    return h('div', {},
      select(d, 'model', 'Wake word model', [['', 'None: satellites use their own'], ...w.installed.map((m) => [m, m])]),
      field(d, 'threshold', 'Threshold', {type: 'number', step: 0.05, min: 0.1, hint: '0.5 is the usual starting point.'}),
      h('h3', {}, 'Get a model'),
      h('div', {class: 'row'},
        select(pre, 'name', 'Ready-made (openWakeWord models: CC BY-NC-SA 4.0, personal use only)', w.pretrained.map((p) => [p, p.replaceAll('_', ' ')])),
        h('label', {}, 'Or upload a .onnx', h('input', {type: 'file', accept: '.onnx', onchange: (e) => runTest(box, async () => {
          const fd = new FormData(); fd.append('model', e.target.files[0]);
          const r = await api('/api/wake/upload', {form: fd});
          if (!S.wake.support_ready) { const j = await api('/api/wake/download', {body: {}}); jobs.append(jobView(j.job)); }
          await refresh(); show(box, true, `Uploaded ${r.name}. Save and come back to pick it.`);
        })}))),
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: async () => {
        const r = await api('/api/wake/download', {body: {name: pre.name}});
        jobs.append(jobView(r.job, () => { d.model = pre.name; ctx.redraw(d); }));
      }}, 'Download')), jobs, box,
      ctx.nav(async () => { await save('wake', d); return true; }));
  },
},
{
  id: 'satellites', title: 'Satellites',
  guide: `<h3>What to do</h3><ol>
    <li>Add each microphone/speaker device that speaks the <b>Wyoming</b> protocol: <code>wyoming-satellite</code> on a Raspberry Pi
      (port 10700), Echo firmware in Wyoming mode (port 16700), and others.</li>
    <li>Press <b>Test</b>: Mavis asks the device what it is.</li>
    <li>Save. Mavis connects and keeps the connection; the status column shows <i>idle</i> when ready. Say the wake word.</li></ol>
    <p class="warn">A satellite talks to one server at a time. Remove it from Home Assistant first, or the two will fight over it.</p>
    <p class="muted">No satellite yet? Skip this: the <b>Talk</b> page works from any browser.</p>`,
  render(ctx) {
    const d = clone(S.config.satellites), vad = clone(S.config.vad), list = h('div');
    const live = Object.fromEntries(S.satellites.map((s) => [s.name, s]));
    const draw = () => list.replaceChildren(...d.map((s, i) => {
      const box = resultBox(), st = live[s.name || `${s.host}:${s.port}`];
      return h('div', {class: 'item'},
        h('header', {}, s.name || 'satellite', st ? h('span', {class: 'pill ' + (st.state === 'disconnected' ? 'bad' : 'good')}, st.state) : null,
          h('span', {class: 'spacer'}), h('button', {type: 'button', class: 'danger', onclick: () => { d.splice(i, 1); draw(); }}, 'Remove')),
        h('div', {class: 'row'},
          field(s, 'name', 'Name', {placeholder: 'kitchen'}),
          field(s, 'host', 'Address', {placeholder: '192.168.1.50'}),
          field(s, 'port', 'Port', {type: 'number'})),
        check(s, 'enabled', 'Enabled'),
        st?.error ? h('p', {class: 'bad'}, 'Last error: ' + st.error) : null,
        h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(box, async () => {
          const r = await api('/api/test/satellite', {body: s});
          show(box, r.ok && r.satellite, r.ok ? (r.satellite ? `Found satellite “${r.name}”.` : 'It answered, but it is not a satellite (a plain Wyoming service?).') : r.error);
        })}, 'Test')), box);
    }));
    draw();
    return h('div', {}, list,
      h('div', {class: 'actions'},
        h('button', {type: 'button', onclick: () => { d.push({name: '', host: '', port: 10700, enabled: true}); draw(); }}, '+ wyoming-satellite (10700)'),
        h('button', {type: 'button', onclick: () => { d.push({name: '', host: '', port: 16700, enabled: true}); draw(); }}, '+ Echo firmware (16700)')),
      details('End-of-speech detection', h('div', {class: 'row'},
        field(vad, 'threshold', 'Sensitivity', {type: 'number', step: 0.1, min: 0.1, hint: 'Higher = needs louder speech.'}),
        field(vad, 'silence_ms', 'Silence that ends a request (ms)', {type: 'number', step: 100}),
        field(vad, 'max_seconds', 'Longest request (s)', {type: 'number'}),
        field(vad, 'no_speech_seconds', 'Give up with no speech after (s)', {type: 'number'}))),
      ctx.nav(async () => { await save('vad', vad, true); await save('satellites', d); return true; }));
  },
},
{
  id: 'integrations', title: 'Tools & integrations', optional: true,
  guide: `<h3>What to do</h3>
    <p>Tools let the assistant look things up and act. The time and date work out of the box. Everything here is optional.</p><ol>
    <li><b>Home Assistant</b>: paste its URL and a long-lived access token (HA → your profile → Security). Reading device
      states is allowed; <b>controlling devices stays off</b> until you tick it.</li>
    <li><b>MCP servers</b>: add any Model Context Protocol server reachable over HTTP. In <i>read-only</i> mode only tools the server
      marks read-only are offered; switch to <i>all tools</i> only for servers you trust to act.</li>
    <li>Press <b>Test</b> on each to see what the assistant will get.</li></ol>`,
  render(ctx) {
    const d = clone(S.config.integrations), ha = d.homeassistant, hbox = resultBox(), list = h('div');
    const draw = () => list.replaceChildren(...d.mcp.map((s, i) => {
      const box = resultBox();
      return h('div', {class: 'item'},
        h('header', {}, s.name || 'MCP server', h('span', {class: 'spacer'}),
          h('button', {type: 'button', class: 'danger', onclick: () => { d.mcp.splice(i, 1); draw(); }}, 'Remove')),
        h('div', {class: 'row'},
          field(s, 'name', 'Name'),
          field(s, 'url', 'URL', {placeholder: 'http://192.168.1.30:8000/mcp'}),
          field(s, 'token', 'Bearer token', {type: 'password', hint: 'Blank if none.'})),
        select(s, 'mode', 'Tools offered', [['read_only', 'Read-only tools only (safe default)'], ['all', 'All tools, including ones that change things']]),
        check(s, 'enabled', 'Enabled'),
        h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(box, async () => {
          const r = await api('/api/test/mcp', {body: s});
          show(box, r.ok, r.ok ? `${r.offered} of ${r.total} tools offered: ${r.names.join(', ') || '(none; the server marks none read-only)'}` : r.error);
        })}, 'Test')), box);
    }));
    draw();
    const domains = {v: (ha.domains || []).join(', ')};
    return h('div', {},
      h('h3', {}, 'Home Assistant'),
      check(ha, 'enabled', 'Use Home Assistant'),
      h('div', {class: 'row'},
        field(ha, 'url', 'URL', {placeholder: 'http://homeassistant.local:8123'}),
        field(ha, 'token', 'Long-lived access token', {type: 'password'})),
      field(domains, 'v', 'Device types the assistant may see', {hint: 'Comma-separated domains.'}),
      check(ha, 'allow_control', 'Allow controlling devices', 'Turns on lights, switches, locks… in the listed domains. Off by default.'),
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(hbox, async () => {
        ha.domains = domains.v.split(',').map((x) => x.trim()).filter(Boolean);
        const r = await api('/api/test/homeassistant', {body: ha});
        show(hbox, r.ok, r.ok ? `Connected: ${r.entities} entities, ${r.offered} in the allowed domains.` : r.error);
      })}, 'Test')), hbox,
      h('h3', {}, 'MCP servers'), list,
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => { d.mcp.push({name: '', url: '', token: '', mode: 'read_only', enabled: true}); draw(); }}, '+ MCP server')),
      ctx.nav(async () => { ha.domains = domains.v.split(',').map((x) => x.trim()).filter(Boolean); await save('integrations', d); return true; }));
  },
},
{
  id: 'assistant', title: 'Personality & test',
  guide: `<h3>What to do</h3><ol>
    <li>Name the assistant and adjust how it talks. <code>{name}</code> in the text becomes its name.</li>
    <li>Save, then try it below: type, or hold the button and speak.</li>
    <li>Press <b>Finish</b>. You can change everything later under <b>Settings</b>.</li></ol>`,
  render(ctx) {
    const d = clone(S.config.assistant);
    const tzFill = () => { if (!d.timezone) d.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone; };
    return h('div', {},
      h('div', {class: 'row'}, field(d, 'name', 'Name'),
        field(d, 'timezone', 'Timezone', {placeholder: Intl.DateTimeFormat().resolvedOptions().timeZone, hint: 'Blank = this browser’s zone on save.'})),
      field(d, 'persona', 'Instructions', {type: 'textarea'}),
      details('Advanced', h('div', {class: 'row'},
        field(d, 'history_turns', 'Turns remembered', {type: 'number', min: 0}),
        field(d, 'max_tool_rounds', 'Tool rounds per answer', {type: 'number', min: 0}),
        field(d, 'max_tokens', 'Max reply tokens', {type: 'number', min: 64, hint: 'Reasoning models need room to think: 1024+.'}),
        field(d, 'temperature', 'Temperature', {type: 'number', step: 0.1, min: 0}))),
      h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => { tzFill(); save('assistant', d); }}, 'Save')),
      h('h3', {}, 'Try it'), talkWidget(),
      ctx.nav(async () => { tzFill(); await save('assistant', d, true); await save('setup', {done: true, step: SECTIONS.length}); location.hash = '#/talk'; return false; }, 'Finish'));
  },
},
];

function details(title, ...kids) { return h('details', {}, h('summary', {}, title), ...kids); }

// ------------------------------------------------------------------ talk widget

function talkWidget() {
  const log = h('div', {class: 'chat'}), input = {text: ''}, opts = {speak: true};
  const add = (who, text, meta) => {
    log.append(h('div', {class: 'msg ' + who}, text, meta ? h('span', {class: 'meta'}, meta) : null));
    log.scrollTop = 1e6;
  };
  const answer = (r) => {
    const meta = [r.endpoint ? `via ${r.endpoint}` : null, r.seconds != null ? `${r.seconds} s` : null,
      r.stt_seconds != null ? `speech ${r.stt_seconds} s` : null, r.tools?.length ? `tools: ${r.tools.join(', ')}` : null,
      r.errors?.length ? `skipped: ${r.errors.join('; ')}` : null, r.tts_error ? 'voice: ' + r.tts_error : null].filter(Boolean).join(' · ');
    add('bot', r.reply || '(nothing)', meta);
    if (opts.speak && r.audio) playB64(r.audio);
  };
  const ti = h('input', {type: 'text', placeholder: 'Type and press Enter', oninput: (e) => { input.text = e.target.value; },
    onkeydown: async (e) => {
      if (e.key !== 'Enter' || !input.text.trim()) return;
      const text = input.text; ti.value = ''; input.text = '';
      add('you', text);
      try { answer(await api('/api/chat', {body: {text, speak: opts.speak}})); } catch (err) { add('bot', 'Error: ' + err.message); }
    }});
  const ptt = pttButton('Hold to talk', async (blob) => {
    const fd = new FormData(); fd.append('audio', blob, 'talk.wav');
    try {
      const r = await api('/api/talk', {form: fd});
      if (!r.text) return add('bot', 'I heard nothing.');
      add('you', r.text); answer(r);
    } catch (err) { add('bot', 'Error: ' + err.message); }
  });
  return h('div', {class: 'card'}, log, ti, h('div', {style: 'height:.6rem'}), ptt,
    check(opts, 'speak', 'Speak replies', S.config.tts.voice ? null : 'No voice chosen yet.'));
}

// ------------------------------------------------------------------ views

function stepDone(i) {
  const c = S.config, id = SECTIONS[i].id;
  if (id === 'welcome') return S.has_password;
  if (id === 'llm') return c.llm.endpoints.length > 0 || c.llm.builtin.enabled;
  if (id === 'stt') return S.stt.installed.includes(c.stt.model);
  if (id === 'voice') return !!c.tts.voice;
  if (id === 'satellites') return c.satellites.length > 0;
  return c.setup.step > i;
}

function viewSection(mode, idx) {
  const sec = SECTIONS[idx];
  const wizard = mode === 'setup';
  const base = wizard ? '#/setup/' : '#/settings/';
  const menu = h('ul', {class: 'steps'}, SECTIONS.map((s, i) => h('li', {class: wizard && stepDone(i) ? 'done' : null},
    h('a', {href: base + s.id, class: i === idx ? 'on' : null},
      wizard ? h('span', {class: 'num'}, stepDone(i) ? '✓' : i + 1) : null, s.title, s.optional && wizard ? h('span', {class: 'muted'}, ' (optional)') : null))));
  const ctx = {
    next: () => { location.hash = base + (SECTIONS[idx + 1] || SECTIONS[idx]).id; },
    redraw: () => route(),
    nav: (onSave, label) => h('div', {class: 'actions'},
      wizard && idx > 0 ? h('button', {type: 'button', onclick: () => { location.hash = base + SECTIONS[idx - 1].id; }}, '← Back') : null,
      h('span', {class: 'spacer'}),
      wizard && sec.optional ? h('button', {type: 'button', onclick: async () => {
        await save('setup', {...S.config.setup, step: Math.max(S.config.setup.step, idx + 1)}, true); ctx.next(); }}, 'Skip') : null,
      h('button', {type: 'button', class: 'primary', onclick: async (e) => {
        e.target.disabled = true;
        try {
          if (await onSave() && wizard) {
            await save('setup', {...S.config.setup, step: Math.max(S.config.setup.step, idx + 1)}, true);
            ctx.next();
          } else if (!wizard) route();
        } catch (err) { toast(err.message); } finally { e.target.disabled = false; }
      }}, label || (wizard ? 'Save and continue →' : 'Save'))),
  };
  const body = h('div', {}, h('div', {class: 'card'}, h('h1', {}, (wizard ? `Step ${idx + 1}: ` : '') + sec.title),
    wizard ? h('div', {class: 'guide', html: sec.guide}) : details('Help', h('div', {class: 'guide', html: sec.guide})),
    sec.render(ctx)));
  return h('div', {class: 'layout'}, menu, body);
}

function viewTalk() {
  return h('div', {}, h('h1', {}, 'Talk to ' + S.config.assistant.name),
    !S.config.setup.done ? h('p', {class: 'warn'}, 'Setup is not finished yet. ', h('a', {href: '#/setup'}, 'Continue setup')) : null,
    talkWidget());
}

function viewStatus() {
  const b = S.builtin, l = S.last || {};
  return h('div', {},
    h('h1', {}, 'Status'),
    h('div', {class: 'card'}, h('h2', {}, 'Satellites'),
      S.satellites.length ? h('table', {}, h('tr', {}, ['Name', 'State', 'Last heard', 'Last said', 'Error'].map((t) => h('th', {}, t))),
        S.satellites.map((s) => h('tr', {}, h('td', {}, s.name), h('td', {}, h('span', {class: 'pill ' + (s.state === 'disconnected' ? 'bad' : 'good')}, s.state)),
          h('td', {}, s.heard), h('td', {}, s.said), h('td', {class: 'bad'}, s.error))))
        : h('p', {class: 'muted'}, 'None configured.')),
    h('div', {class: 'card'}, h('h2', {}, 'Models'),
      h('p', {}, 'Endpoints: ', S.config.llm.endpoints.map((e) => e.name || e.url).join(' → ') || 'none',
        b.enabled ? ` → built-in ${S.config.llm.builtin.model} (${b.running ? (b.ready ? 'ready' : 'starting') : 'not running'})` : ''),
      h('p', {}, `Speech: ${S.config.stt.model}${S.stt.installed.includes(S.config.stt.model) ? '' : ' (not downloaded)'} · Voice: ${S.config.tts.voice || 'none'}`)),
    h('div', {class: 'card'}, h('h2', {}, 'Last turn'),
      l.text ? h('p', {}, `“${l.text}” → “${l.reply}” (${l.endpoint || 'no model'}, ${l.seconds} s${l.tools?.length ? ', tools: ' + l.tools.join(', ') : ''})`) : h('p', {class: 'muted'}, 'Nothing yet.')),
    h('div', {class: 'card'}, h('h2', {}, 'Downloads'),
      S.jobs.length ? h('table', {}, S.jobs.map((j) => h('tr', {}, h('td', {}, j.title), h('td', {}, j.state), h('td', {class: 'joblog'}, j.log.slice(-1).join(''))))) : h('p', {class: 'muted'}, 'None.')),
    h('div', {class: 'card'}, h('h2', {}, 'Account'), passwordForm(),
      h('p', {}, h('a', {href: '/api/export'}, 'Export settings'), h('span', {class: 'muted'}, ' (secrets left out)'))));
}

function passwordForm() {
  const f = {old: '', new: ''}, box = resultBox();
  return h('div', {}, h('div', {class: 'row'}, field(f, 'old', 'Current password', {type: 'password'}), field(f, 'new', 'New password', {type: 'password'})),
    h('div', {class: 'actions'}, h('button', {type: 'button', onclick: () => runTest(box, async () => { await api('/api/password', {body: f}); show(box, true, 'Changed.'); })}, 'Change password')), box);
}

async function route() {
  const hp = await api('/api/health');
  if (!hp.has_password) {
    // First run: only the welcome step (choose a password) is open.
    const hw = await api('/api/hardware');
    S = {has_password: false, hardware: hw, config: {setup: {step: 0}}};
    document.getElementById('nav').style.display = 'none';
    $main.replaceChildren(h('div', {class: 'card'}, h('h1', {}, 'Welcome to Mavis'), h('div', {class: 'guide', html: SECTIONS[0].guide}),
      SECTIONS[0].render({next: () => { location.hash = '#/setup/llm'; route(); }, nav: () => null})));
    return;
  }
  await refresh();
  document.getElementById('nav').style.display = '';
  let [, view, sub] = (location.hash || '#/').split('/');
  if (!view) view = S.config.setup.done ? 'talk' : 'setup';
  document.querySelectorAll('nav a').forEach((a) => a.classList.toggle('on', a.getAttribute('href') === '#/' + view));
  let el;
  if (view === 'setup' || view === 'settings') {
    let idx = SECTIONS.findIndex((s) => s.id === sub);
    if (idx < 0) idx = view === 'setup' ? Math.min(S.config.setup.step, SECTIONS.length - 1) : 1;
    el = viewSection(view, idx);
  } else if (view === 'status') el = viewStatus();
  else el = viewTalk();
  $main.replaceChildren(el);
}

document.getElementById('logout').onclick = async () => { await api('/api/logout', {body: {}}); location.href = '/login'; };
window.addEventListener('hashchange', route);
route();
