// Small inline SVG icons for the timeline (16 x 16, drawn with currentColor).
const NS = 'http://www.w3.org/2000/svg';
const SOLID = 'fill="currentColor" stroke="none"';
const ICONS = {
  first: `<path d="M3.2 3v10"/><path d="M13 3.4v9.2L6 8z" ${SOLID}/>`,
  prev: `<path d="M11.6 3.4v9.2L5 8z" ${SOLID}/>`,
  play: `<path d="M5 3v10l8.2-5z" ${SOLID}/>`,
  pause: `<rect x="3.8" y="3" width="3" height="10" rx=".7" ${SOLID}/><rect x="9.2" y="3" width="3" height="10" rx=".7" ${SOLID}/>`,
  next: `<path d="M4.4 3.4v9.2L11 8z" ${SOLID}/>`,
  last: `<path d="M12.8 3v10"/><path d="M3 3.4v9.2L10 8z" ${SOLID}/>`,
  loop: '<path d="M3 7.6V7a3 3 0 0 1 3-3h6.4M10.6 2L13 4l-2.4 2M13 8.4V9a3 3 0 0 1-3 3H3.6M5.4 14L3 12l2.4-2"/>',
  eye: '<path d="M1.5 8S4 3.6 8 3.6 14.5 8 14.5 8 12 12.4 8 12.4 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>',
  eyeoff: '<path d="M1.5 8S4 3.6 8 3.6c1 0 1.9.3 2.7.7M14.5 8S12 12.4 8 12.4c-1 0-1.9-.3-2.7-.7"/><path d="M2.5 13.5l11-11"/>',
  cel: '<path d="M3 13l.8-3.2 7-7 2.4 2.4-7 7z"/><path d="M9.6 4.2l2.4 2.4"/>',
  background: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="10.6" cy="6.3" r="1.2"/><path d="M2.4 12l3.5-3.6 2.5 2.4 1.8-1.6 3.4 2.8"/>',
  image: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="5.7" cy="6.4" r="1"/><path d="M2.6 12l3.6-3.4 2.4 2.2 2-1.8 3.2 3"/>',
  vector: '<path d="M3.2 12.2C4.2 6 6.2 4 8 4s3.8 2 4.8 8.2"/><rect x="1.8" y="11.2" width="2.8" height="2.8" rx=".5"/><rect x="11.4" y="11.2" width="2.8" height="2.8" rx=".5"/><circle cx="8" cy="4" r="1.4"/>',
  guide: '<path d="M8 2v12M2 8h12"/><circle cx="8" cy="8" r="3" stroke-dasharray="2 1.6"/>',
  title: '<path d="M3 4.2h10M8 4.2v8.6M6 12.8h4"/>',
  camera: '<rect x="1.8" y="4.5" width="9" height="7" rx="1.6"/><path d="M11 7.4l3.2-1.9v5L11 8.6z"/>',
  move: '<path d="M8 2v12M2 8h12M8 2L6.4 3.6M8 2l1.6 1.6M8 14l-1.6-1.6M8 14l1.6-1.6M2 8l1.6-1.6M2 8l1.6 1.6M14 8l-1.6-1.6M14 8l-1.6 1.6"/>',
  fit: '<path d="M3 6V3h3M10 3h3v3M13 10v3h-3M6 13H3v-3"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  minus: '<path d="M3 8h10"/>',
  help: '<circle cx="8" cy="8" r="6"/><path d="M6.2 6.3a1.9 1.9 0 1 1 2.6 1.8c-.6.3-.8.7-.8 1.4M8 11.6v.1"/>',
  pencil: '<path d="M3 13l.8-3.2 7-7 2.4 2.4-7 7z"/>',
  fill: '<path d="M2.5 11.5h2.8M7 11.5h2.8M11.5 11.5H14"/><rect x="2.5" y="4" width="3.2" height="5" rx=".6"/><rect x="9.3" y="4" width="3.2" height="5" rx=".6"/>',
  note: '<path d="M2.6 3.4h10.8v7H8.6L5.6 13.2v-2.8H2.6z"/><path d="M5.2 6.9h5.6"/>',
  cuts: '<rect x="2" y="4" width="12" height="8" rx="1.4"/><path d="M6.4 4v8M10 4v8"/>',
  block: '<path d="M8 2.2l5.4 2.8v6L8 13.8 2.6 11V5z"/><path d="M2.8 5.1L8 7.8l5.2-2.7M8 7.8v6"/>',
  cut: '<circle cx="4.4" cy="4.6" r="1.7"/><circle cx="4.4" cy="11.4" r="1.7"/><path d="M5.9 5.6L13.4 11.6M5.9 10.4L13.4 4.4"/>',
  scene: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><path d="M6.6 5.8l3.6 2.2-3.6 2.2z" fill="currentColor" stroke="none"/>',
  stop: `<rect x="4" y="4" width="8" height="8" rx="1.2" ${SOLID}/>`,
  sound: '<path d="M2.6 6.2h2.4L8.6 3.4v9.2L5 9.8H2.6z"/><path d="M10.8 5.6a3.4 3.4 0 0 1 0 4.8M12.6 3.9a5.8 5.8 0 0 1 0 8.2"/>',
  soundoff: '<path d="M2.6 6.2h2.4L8.6 3.4v9.2L5 9.8H2.6z"/><path d="M11 6l3 4M14 6l-3 4"/>',
  wave: '<path d="M2 8h1.2M4.6 5.4v5.2M7 3.4v9.2M9.4 5v6M11.8 6.4v3.2M14 8h-.2"/>',
  redo: '<path d="M13 8.2A5 5 0 1 1 11.3 4.4M13.2 2.4v3h-3"/>',
};

export function icon(name, size = 16) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 16 16');
  s.setAttribute('width', size); s.setAttribute('height', size);
  s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.5'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  s.setAttribute('aria-hidden', 'true'); s.classList.add('tl-ico');
  s.innerHTML = ICONS[name] || '';
  return s;
}
