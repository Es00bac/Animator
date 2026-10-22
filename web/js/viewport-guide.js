// "Show pose guide": the server-rendered pose guide for this frame, exactly what the drawing model gets.
import { el } from './ui.js';
import { onionFrames } from './viewport-data.js';

export async function showGuide(ctx, S, member) {
  const shot = ctx.state.shot;
  if (!shot) { ctx.toast('Open a shot first', 'warn'); return; }
  const f = ctx.state.frame;
  const img = el('img', { class: 'rg-guide-img', alt: 'Pose guide', hidden: true });
  const msg = el('div', { class: 'rg-guide-msg' }, 'Rendering…');
  const solo = el('input', { type: 'checkbox', checked: !!member, disabled: !member });
  const onion = el('input', { type: 'checkbox', checked: S.onion.on && !!member, disabled: !member });
  const caption = el('div', { class: 'rg-sub' });
  let url = null, serial = 0;

  const load = async () => {
    const mine = ++serial;
    const frames = onion.checked && member ? onionFrames(member, f, S.onion.mode, S.onion.n, shot.duration).map((o) => o.f) : [];
    const q = new URLSearchParams({ f });
    if (solo.checked && member) { q.set('cast', member.id); q.set('cutout', '1'); }
    if (frames.length) q.set('onion', frames.join(','));
    msg.className = 'rg-guide-msg'; msg.textContent = 'Rendering the pose guide on the server…'; msg.hidden = false; img.hidden = true;
    try {
      const res = await fetch(`/api/shots/${shot.id}/guide.png?${q}`);
      if (!res.ok) {
        let why = '';
        try { why = (await res.json()).error; } catch { /* not JSON */ }
        throw new Error(why || `the studio answered ${res.status}`);
      }
      const blob = await res.blob();
      if (mine !== serial) return;
      if (url) URL.revokeObjectURL(url);
      url = URL.createObjectURL(blob);
      img.src = url; img.hidden = false; msg.hidden = true;
      caption.textContent = `Frame ${f} · ${solo.checked && member ? member.name : 'all characters'}` + (frames.length ? ` · ghosts at frames ${frames.join(', ')}` : '') + ' · no text is ever drawn into the image the model receives.';
    } catch (e) {
      if (mine !== serial) return;
      msg.className = 'rg-guide-msg error';
      msg.textContent = `The pose guide could not be rendered: ${e.message}`;
    }
  };
  solo.addEventListener('change', load);
  onion.addEventListener('change', load);

  const body = el('div', { class: 'rg-guide' },
    el('div', { class: 'rg-guide-opts' },
      el('label', { class: 'rg-check' }, solo, el('span', {}, member ? `Only ${member.name}` : 'Only the selected character')),
      el('label', { class: 'rg-check', title: 'Faint ghosts of the other poses, like the viewport’s onion skin' }, onion, el('span', {}, 'Onion ghosts'))),
    msg, img, caption);
  const done = ctx.modal('Pose guide — what the drawing model receives', body, [{ label: 'Close', value: null }]);
  document.querySelector('#modal-root .modal-wrap:last-child .modal')?.classList.add('rg-wide');
  load();
  await done;
  serial++;
  if (url) URL.revokeObjectURL(url);
}
