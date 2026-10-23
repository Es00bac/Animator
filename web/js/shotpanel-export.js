// Export controls (MP4 / PNG sequence, Animatic / Final) with live progress from the studio event stream.
import { el } from './ui.js';
import { btn, segmented } from './shotpanel-ui.js';

// What an MP4 export does about sound (the studio's report when it starts: cues, mixed, silent): the cues without an approved take are silent.
function soundLine(a) {
  const quiet = (a.silent || []).length;
  if (!quiet) return el('small', { class: 'sp-snd', title: 'Every sound of the shot has an approved take and is mixed into the video.' }, `Sound: all ${a.cues} ${a.cues === 1 ? 'sound is' : 'sounds are'} mixed in.`);
  return el('small', { class: 'sp-snd warn', title: a.silent.map((s) => s.why).join('\n') },
    `Sound: ${a.mixed} of ${a.cues} ${a.cues === 1 ? 'sound is' : 'sounds are'} mixed in; ${quiet} ${quiet === 1 ? 'has' : 'have'} no approved take and will be silent. Make and approve takes first to hear ${quiet === 1 ? 'it' : 'them'}.`);
}

export function createExports(kit) {
  const ctx = kit.ctx;
  const items = new Map(); // export id -> {id, shot_id, format, mode, status, done, total, url, error}
  let listEl = null;
  const opt = { format: 'mp4', mode: 'final', rig: false };
  try { Object.assign(opt, JSON.parse(localStorage.getItem('animator.export') || '{}')); } catch { /* defaults */ }
  const remember = () => { try { localStorage.setItem('animator.export', JSON.stringify(opt)); } catch { /* storage unavailable */ } };

  function paint() {
    if (!listEl) return;
    const shotId = ctx.state.shot?.id;
    const projectId = ctx.state.project?.id;
    const mine = [...items.values()].filter((x) => x.shot_id === shotId || (x.project_id && x.project_id === projectId)).slice(-3).reverse();
    listEl.replaceChildren(...mine.map((x) => {
      const pct = x.status === 'done' ? 100 : x.total ? Math.round((x.done / x.total) * 100) : 0;
      const what = `${x.project_id ? 'Whole project · ' : ''}${x.format === 'mp4' ? 'MP4' : 'PNG frames'} · ${x.mode === 'final' ? 'Final' : 'Animatic'}${x.rig ? ' · with rig' : ''}`;
      return el('div', { class: `sp-export ${x.status}` },
        el('div', { class: 'sp-export-h' }, el('span', {}, what),
          x.status === 'done' && x.url ? el('a', { href: x.url, download: '', class: 'sp-dl' }, 'Download')
            : x.status === 'failed' ? el('span', { class: 'sp-bad', title: x.error || '' }, 'Failed')
              : el('span', { class: 'muted' }, x.total ? `${x.done}/${x.total} frames` : 'Starting…')),
        x.status === 'running' ? el('div', { class: 'sp-bar', role: 'progressbar', 'aria-valuenow': pct, 'aria-valuemin': 0, 'aria-valuemax': 100 }, el('i', { style: { width: `${pct}%` } })) : null,
        x.status === 'failed' && x.error ? el('small', { class: 'sp-bad' }, x.error) : null,
        x.audio && x.format !== 'png' ? soundLine(x.audio) : null);
    }));
  }

  async function adopt(id) {
    try {
      const x = await ctx.api.get(`/api/exports/${id}`);
      if (!items.has(x.id)) items.set(x.id, { format: String(x.file || '').endsWith('.mp4') ? 'mp4' : 'png', mode: 'final', done: 0, total: 0, ...x });
      paint();
    } catch { /* not ours to show */ }
  }

  // Called for every studio event.
  function onEvent(ev) {
    if (!ev.type.startsWith('export.')) return;
    const id = ev.data?.export_id;
    const x = items.get(id);
    if (!x) { if (id) adopt(id); return; }
    if (ev.type === 'export.progress') { x.done = ev.data.done; x.total = ev.data.total; }
    if (ev.type === 'export.done') { x.status = 'done'; x.url = ev.data.url; }
    if (ev.type === 'export.failed') { x.status = 'failed'; x.error = (ev.message || '').replace(/^Export failed:\s*/, ''); }
    paint();
  }

  async function start() {
    const shot = kit.shot();
    try {
      const x = await ctx.api.post(`/api/shots/${shot.id}/export`, { format: opt.format, mode: opt.mode, rig: opt.rig ? 0.65 : 0 });
      items.set(x.id, { done: 0, total: 0, format: opt.format, mode: opt.mode, rig: opt.rig, ...x });
      paint();
      ctx.toast('Export started — it keeps running while you work', 'ok');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  async function startProject() {
    const project = ctx.state.project;
    if (!project) return ctx.toast('Open a project first', 'warn');
    try {
      const x = await ctx.api.post(`/api/projects/${project.id}/export`, { mode: opt.mode });
      items.set(x.id, { done: 0, total: 0, format: 'mp4', mode: opt.mode, ...x });
      paint();
      ctx.toast('Exporting every shot as one video — it keeps running while you work', 'ok');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  function build() {
    listEl = el('div', { class: 'sp-exports', 'aria-live': 'polite' });
    const node = el('div', { class: 'sp-exportbox' },
      el('div', { class: 'sp-export-opts' },
        segmented([['mp4', 'MP4 video', 'A single video file'], ['png', 'PNG frames', 'A zip of numbered pictures']], () => opt.format, (v) => { opt.format = v; remember(); }, 'Format'),
        segmented([['animatic', 'Animatic', 'Stand-ins for unfinished pieces'], ['final', 'Final', 'Only approved art']], () => opt.mode, (v) => { opt.mode = v; remember(); }, 'Quality'),
        el('label', { class: 'sp-check', title: 'Draw the animated rig over the characters on every frame, even where a drawing is held' },
          el('input', { type: 'checkbox', checked: opt.rig, onchange: (e) => { opt.rig = e.target.checked; remember(); } }), ' Show the rig')),
      el('div', { class: 'sp-actions' }, btn('Export', start, 'primary', 'Render this shot to a file'),
        btn('Whole project', startProject, '', 'Join every shot of the project into one MP4 (uses the Quality choice)')), listEl);
    paint();
    return node;
  }
  return { build, onEvent };
}
