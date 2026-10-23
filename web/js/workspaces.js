// Design workspaces: each kind of thing is designed in its own place, by talking to the director there.
//   left   the items of the workspace's kinds (the Library list, narrowed), with "New <kind>"
//   center the open item: name and description, reference sheet, and for characters body, rig and markers (ws-center.js)
//   right  a director conversation scoped to the workspace and the item (director.js createChat)
// The switcher in the top bar (#ws-switch) moves between Studio and the workspaces. Where you are is kept in the URL hash,
//   #ws=character&asset=ast_1a2b&tab=body      (#ws=character&new=1 while a new character is being described)
// so a reload or a link returns there. Studio is the page as it always was: it has no ws in the hash.
//
// The Script workspace is the exception: it is a desk, not a place where items live. It has its own screen (script.js: the scenes,
// the screenplay, a conversation scoped to the project), mounted beside the three columns above and shown instead of them; its
// link is #ws=script&scene=<number>.
//
// Conversations are filed by the workspace and item they were opened for (GET /api/directors rows carry workspace and
// asset_id). A conversation that created an item (asset.created_by is the director's agent id) also belongs to that item,
// so the one in which you described a new character stays beside it once it exists.
import { el } from './ui.js';
import { createChat } from './director.js';
import { mount as mountLibrary } from './library.js';
import { mountCenter } from './ws-center.js';
import { gotoShot } from './review.js';
import { ORDER, WORKSPACES, workspaceOfKind } from './wsdata.js';

const root = document.documentElement;
const MEMORY = 'animator.ws.'; // + workspace: the item last open there
const remember = (ws, id) => { try { if (id) localStorage.setItem(MEMORY + ws, id); } catch { /* private mode */ } };
const recall = (ws) => { try { return localStorage.getItem(MEMORY + ws); } catch { return null; } };

export const readHash = () => {
  const p = new URLSearchParams(location.hash.slice(1)), ws = p.get('ws');
  return { ws: ORDER.includes(ws) ? ws : 'studio', asset: p.get('asset') || null, isNew: p.get('new') === '1', tab: p.get('tab') || 'sheet', scene: p.get('scene') || null };
};

