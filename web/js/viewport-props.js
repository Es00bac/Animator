// Props that move, in the Rig & staging inspector (docs/design.md "Props that move"): what a layout block does over the shot (keys,
// who holds it and when) with the buttons to key it or let go of it, and a character's Pick up / Put down. `H` is the host
// interface provided by viewport.js. Every sentence says what the control does, since the person is not an animator.
import { el } from './ui.js';
import { objectAt } from './rig3d.js';
import { button, confirmBox, section } from './viewport-ui.js';
import { heldBy, holdAt, holdWords, holderName, isAnimated, keyWords, limbWords, movesWords } from './props.js';

// The "Movement" box of the selected block: a plain sentence about what it does, its keys and holds as lists, and the buttons.
// Returns {el, update(ob)}; update runs with the block as it is stored (its keys and holds), and rebuilds the lists only when they changed.
export function movementBox(H) {
  const words = el('div', { class: 'rg-status' });
  const keysBox = el('div', { class: 'rg-props-list' });
  const holdsBox = el('div', { class: 'rg-props-list' });
  const keyTip = 'Make this block stand where it is now at this frame (and turned as it is now). Between two keys it slides from one to the next; before the first key and after the last it stays put. Move or turn it first, then key it.';
  const keyBtn = button('Key it here', { ico: 'key', title: keyTip,
    onclick: () => { const o = H.selectedObject(); if (o) { H.stopPlayback(); H.act.keyObject(o.id, H.frame, {}); } } });
  const letGo = button('Let go here', { title: 'The character lets go of this block at this frame. It stays where the hand was; for setting it on something, use Put down in the character’s section.',
    onclick: () => { const o = H.selectedObject(); if (o) { H.stopPlayback(); H.act.releaseObject(o.id, H.frame); } } });
  const body = el('div', { class: 'rg-stack rg-props' }, words,
    el('div', { class: 'rg-row wrap' }, keyBtn, letGo), keysBox, holdsBox,
    el('div', { class: 'rg-sub' }, 'A block that moves is left out of background pictures, so it is never painted into a place it is not. A block a character holds is drawn in their hand.'));
  let sig = '';
  return {
    el: el('div', { class: 'rg-field' }, el('span', {}, 'Movement'), body),
    update(ob) {
      const shot = H.shot, f = H.frame;
      const now = holdAt(ob, f);
      words.textContent = movesWords(shot, ob, f);
      keyBtn.disabled = !!now;   // a block in a hand goes where the hand goes: it is keyed after it is let go
      keyBtn.title = now ? `It is in ${holderName(shot, now.cast_id)}’s hand at this frame: let go of it first, then it can be keyed.` : keyTip;
      letGo.hidden = !now; letGo.disabled = !now || f <= now.from;
      letGo.title = now ? (f <= now.from ? 'Move the playhead later than the frame where it was picked up' : `${holderName(shot, now.cast_id)} lets go of it at frame ${f}. It stays where the hand is then; Put down sets it on a surface.`) : letGo.title;
      const s = JSON.stringify([ob.id, ob.keys || [], ob.holds || [], (shot.cast || []).map((c) => c.name)]);
      if (s === sig) return;
      sig = s;
      keysBox.replaceChildren(...(ob.keys || []).map((k) => el('div', { class: 'rg-prop-row', title: 'A key: where this block is at that frame. Click to go there.' },
        el('button', { type: 'button', class: 'rg-prop-go', onclick: () => H.ctx.setFrame(k.f) }, '◆ ', keyWords(k)),
        el('button', { type: 'button', class: 'rg-prop-x', title: 'Remove this key', 'aria-label': `Remove the key at frame ${k.f}`,
          onclick: async () => { if (await confirmBox(H.ctx, 'Remove this key?', `${ob.name} will no longer be placed at frame ${k.f}; it moves between its other keys instead.`, 'Remove')) H.act.deleteObjectKey(ob.id, k.f); } }, '×'))));
      holdsBox.replaceChildren(...(ob.holds || []).map((h) => el('div', { class: 'rg-prop-row', title: 'A hold: the block follows that part of the character from the first frame to the last. Click to go to the first frame.' },
        el('button', { type: 'button', class: 'rg-prop-go', onclick: () => H.ctx.setFrame(h.from) }, '✋ ', holdWords(shot, h)),
        el('button', { type: 'button', class: 'rg-prop-x', title: 'Take this hold away: the block goes back to where its keys or its place say, and the character’s arm stays as it was', 'aria-label': `Remove the hold from frame ${h.from}`,
          onclick: async () => { if (await confirmBox(H.ctx, 'Remove this hold?', `${ob.name} will stop following ${holderName(shot, h.cast_id)}’s ${limbWords(h.joint)}. The character’s own movement is not changed.`, 'Remove')) H.act.deleteHold(ob.id, h.from); } }, '×'))));
    },
  };
}

