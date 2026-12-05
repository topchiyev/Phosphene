// H3's media recipe is the only source of truth for the expanded editor.
// Slots have stable identities. The runner numbers only the active pictures.
const el = id => document.getElementById(id);
const value = id => el(id)?.value || '';
function empty() {
  return { v: 1, start: '', end: '', video: '', in: 0, out: 0, count: 1,
    refs: Array.from({length: 9}, (_, i) => ({id: i + 1, path: ''})) };
}
let recipe = empty();
let enabled = false;
let busy = false;
let legacySwitch = false;
let estimateKey = '';
let estimateTimer;
let requestId = 0;
let duration = null;
const missing = new Set();
const visible = () => recipe.refs.slice(0, recipe.count);
const used = () => visible().filter(s => s.path);
const active = () => enabled && document.body.dataset.engine === 'h3' && value('mode') === 't2v';
const basename = path => path.split('/').pop();

function tags() {
  const files = new Map();
  for (const k of ['start','end']) if (recipe[k]) files.set(k, recipe[k]);
  for (const s of used()) files.set('image' + s.id, s.path);
  if (recipe.video) files.set('video1', recipe.video);
  return files;
}
function check() {
  const files = tags();
  const issues = new Set();
  for (const [name, path] of files) {
    if (missing.has(path)) issues.add('@' + name + ' · Locate ' + basename(path));
  }
  for (const m of value('prompt').matchAll(/(?<![\w@])@(start|end|image\d+|video\d+)\b/gi)) {
    const name = m[1].toLowerCase();
    if (files.has(name)) continue;
    const pos = recipe.refs.findIndex(s => 'image' + s.id === name && s.path);
    issues.add(m[0] + (pos >= recipe.count ? ' · Restore slot ' + (pos+1) : ' · Choose a file or edit the prompt'));
  }
  if (recipe.video && (recipe.in === '' || recipe.out === '' || recipe.in < 0 ||
      recipe.out - recipe.in < 1.999 || recipe.out - recipe.in > 15.001 ||
      (duration && recipe.out > duration + .01))) {
    issues.add('Select 2–15 seconds within the video.');
  }
  if (busy) issues.add('Uploading…');
  const error = [...issues].join(' · ');
  el('hmError').hidden = !error;
  el('hmError').textContent = error;
  return error;
}