export async function mount(host, ctx) {
  const S = { ws: 'studio', asset: null, isNew: false, tab: 'sheet', scene: null, built: null, libs: {}, loaded: ctx.state.assets.length > 0, fresh: false, created: null, center: null, chat: null, script: null, scriptBuilt: null };
  const switcher = document.getElementById('ws-switch');
  const assetDoc = () => ctx.state.assets.find((a) => a.id === S.asset) || null;
  const itemsOf = (ws) => ctx.state.assets.filter((a) => workspaceOfKind(a.kind) === ws);
  const madeSomething = (d) => ctx.state.assets.some((a) => a.created_by === d.agent);
  const ready = () => S.ws !== 'studio' && S.ws !== 'script' && S.chat && S.center; // a design workspace is open and built
  const nav = (next, how) => go(next, how).catch((e) => ctx.toast(e.message, 'error')); // for clicks and events: show a failure, never throw

  // ---- the URL ------------------------------------------------------------------------------------------------------------------
  function writeHash(how) {
    if (how === 'none') return;
    const p = new URLSearchParams(location.hash.slice(1));
    for (const k of ['ws', 'asset', 'new', 'tab', 'scene']) p.delete(k);
    if (S.ws !== 'studio') {
      p.set('ws', S.ws);
      if (S.ws === 'script' && S.scene) p.set('scene', S.scene);
      if (S.isNew) p.set('new', '1'); else if (S.asset) p.set('asset', S.asset);
      if (S.tab !== 'sheet' && !S.isNew && S.asset) p.set('tab', S.tab);
    }
    const url = location.pathname + location.search + (p.toString() ? `#${p}` : '');
    if (url === location.pathname + location.search + location.hash) return;
    history[how === 'push' ? 'pushState' : 'replaceState'](null, '', url);
  }

  // ---- the columns, built the first time a workspace is opened ---------------------------------------------------------------------
  // Two sets of three columns share the grid of #design (a set is `display: contents`): the design workspaces' and the Script's.
  const designSet = el('div', { class: 'ws-set', hidden: true });
  const scriptSet = el('div', { class: 'ws-set', hidden: true });
  host.append(designSet, scriptSet);
  function showSet(which) {
    host.querySelector(':scope > .ws-loading')?.remove();
    designSet.hidden = which !== 'design';
    scriptSet.hidden = which !== 'script';
  }
  const left = el('aside', { class: 'panel ws-left' });
  const heading = el('div', { class: 'ws-lh' });
  const center = el('section', { class: 'ws-center' });
  const right = el('aside', { class: 'panel ws-right' });
  // Which conversations this workspace lists: those opened for the open item (or that made it), or, while describing a new
  // item, the ones that have not made anything yet.
  const scope = (d) => {
    if (S.ws === 'studio' || d.workspace !== S.ws) return false;
    if (S.isNew) return !d.asset_id && !madeSomething(d);
    const a = assetDoc();
    return (!!S.asset && d.asset_id === S.asset) || (!!a && d.agent === a.created_by);
  };
  function emptyChat() {
    const W = WORKSPACES[S.ws], a = assetDoc();
    if (S.isNew || !a) {
      return [el('h3', {}, `Describe a new ${W.one}`), el('p', {}, `Say what it is in plain words. The director makes the ${W.one}, writes its design and can queue its reference sheet; it opens here as soon as it exists.`),
        el('p', { class: 'p-hint' }, W.example)];
    }
    return [el('h3', {}, `Talk to the director about “${a.name}”`), el('p', {}, 'Ask for changes in plain words. Your first message starts a conversation for this item.'),
      el('p', { class: 'p-hint' }, `In ${W.label} the director designs ${W.kinds.join(' and ')} items only; nothing outside this workspace changes.`)];
  }
  function quickFor() {
    const W = WORKSPACES[S.ws], a = assetDoc();
    if (S.isNew || !a) return W.quickNew.map(([l, t]) => [l, t, null]);
    return W.quickItem.map(([l, t]) => [l, t.replaceAll('{name}', a.name), null]);
  }

  function build() {
    if (S.built) return S.built;
    S.built = (async () => {
      const dir = el('div', { class: 'ws-dir' });
      designSet.replaceChildren(left, center, right);
      left.replaceChildren(heading);
      right.replaceChildren(dir);
      S.center = await mountCenter(center, ctx, {
        startNew: () => nav({ ws: S.ws, isNew: true }, 'push'),
        byHand: () => byHand(),
        fill: (t) => S.chat?.fill(t),
        ask: async (t) => { if (await S.chat?.send(t)) ctx.toast('The director has your request. Its answer appears on the right.', 'ok', 4500); },
        onTab: (tab) => { S.tab = tab; writeHash('replace'); },
      });
      S.chat = await createChat(dir, ctx, {
        key: null, follow: false, wait: false, need: () => '', quick: [],
        visible: scope,
        scope: () => ({ workspace: S.ws, asset_id: S.isNew ? null : S.asset }),
        newHint: () => (S.isNew ? `A fresh conversation for describing a new ${WORKSPACES[S.ws].one}.` : `A separate conversation about “${assetDoc()?.name}”, with its own memory.`) + ' The director here works only in this workspace.',
        payload: () => ({ selection: S.asset && !S.isNew ? { assetId: S.asset } : {} }),
        pills: () => {
          const a = assetDoc(), W = WORKSPACES[S.ws];
          return W ? [['Workspace', W.label], ...(S.isNew ? [['Item', `a new ${W.one}`]] : a ? [[W.one[0].toUpperCase() + W.one.slice(1), a.name]] : [])] : [];
        },
        placeholder: 'Tell the director what you want here…  (Enter sends, Shift+Enter adds a line)',
        empty: emptyChat,
      });
    })().catch((e) => { console.error('workspaces', e); designSet.replaceChildren(el('div', { class: 'empty error' }, `workspaces.js: ${e.message}`)); showSet('design'); throw e; });
    return S.built;
  }

  // The Script screen is loaded when it is first opened. Its tags and lists open things in the other workspaces through these.
  function buildScript() {
    if (S.scriptBuilt) return S.scriptBuilt;
    S.scriptBuilt = (async () => {
      const { mountScript } = await import('./script.js');
      S.script = await mountScript(scriptSet, ctx, {
        openAsset: (link) => {
          const ws = workspaceOfKind(link.kind);
          if (ws && link.asset_id) nav({ ws, asset: link.asset_id }, 'push'); else ctx.toast('That has no workspace of its own: find it in the Studio library.', 'warn');
        },
        openShot: async (shotId, frame, castId) => {
          await go({ ws: 'studio' }, 'push');
          await gotoShot(ctx, shotId, frame);
          if (castId) ctx.select('castId', castId);
        },
        onScene: (n) => { S.scene = n; if (S.ws === 'script') writeHash('replace'); },
      });
    })().catch((e) => { console.error('script', e); scriptSet.replaceChildren(el('div', { class: 'empty error' }, `script.js: ${e.message}`)); showSet('script'); S.scriptBuilt = null; throw e; });
    return S.scriptBuilt;
  }

  async function ensureLib(ws) {
    if (S.libs[ws]) return S.libs[ws];
    const W = WORKSPACES[ws], startNew = () => nav({ ws, isNew: true }, 'push');
    const box = el('div', { class: 'lib ws-lib', hidden: ws !== S.ws });
    S.libs[ws] = { box, ctl: null };
    left.append(box);
    S.libs[ws].ctl = await mountLibrary(box, ctx, {
      kinds: W.kinds, embedded: true, newLabel: `+ New ${W.one}`, search: `Search ${W.label.toLowerCase()}…`, onNew: startNew,
      empty: () => el('div', { class: 'empty' }, el('p', {}, `No ${W.label.toLowerCase()} yet.`), el('p', { class: 'p-hint' }, 'Describe one to the director on the right and it will make it.'),
        el('button', { class: 'primary', onclick: startNew }, `+ New ${W.one}`)),
    });
    return S.libs[ws];
  }
  async function byHand() { // a form instead of a conversation
    const lib = await ensureLib(S.ws);
    lib.ctl?.create(WORKSPACES[S.ws].kinds[0]);
  }

  // The wanted item when it belongs to this workspace, else the one last open here, else the first by name.
  function choose(ws, wanted) {
    const mine = itemsOf(ws), fits = (id) => mine.find((a) => a.id === id)?.id;
    return fits(wanted) || fits(recall(ws)) || [...mine].sort((x, y) => x.name.localeCompare(y.name))[0]?.id || null;
  }

  // ---- moving between workspaces and items --------------------------------------------------------------------------------------------
  // next: { ws, asset?, isNew?, tab? }. how: 'push' (a new history entry), 'replace', or 'none' (the URL already says it).
  async function go(next, how = 'push') {
    let ws = ORDER.includes(next.ws) ? next.ws : 'studio';
    if (ws !== 'studio' && ws !== 'script' && !next.isNew && next.asset && S.loaded) { // a link to an item: it opens in the workspace it belongs to
      let a = ctx.state.assets.find((x) => x.id === next.asset);
      if (!a) { await ctx.refresh('assets'); a = ctx.state.assets.find((x) => x.id === next.asset); } // made a moment ago, elsewhere
      ws = (a && workspaceOfKind(a.kind)) || ws;
    }
    S.ws = ws;
    root.dataset.ws = ws;
    document.title = ws === 'studio' ? 'Animator Studio' : `${WORKSPACES[ws].label} · Animator Studio`;
    for (const b of switcher?.querySelectorAll('button[data-ws]') || []) { const on = b.dataset.ws === ws; b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on)); }
    if (ws === 'studio') { S.asset = null; S.isNew = false; writeHash(how); return; }
    if (ws === 'script') {
      S.asset = null; S.isNew = false; S.tab = 'sheet';
      if (next.scene) S.scene = next.scene;
      await buildScript();
      if (S.ws !== ws) return; // another move came in while the screen was loaded
      showSet('script');
      writeHash(how);
      await S.script.show({ scene: next.scene || null });
      return;
    }
    await build();
    if (S.ws !== ws) return; // another move came in while the columns were built
    showSet('design');
    S.isNew = !!next.isNew;
    S.tab = next.tab || 'sheet';
    S.asset = S.isNew ? null : S.loaded ? choose(ws, next.asset) : next.asset || null; // before the library arrives, trust the link
    if (S.asset) remember(ws, S.asset);
    writeHash(how);
    await render();
    if (S.isNew && S.ws === ws) { if (S.loaded) await newConversation(); else S.fresh = true; } // which conversations made items is known once the library is
  }
  async function render() {
    const ws = S.ws;
    heading.replaceChildren(el('h2', {}, WORKSPACES[ws].label), el('span', { class: 'p-hint' }, `${itemsOf(ws).length} in the library`));
    await ensureLib(ws);
    if (S.ws !== ws) return;
    for (const [w, lib] of Object.entries(S.libs)) lib.box.hidden = w !== ws;
    const a = assetDoc();
    if (a && ctx.state.selection.assetId !== a.id) ctx.select('assetId', a.id); // the Studio's Library and the sheet below follow
    S.center.show({ ws, asset: a, isNew: S.isNew, tab: S.tab, loading: !S.loaded });
    S.chat.setQuick(quickFor());
    S.chat.sync();
  }
  // A fresh conversation for a new item: an empty one is reused rather than piling up blank chats.
  async function newConversation() {
    const empty = S.chat.list().filter(scope).find((d) => !(d.message_count || d.messages?.filter((m) => !m._local).length));
    if (empty) S.chat.open(empty.id); else await S.chat.create(true);
    S.chat.focus();
  }

  // ---- reacting to the studio ----------------------------------------------------------------------------------------------------------
  // The library changed (or arrived): act on an item the director just made, and keep the open item valid.
  function settle() {
    const c = S.created;
    if (c) {
      const made = ctx.state.assets.find((x) => x.id === c.id);
      if (made) {
        S.created = null;
        if (c.mine && workspaceOfKind(made.kind) === S.ws) {
          if (S.isNew || !S.asset) { nav({ ws: S.ws, asset: made.id }, 'replace'); return; }
          ctx.toast(`The director added “${made.name}” to ${WORKSPACES[S.ws].label}. Find it in the list.`, 'ok');
        }
      } else if (Date.now() - c.at > 10000) S.created = null;
    }
    if (!S.isNew) {
      const a = assetDoc(), home = a && workspaceOfKind(a.kind);
      if (home && home !== S.ws) { nav({ ws: home, asset: a.id }, 'replace'); return; } // it lives in another workspace
      if (!home) { S.asset = choose(S.ws, null); if (S.asset) remember(S.ws, S.asset); writeHash('replace'); } // deleted
    }
    render().catch((e) => console.error(e));
    if (S.isNew && S.fresh) { S.fresh = false; newConversation().catch((e) => console.error(e)); }
  }
  // Someone chose an item (a card, a "made from" chip, the Activity feed): open it in the workspace it belongs to.
  ctx.on('select', ({ kind, id }) => {
    if (kind !== 'assetId' || !ready()) return;
    if (!id) { if (S.asset) { S.asset = null; render().catch((e) => console.error(e)); } return; }
    if (id === S.asset && !S.isNew) return;
    const a = ctx.state.assets.find((x) => x.id === id), ws = a && workspaceOfKind(a.kind);
    if (ws) nav({ ws, asset: id, tab: ws === S.ws ? S.tab : 'sheet' }, ws === S.ws && !S.isNew ? 'replace' : 'push');
  });
  ctx.on('assets', () => { S.loaded = true; if (ready()) settle(); });
  ctx.on('event', (ev) => {
    if (!ready() || ev.type !== 'asset.created' || !ev.data?.asset_id) return;
    const conv = S.chat.current();
    S.created = { id: ev.data.asset_id, mine: !!conv && conv.agent === ev.agent, at: Date.now() };
    ctx.refresh('assets'); // settle() picks it up when the list arrives
  });

  // ---- the switcher and the URL's back and forward ----------------------------------------------------------------------------------------
  switcher?.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-ws]');
    if (b && b.dataset.ws !== S.ws) nav({ ws: b.dataset.ws }, 'push');
  });
  window.addEventListener('hashchange', () => {
    const h = readHash();
    const same = h.ws === 'script' ? S.ws === 'script' && (!h.scene || h.scene === S.scene)
      : h.ws === S.ws && h.isNew === S.isNew && h.asset === (S.isNew ? null : S.asset) && (h.isNew || h.ws === 'studio' || h.tab === S.tab);
    if (same) return;
    nav(h, 'replace'); // an edited or stale link settles on what exists, without a history entry of its own
  });
  nav(readHash(), 'replace'); // a reload or a link opens where the hash says
}
