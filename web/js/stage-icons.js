// Small inline SVG icons for the layers palette and the transform tools (16 x 16, drawn with currentColor).
const NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  eye: '<path d="M1.5 8S4 3.6 8 3.6 14.5 8 14.5 8 12 12.4 8 12.4 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>',
  eyeoff: '<path d="M1.5 8S4 3.6 8 3.6c1 0 1.9.3 2.7.7M14.5 8S12 12.4 8 12.4c-1 0-1.9-.3-2.7-.7"/><path d="M2.5 13.5l11-11"/>',
  lock: '<rect x="3.4" y="7.2" width="9.2" height="6.6" rx="1.5"/><path d="M5.4 7.2V5.4a2.6 2.6 0 0 1 5.2 0v1.8"/>',
  unlock: '<rect x="3.4" y="7.2" width="9.2" height="6.6" rx="1.5"/><path d="M5.4 7.2V5.4a2.6 2.6 0 0 1 4.9-1.2"/>',
  cel: '<path d="M3 13l.8-3.2 7-7 2.4 2.4-7 7z"/><path d="M9.6 4.2l2.4 2.4"/>',
  background: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="10.6" cy="6.3" r="1.2"/><path d="M2.4 12l3.5-3.6 2.5 2.4 1.8-1.6 3.4 2.8"/>',
  image: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="5.7" cy="6.4" r="1"/><path d="M2.6 12l3.6-3.4 2.4 2.2 2-1.8 3.2 3"/>',
  vector: '<path d="M3.2 12.2C4.2 6 6.2 4 8 4s3.8 2 4.8 8.2"/><rect x="1.8" y="11.2" width="2.8" height="2.8" rx=".5"/><rect x="11.4" y="11.2" width="2.8" height="2.8" rx=".5"/><circle cx="8" cy="4" r="1.4"/>',
  guide: '<path d="M8 2v12M2 8h12"/><circle cx="8" cy="8" r="3" stroke-dasharray="2 1.6"/>',
  title: '<path d="M3 4.2h10M8 4.2v8.6M6 12.8h4"/>',
  layers: '<path d="M8 2.2l6 3.1-6 3.1-6-3.1z"/><path d="M2 8.1l6 3.1 6-3.1"/><path d="M2 10.9l6 3.1 6-3.1"/>',
  dock: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><path d="M6.2 3v10"/>',
  float: '<rect x="2" y="2.6" width="8.6" height="6.8" rx="1.3"/><rect x="5.6" y="6.6" width="8.4" height="6.8" rx="1.3"/>',
  x: '<path d="M4 4l8 8M12 4l-8 8"/>',
  transform: '<rect x="3.2" y="4.6" width="9.6" height="8" rx="1"/><path d="M8 4.6V2.2"/><circle cx="8" cy="1.8" r=".9"/>',
};

export function icon(name, size = 14) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 16 16');
  s.setAttribute('width', size); s.setAttribute('height', size);
  s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.5'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  s.setAttribute('aria-hidden', 'true'); s.classList.add('stg-ico');
  s.innerHTML = ICONS[name] || '';
  return s;
}