// When an old numbered recipe changes order, bind its old numbers before
// modifying the list. Loading a recipe alone preserves its literal prompt.
function bindNumbers() {
  const keys = [...tags().keys()].filter(k => k !== 'video1');
  const field = el('prompt');
  field.value = field.value.replace(/<Picture\s+(\d+)>/gi,
    (label,n) => keys[n-1] ? '@' + keys[n-1] : label);
}
function estimate(force = false) {
  const input = {h3_media: recipe, h3_tier: value('h3_tier'),
    h3_orientation: value('h3_orientation'), prompt: value('prompt')};
  const error = check();
  const key = JSON.stringify(input);
  if (!force && estimateKey === key && !error) return;
  estimateKey = error ? '' : key;
  clearTimeout(estimateTimer);
  const ticket = ++requestId;
  const line = el('hmMemory');
  line.classList.remove('hm-warning');
  if (error) { line.textContent = ''; return; }
  if (!tags().size) {
    line.textContent = 'Standard H3 · add images or a previs to use Ref2VA.';
    return;
  }
  line.textContent = 'Checking memory…';
  estimateTimer = setTimeout(async () => {
    let result = {};
    try {
      const r = await fetch('/h3/references/estimate', {
        method: 'POST', headers: {'Content-Type':'application/json'}, body: key
      });
      if (r.ok) result = await r.json();
    } catch (_) {}
    if (ticket !== requestId || !active()) return;
    const {need_gib: need, free_gib: free, verdict, mode} = result;
    const tight = Number.isFinite(free) && free-need < Math.max(4, need*.15);
    const warn = verdict !== 'ok' || tight || mode === 'lowmem';
    line.classList.toggle('hm-warning', warn);
    const amounts = Number.isFinite(need) && Number.isFinite(free)
      ? 'Estimated ' + need.toFixed(1) + ' GiB · available ' + free.toFixed(1) + ' GiB. ' : '';
    const status = verdict === 'ok'
      ? (mode === 'lowmem' ? 'Low-memory mode may be slower. ' : '') + (tight ? 'Little memory to spare. ' : '')
      : result.message || 'Memory estimate unavailable. ';
    const model = used().length || recipe.video ? 'Ref2VA' : 'Standard H3';
    line.textContent = (warn ? '⚠ ' : '') + model + ' · ' + amounts + status +
      (tight || ['busy','cannot'].includes(verdict) ? ' Free memory, reduce resolution or use fewer references.' : '');
  }, force ? 0 : 700);
}
function sync() {
  const supported = document.body.dataset.engine === 'h3' &&
    ['t2v','i2v','keyframe'].includes(value('mode'));
  el('h3MediaEditor').hidden = !supported;
  const on = active();
  const input = el('hmRecipe');
  const switchBox = el('h3_refs');
  if (on && input.disabled) legacySwitch = switchBox.checked;
  if (!on && !input.disabled) switchBox.checked = legacySwitch;
  input.disabled = !on;
  document.body.classList.toggle('hm-on', on);
  el('hmBody').hidden = !on;
  el('hmEnabled').checked = on;
  if (!on) {
    estimateKey = '';
    clearTimeout(estimateTimer);
    requestId++;
    return;
  }
  input.value = JSON.stringify(recipe);
  switchBox.checked = !!(used().length || recipe.video);
  el('hmVideo').hidden = !globalThis.H3?.references?.previs && !recipe.video;
  el('hmExperiment').hidden = !(recipe.video || (used().length && (recipe.start || recipe.end)));
  estimate();
}
function changed(redraw = true) {
  if (redraw) draw();
  sync();
  globalThis.updateDerived?.();
  globalThis.saveDraftNow?.();
}
function button(label, action, title) {
  const b = document.createElement('button');
  b.type = 'button';
  b.textContent = label;
  if (title) b.setAttribute('aria-label', title);
  b.addEventListener('click', action);
  return b;
}
function selectFiles(target) {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = target === 'video' ? '.mp4,.mov,.m4v,.webm' : 'image/*';
  picker.multiple = !target || typeof target === 'object';
  picker.onchange = () => upload([...picker.files], target);
  picker.click();
}
async function upload(files, target) {
  if (!files.length || busy) return;
  const slots = (target ? [target] : []).concat(
    typeof target === 'string' ? [] : recipe.refs.filter(s => !s.path && s !== target));
  if (files.length > slots.length) {
    phosToast('Not enough empty slots. Remove an image or select fewer files.', {kind:'warn'});
    return;
  }
  const original = recipe;
  busy = true;
  check();
  try {
    for (const [i,file] of files.entries()) {
      const slot = slots[i];
      const form = new FormData();
      form.append(slot === 'video' ? 'previs' : 'image', file);
      const res = await fetch('/upload', {method:'POST',body:form});
      const data = await res.json();
      if (recipe !== original) return;
      if (!res.ok || !data.path) throw new Error(data.error || 'Upload failed');
      bindNumbers();
      if (slot === 'video') {
        duration = data.duration_sec;
        const relink = !!recipe.video;
        if (!relink) {
          recipe.in = 0;
          recipe.out = Math.min(duration, 5.167);
        }
        recipe.video = data.path;
      } else if (typeof slot === 'string') recipe[slot] = data.path;
      else {
        slot.path = data.path;
        recipe.count = Math.max(recipe.count, recipe.refs.indexOf(slot)+1);
      }
      changed();
    }
  } catch (e) { phosToast(e.message, {kind:'danger'}); }
  finally { busy = false; changed(); }
}
function insert(tag) {
  const field = el('prompt');
  field.focus();
  const prefix = field.selectionStart && !/\s$/.test(field.value.slice(0,field.selectionStart)) ? ' ' : '';
  field.setRangeText(prefix + '@' + tag + ' ', field.selectionStart, field.selectionEnd, 'end');
  field.dispatchEvent(new Event('input',{bubbles:true}));
}
function card(target, name, label) {
  const isSlot = typeof target === 'object';
  const path = isSlot ? target.path : recipe[target];
  const box = document.createElement('div');
  box.className = 'hm-card';
  box.dataset.tag = name;
  const pick = button(path ? '' : '+ ' + label, () => selectFiles(target), 'Choose ' + label);
  pick.className = 'hm-pick';
  box.append(pick);
  box.ondragover = e => e.preventDefault();
  box.ondrop = e => {
    e.preventDefault();
    e.stopPropagation();
    upload([...e.dataTransfer.files], target);
  };
  if (!path) return box;
  const markMissing = () => {
    if (!box.isConnected) return;
    missing.add(path);
    pick.textContent = 'Locate file… ' + basename(path);
    check();
  };
  if (target === 'video') {
    pick.textContent = basename(path);
    fetch('/file/exists?path='+encodeURIComponent(path)).then(r=>r.json())
      .then(v=>{ if (v.exists === false) markMissing(); }).catch(()=>{});
  } else {
    const img = new Image();
    img.alt = basename(path);
    img.onerror = markMissing;
    img.onload = () => { if (missing.delete(path)) check(); };
    img.src = '/image?path=' + encodeURIComponent(path) + '&w=320';
    pick.append(img);
  }
  const key = name === 'video1' ? '<Video 1>' : '<Picture ' + ([...tags().keys()].indexOf(name)+1) + '>';
  const tip = document.createElement('span');
  tip.className = 'hm-tip';
  tip.id = 'hm-tip-' + name;
  tip.setAttribute('role','tooltip');
  tip.textContent = '@' + name + ' → ' + key + ' · Click tag to insert';
  pick.setAttribute('aria-describedby',tip.id);
  const row = document.createElement('div');
  row.className = 'hm-actions';
  const tag = button('@'+name, () => insert(name), 'Insert @'+name+' in prompt');
  tag.setAttribute('aria-describedby',tip.id);
  row.append(tag);
  if (isSlot && recipe.count > 1) {
    const index = recipe.refs.indexOf(target);
    for (const step of [-1,1]) {
      const to = index + step;
      if (to < 0 || to >= recipe.count) continue;
      row.append(button(step < 0 ? '‹' : '›', () => {
        bindNumbers();
        recipe.refs.splice(index,1);
        recipe.refs.splice(to,0,target);
        changed();
      }, step < 0 ? 'Move earlier' : 'Move later'));
    }
  }
  row.append(button('×', () => {
    bindNumbers();
    if (isSlot) target.path = '';
    else recipe[target] = '';
    if (target === 'video') { duration = null; recipe.in = recipe.out = 0; }
    changed();
  },'Remove '+label));
  box.append(row,tip);
  return box;
}
function trimPreview() {
  el('hmTrim').hidden = !recipe.video;
  for (const side of ['in','out']) {
    const field = el(side === 'in' ? 'hmIn' : 'hmOut');
    const player = field.nextElementSibling;
    if (document.activeElement !== field) field.value = recipe[side];
    if (!recipe.video) {
      if (player.hasAttribute('src')) { player.removeAttribute('src'); player.load(); }
      continue;
    }
    const url = '/file?path=' + encodeURIComponent(recipe.video);
    const seek = () => {
      if (!Number.isFinite(player.duration)) return;
      duration = player.duration;
      player.currentTime = Math.max(0, Math.min(duration-.001, Number(recipe[side])-(side==='out' ? 1/24 : 0)));
      check();
    };
    if (player.getAttribute('src') !== url) {
      player.onloadedmetadata = seek;
      player.src = url;
    } else if (player.readyState) seek();
  }
}
function draw() {
  el('hmCount').value = String(recipe.count);
  el('hmAnchors').replaceChildren(card('start','start','First frame'),card('end','end','Last frame'));
  el('hmRefs').replaceChildren(...visible().map(s=>card(s,'image'+s.id,'Image '+s.id)));
  el('hmVideo').replaceChildren(card('video','video1','Video previs'));
  const parked = recipe.refs.slice(recipe.count).filter(s=>s.path).map(s=>'@image'+s.id);
  el('hmParked').hidden = !parked.length;
  el('hmParked').textContent = 'Saved outside the active slots · ' + parked.join(', ');
  trimPreview();
}
function restore(data) {
  recipe = empty();
  missing.clear();
  duration = null;
  enabled = !!data;
  if (data) {
    const slots = data.refs.map(s=>({...s}));
    slots.push(...recipe.refs.filter(s=>!slots.some(other=>other.id===s.id)));
    recipe = {...recipe, ...data, refs:slots};
  }
  draw();
  sync();
}
el('hmEnabled').onchange = function () {
  enabled = this.checked;
  if (enabled) {
    if (!tags().size && !recipe.refs.some(s=>s.path)) {
      const old = ['h3_reference','h3_reference2','h3_reference3'].map(value).filter(Boolean);
      old.forEach((path,i)=>{ recipe.refs[i].path=path; });
      recipe.count = Math.max(recipe.count,old.length);
    }
    if (value('mode') !== 't2v') {
      recipe.start = value('mode') === 'i2v' ? value('image') : value('start_image');
      recipe.end = value('mode') === 'keyframe' ? value('end_image') : '';
      setMode('t2v');
      setEngine('h3');
    }
  }
  changed();
};
for (let i=0; i<=9; i++) el('hmCount').add(new Option(String(i),String(i)));
el('hmCount').onchange = () => {
  bindNumbers();
  recipe.count = Number(value('hmCount'));
  changed();
};
el('hmAdd').onclick = () => selectFiles(null);
el('hmCheck').onclick = () => { missing.clear(); draw(); estimate(true); };
for (const [id,side] of [['hmIn','in'],['hmOut','out']]) {
  el(id).oninput = () => {
    recipe[side] = value(id) === '' ? '' : Number(value(id));
    trimPreview();
    changed(false);
  };
}
el('prompt').addEventListener('input', () => { if (active()) estimate(); });
globalThis.h3Media = {sync,active,restore,check,used,snapshot:()=>active() ? recipe : null};