// "Carrying": the selected character picks a block up or puts it down at the playhead. The studio solves the arm (leaning or squatting
// when the block is low) and starts or ends the block's hold; walks and turns keep the carrying arm steady.
export function carrySection(H) {
  const status = el('div', { class: 'rg-status' });
  const blocks = el('select', { class: 'rg-full', 'aria-label': 'Which block to pick up', title: 'The layout block to pick up' });
  blocks.addEventListener('change', () => sync());
  const where = el('select', { class: 'rg-full', 'aria-label': 'Where to put it down', title: 'Where the block is set down' });
  const pick = button('Pick up at this frame', { cls: 'primary', title: '', onclick: () => {
    if (!H.member || !blocks.value) return;
    H.stopPlayback();
    H.act.pickUp(H.member.id, blocks.value, H.frame).then((r) => { if (r) H.ctx.toast(`${H.member.name} picks up ${r.name} at frame ${r.holds_from}${r.bent_over ? `, ${r.bent_over}` : ''}.`, 'ok', 5000); });
  } });
  const put = button('Put down at this frame', { title: '', onclick: () => {
    if (!H.member) return;
    H.stopPlayback();
    H.act.putDown(H.member.id, H.frame, { onto: where.value || undefined }).then((r) => { if (r) H.ctx.toast(`${H.member.name} puts ${r.name} down at frame ${r.released_at}${r.on ? ` on the ${r.on}` : ''}.`, 'ok', 5000); });
  } });
  const hint = el('div', { class: 'rg-sub' });
  const body = el('div', { class: 'rg-stack' }, status, el('div', { class: 'rg-field' }, el('span', {}, 'Pick up'), blocks, pick),
    el('div', { class: 'rg-field' }, el('span', {}, 'Put down'), where, put), hint);
  let sig = '';
  const sync = () => {   // the pick-up button waits for a block to be chosen
    const m = H.member, f = H.frame;
    pick.disabled = !blocks.value || f < 1;
    pick.title = !m ? '' : f < 1 ? 'Move the playhead past frame 0: the reach comes first' : !blocks.value ? 'Choose the block to pick up first'
      : `${m.name} reaches for the block with a hand over the 8 frames before frame ${f}, takes it at frame ${f}, and from then on it follows the hand. They must stand within arm’s reach, so walk them next to it first.`;
  };
  return {
    el: section('carry', 'Pick up & put down', body, { hint: 'The character takes a layout block in a hand and carries it, or sets it down', needs: 'cast' }),
    update() {
      const m = H.member, shot = H.shot;
      body.classList.toggle('rg-off', !m);
      if (!m || !shot) return;
      const f = H.frame, held = heldBy(shot, m.id, f);
      const s = JSON.stringify([m.id, (shot.objects || []).map((o) => [o.id, o.name, o.holds || []]), f]);
      if (s !== sig) {
        sig = s;
        const free = (shot.objects || []).filter((o) => !held.some((h) => h.ob.id === o.id));
        const chosen = blocks.value;
        blocks.replaceChildren(el('option', { value: '' }, free.length ? 'Choose a block to pick up…' : 'No block to pick up'), ...free.map((o) => el('option', { value: o.id }, o.name)));
        if (free.some((o) => o.id === chosen)) blocks.value = chosen;
        const prev = where.value;
        where.replaceChildren(el('option', { value: '' }, 'On the floor in front of them'), ...free.map((o) => el('option', { value: o.id }, `On top of ${o.name}`)));
        if ([...where.options].some((o) => o.value === prev)) where.value = prev;
      }
      status.textContent = held.length ? `${m.name} holds ${held.map((h) => `${h.ob.name} (${limbWords(h.hold.joint)})`).join(' and ')} at this frame.` : `${m.name}’s hands are empty at this frame.`;
      sync();
      put.disabled = !held.length;
      put.title = held.length ? `${m.name} sets what they hold down at frame ${f}, upright, in front of them or on the block you chose; the hand reaches there, lets go, and the arm rests.` : `${m.name} holds nothing at frame ${f}.`;
      hint.textContent = 'Walks and turns keep the arm that carries a block steady. A block in a hand is drawn in the hand, never into the background picture.';
    },
  };
}

// The block as it is at the playhead (position and turn), for the block form: a held block cannot be placed by hand.
export function blockNow(H, ob) { return isAnimated(ob) ? objectAt(H.shot, ob, H.frame) : ob; }
