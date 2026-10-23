// The top bar's production-focus chip: "Drawing now: <shot>", or "All shots". A project can name one shot as the one in production: the
// image queue then only makes that shot's drawings (library sheets still run, and the other shots wait for their turn). Only the person
// chooses it (POST /api/projects/{id}/focus), here; the director is told when it changes.
import { showMenu } from './timeline-pop.js';
import { el } from './ui.js';

// What the queue has for a shot, in words: "2 drawing now · 5 waiting · 1 to review", or null when there is nothing.
export function queueWords(jobs, shotId) {
  const mine = (jobs || []).filter((j) => j.shot_id === shotId);
  const n = (...st) => mine.filter((j) => st.includes(j.status)).length;
  const parts = [[n('running'), 'drawing now'], [n('queued', 'waiting'), 'waiting'], [n('review'), 'to review'], [n('failed'), 'failed']].filter(([c]) => c);
  return parts.length ? parts.map(([c, w]) => `${c} ${w}`).join(' · ') : null;
}

// The chip's text and tooltip for a project: {label, title, on}.
export function chipWords(project) {
  const shots = project?.shot_docs || [], f = project?.focus_shot_id, shot = f && shots.find((s) => s.id === f);
  if (shot) {
    return { on: true, label: `Drawing now: ${shot.name}`, title: `Drawing now: “${shot.name}”. The image queue only makes this shot’s drawings; library sheets (characters, outfits, props, places) still run, and the other shots wait. Click to pick another shot or to draw them all.` };
  }
  return { on: false, label: 'All shots', title: 'No shot is in focus: the image queue draws every shot as it comes. Click to pick the one shot to draw now; the others then wait, and library sheets still run.' };
}

export function mountFocus(ctx, chip) {
  if (!chip) return;
  const dot = el('i', { class: 'fc-dot' }), label = el('span', { class: 'fc-label' });
  chip.replaceChildren(dot, label);

  function paint() {
    const p = ctx.state.project;
    chip.hidden = !p;
    if (!p) return;
    const { on, label: text, title } = chipWords(p);
    label.textContent = text;
    chip.title = title;
    chip.classList.toggle('on', on);
    chip.setAttribute('aria-label', title);
  }

  async function set(shotId, name) {
    const p = ctx.state.project;
    if (!p) return;
    try {
      await ctx.api.post(`/api/projects/${p.id}/focus`, { shot_id: shotId });
      await ctx.refresh('project');
      ctx.toast(shotId ? `Now drawing only “${name}”. The other shots wait; library sheets still run.` : 'Every shot is drawn again.', 'ok', 5000);
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  chip.addEventListener('click', () => {
    const p = ctx.state.project;
    if (!p) return;
    const shots = p.shot_docs || [], f = p.focus_shot_id, open = ctx.state.shot;
    const r = chip.getBoundingClientRect();
    const items = [{ note: 'Which shot should the image queue work on? Only that shot’s drawings are made. Library sheets still run, and the other shots wait until you pick them or choose All shots. Nothing is lost or cancelled.' }];
    if (open && open.id !== f && shots.some((s) => s.id === open.id)) {
      items.push({ label: `Draw only this shot (“${open.name}”)`, hint: queueWords(ctx.state.jobs, open.id) || 'nothing queued for it yet', run: () => set(open.id, open.name) });
    }
    items.push({ label: `All shots${f ? '' : '  ✓'}`, hint: 'no limit: every shot’s drawings are made as the queue allows', run: () => set(null) }, { sep: true });
    shots.forEach((s, i) => items.push({ label: `${i + 1}. ${s.name}${s.id === f ? '  ✓' : ''}`, hint: [queueWords(ctx.state.jobs, s.id) || 'nothing queued', s.previs_state && !s.previs_state.ok ? 'previs not approved' : ''].filter(Boolean).join(' · '), run: () => set(s.id, s.name) }));
    if (!shots.length) items.push({ note: 'This project has no shots yet.' });
    showMenu(items, r.left, r.bottom + 4, 'Production focus');
  });

  ctx.on('project', paint);
  paint();
}
