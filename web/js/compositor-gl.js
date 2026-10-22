// Draws camera-mapped plates (docs/design.md "Camera-mapped plates"): the plate seen through the staging camera at one or
// more instants (motion blur), averaged. The per-pixel rule is compose.py's: the frame pixel center q shows the plate at
// (H q).xy / (H q).z where (H q).z > 0, transparent outside the plate, faded by the feather bands.
//
// WebGL2 does it in a fragment shader on one shared offscreen canvas (one texture per plate image, trilinear with
// mipmaps). Without WebGL a CPU sampler does the same arithmetic (bilinear, at most 4 blur samples, ~1 megapixel-sample).
// render() returns a canvas that holds the picture; it is reused by the next call, so draw it right away. renderStack()
// draws several plates over each other (normal blend, each with its opacity) into that canvas, so a stack of plates costs
// one trip of the pixels back to the 2D canvas, which is what takes the time (about 20 ns per pixel).
//
// A plan may carry a holdout mask ({w, h, data, invert}, compositor-matte.js: layout blocks seen through the staging camera on
// a half-resolution grid). The picture is multiplied by it (by one minus it when inverted), smoothed up bilinearly to the
// output pixels like compose.block_matte does: the GPU draws it from a LINEAR-filtered R8 texture, the CPU with maskPixels().
import { maskPixels } from './compositor-matte.js';

export const MAX_SAMPLES = 8;     // blur samples the shader averages (the loop bound)
const MAX_TEXTURES = 10;          // plates kept on the GPU; the least recently used one goes first
const CPU_SAMPLES = 4, CPU_SAMPLE_PIXELS = 1000000;   // without WebGL: blur samples per plate, and pixels x samples to draw

const VERT = `#version 300 es
void main() {
  vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;

// uH[i] takes a frame pixel (x, y, 1) to the plate (columns are the matrix columns); an all-zero one shows nothing but still
// counts in the average. The texture gradients come from the homography itself, so the mip level is exact right up to the
// plate's edge and the horizon.
const FRAG = `#version 300 es
precision highp float;
uniform sampler2D uTex;
uniform sampler2D uMask;   // holdout mask (R8, a half-resolution grid of the output, bilinear)
uniform int uMaskMode;     // 0: no mask, 1: multiply the picture by it, 2: by one minus it
uniform vec2 uOut;      // output size in pixels
uniform vec2 uOrigin;   // the part of the output the canvas shows: its top-left pixel
uniform vec2 uCanvas;   // and its size in pixels (the whole output unless a plan asks for a part)
uniform vec2 uFrame;    // shot frame in pixels
uniform vec2 uSize;     // plate size in pixels
uniform vec4 uBand;     // feather widths left, top, right, bottom in plate pixels (0 = that edge does not fade)
uniform int uN;
uniform float uOpacity;
uniform mat3 uH[${MAX_SAMPLES}];
out vec4 outColor;

float ease(float t) { t = clamp(t, 0.0, 1.0); return t * t * (3.0 - 2.0 * t); }

void main() {
  vec2 scale = uFrame / uOut;
  vec2 pix = vec2(gl_FragCoord.x + uOrigin.x, uOrigin.y + uCanvas.y - gl_FragCoord.y);   // pixel center in the whole output, y down
  vec3 q = vec3(pix * scale, 1.0);
  vec4 acc = vec4(0.0);
  for (int i = 0; i < ${MAX_SAMPLES}; i++) {
    if (i >= uN) break;
    mat3 h = uH[i];
    vec3 p = h * q;
    if (!(p.z > 0.0)) continue;
    float iz = 1.0 / p.z;
    vec2 uv = p.xy * iz;
    if (uv.x < 0.0 || uv.y < 0.0 || uv.x > uSize.x || uv.y > uSize.y) continue;
    vec2 dx = (h[0].xy - uv * h[0].z) * iz * scale.x;
    vec2 dy = (h[1].xy - uv * h[1].z) * iz * scale.y;
    vec4 c = textureGrad(uTex, uv / uSize, dx / uSize, dy / uSize);
    float sx = min(uBand.x > 0.0 ? uv.x / uBand.x : 1.0, uBand.z > 0.0 ? (uSize.x - uv.x) / uBand.z : 1.0);
    float sy = min(uBand.y > 0.0 ? uv.y / uBand.y : 1.0, uBand.w > 0.0 ? (uSize.y - uv.y) / uBand.w : 1.0);
    acc += c * (ease(sx) * ease(sy));
  }
  outColor = acc * (uOpacity / float(uN));
  if (uMaskMode != 0) {
    float m = texture(uMask, pix / uOut).r;
    outColor *= uMaskMode == 2 ? 1.0 - m : m;
  }
}`;

// Row-major 3x3 -> the column-major floats of a GLSL mat3, scaled so the largest entry is 1 (the picture of a homography
// does not change when it is scaled by a positive number).
function writeMat3(Hm, out, at) {
  let big = 0;
  for (const v of Hm) big = Math.max(big, Math.abs(v));
  const k = big > 0 ? 1 / big : 0;
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) out[at + c * 3 + r] = Hm[r * 3 + c] * k;
}

function makeGL(onLost) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 8;
  canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); onLost(canvas); });
  const gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: false });
  if (!gl) return null;
  const shader = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(`plate shader: ${gl.getShaderInfoLog(s)}`);
    return s;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, shader(gl.VERTEX_SHADER, VERT));
  gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FRAG));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(`plate shader: ${gl.getProgramInfoLog(prog)}`);
  const u = {};
  for (const n of ['uTex', 'uMask', 'uMaskMode', 'uOut', 'uOrigin', 'uCanvas', 'uFrame', 'uSize', 'uBand', 'uN', 'uOpacity', 'uH']) u[n] = gl.getUniformLocation(prog, n);
  gl.bindVertexArray(gl.createVertexArray());
  const aniso = gl.getExtension('EXT_texture_filter_anisotropic');
  // The holdout mask lives on texture unit 1 (a 1 x 1 one until a plan brings its own, so the unit is always complete).
  gl.useProgram(prog);
  gl.uniform1i(u.uMask, 1);
  const maskTex = gl.createTexture();
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D, maskTex);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, 1, 1, 0, gl.RED, gl.UNSIGNED_BYTE, new Uint8Array([255]));
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
  for (const [p, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, p, v);
  gl.activeTexture(gl.TEXTURE0);
  return {
    canvas, gl, prog, u, aniso, maxAniso: aniso ? gl.getParameter(aniso.MAX_TEXTURE_MAX_ANISOTROPY_EXT) : 1,
    textures: new Map(), data: new Float32Array(9 * MAX_SAMPLES), mask: { tex: maskTex, data: null, w: 1, h: 1 },
  };
}

// Put a plan's holdout mask on texture unit 1 (nothing is sent again for the mask that is already there: masks are never
// changed once made).
function uploadMask(st, mask) {
  const { gl } = st, held = st.mask;
  if (held.data === mask.data) return;
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D, held.tex);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
  if (held.w === mask.w && held.h === mask.h && held.data) gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, mask.w, mask.h, gl.RED, gl.UNSIGNED_BYTE, mask.data);
  else gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, mask.w, mask.h, 0, gl.RED, gl.UNSIGNED_BYTE, mask.data);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
  gl.activeTexture(gl.TEXTURE0);
  held.data = mask.data; held.w = mask.w; held.h = mask.h;
}

function plateTexture(st, key, img) {
  const { gl, textures } = st;
  let tex = textures.get(key);
  if (tex) { textures.delete(key); textures.set(key, tex); return tex; }   // most recently used goes last
  tex = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);          // plates are blended premultiplied, like compose.py's RGBa
  gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);   // the PNG's bytes, as PIL reads them
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, img);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  if (st.aniso) gl.texParameterf(gl.TEXTURE_2D, st.aniso.TEXTURE_MAX_ANISOTROPY_EXT, Math.min(4, st.maxAniso));
  textures.set(key, tex);
  while (textures.size > MAX_TEXTURES) {
    const [old] = textures.keys();
    gl.deleteTexture(textures.get(old));
    textures.delete(old);
  }
  return tex;
}

function sizeCanvas(st, ow, oh) {
  const { gl, canvas } = st;
  if (canvas.width !== ow || canvas.height !== oh) { canvas.width = ow; canvas.height = oh; }
  gl.viewport(0, 0, ow, oh);
}

function drawGL(st, key, img, plan, W, H, ow, oh, opacity = 1, rect = [0, 0, ow, oh]) {
  const { gl, canvas, u } = st;
  const tex = plateTexture(st, key, img);
  gl.useProgram(st.prog);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.uniform1i(u.uTex, 0);
  if (plan.mask) uploadMask(st, plan.mask);
  gl.uniform1i(u.uMaskMode, plan.mask ? (plan.mask.invert ? 2 : 1) : 0);
  gl.uniform2f(u.uOut, ow, oh);
  gl.uniform2f(u.uOrigin, rect[0], rect[1]);
  gl.uniform2f(u.uCanvas, rect[2], rect[3]);
  gl.uniform2f(u.uFrame, W, H);
  gl.uniform2f(u.uSize, img.naturalWidth, img.naturalHeight);
  gl.uniform4f(u.uBand, plan.band[0], plan.band[1], plan.band[2], plan.band[3]);
  const homs = plan.homs.slice(0, MAX_SAMPLES);
  st.data.fill(0);
  homs.forEach((Hm, i) => { if (Hm) writeMat3(Hm, st.data, i * 9); });
  gl.uniform1i(u.uN, homs.length);
  gl.uniform1f(u.uOpacity, opacity);
  gl.uniformMatrix3fv(u.uH, false, st.data);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  return canvas;
}

// ---- Without WebGL: the same arithmetic on the CPU ------------------------------------------------------------
// The plate's premultiplied RGBA bytes, in an array of our own (the one getImageData() hands out is about ten times slower to
// read in a tight loop).
function plateBytes(cache, key, img) {
  let p = cache.get(key);
  if (p) { cache.delete(key); cache.set(key, p); return p; }
  const w = img.naturalWidth, h = img.naturalHeight;
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const g = c.getContext('2d', { willReadFrequently: true });
  g.drawImage(img, 0, 0);
  const px = new Uint8Array(w * h * 4);
  px.set(g.getImageData(0, 0, w, h).data);           // straight alpha
  for (let i = 0; i < px.length; i += 4) {
    const a = px[i + 3];
    if (a === 255) continue;
    px[i] = (px[i] * a + 127) / 255; px[i + 1] = (px[i + 1] * a + 127) / 255; px[i + 2] = (px[i + 2] * a + 127) / 255;
  }
  p = { w, h, px };
  cache.set(key, p);
  while (cache.size > 3) cache.delete(cache.keys().next().value);
  return p;
}

// Add the plate seen through Hm (frame pixels -> plate pixels), weighted by `weight`, into acc (premultiplied floats, 0..255).
// Written with plain locals and no closures so the JIT turns it into a tight loop.
function sampleInto(acc, plate, Hm, band, weight, W, H, ow, oh) {
  const iw = plate.w, ih = plate.h, px = plate.px;
  const h0 = Hm[0], h1 = Hm[1], h2 = Hm[2], h3 = Hm[3], h4 = Hm[4], h5 = Hm[5], h6 = Hm[6], h7 = Hm[7], h8 = Hm[8];
  const sx = W / ow, sy = H / oh;
  const bl = band[0], bt = band[1], br = band[2], bb = band[3];
  const feather = bl > 0 || bt > 0 || br > 0 || bb > 0;
  for (let y = 0; y < oh; y++) {
    const qy = (y + 0.5) * sy, qx = 0.5 * sx;
    let zn = h6 * qx + h7 * qy + h8, un = h0 * qx + h1 * qy + h2, vn = h3 * qx + h4 * qy + h5;
    const dz = h6 * sx, du = h0 * sx, dv = h3 * sx;
    let o = y * ow * 4;
    for (let x = 0; x < ow; x++) {
      const z = zn, uu = un, vv = vn, at = o;
      zn += dz; un += du; vn += dv; o += 4;
      if (!(z > 0)) continue;
      const u = uu / z, v = vv / z;
      if (u < 0 || v < 0 || u > iw || v > ih) continue;
      let fx = u - 0.5, fy = v - 0.5;                       // bilinear between texel centers, edges clamped
      if (fx < 0) fx = 0; else if (fx > iw - 1) fx = iw - 1;
      if (fy < 0) fy = 0; else if (fy > ih - 1) fy = ih - 1;
      const x0 = fx | 0, y0 = fy | 0, x1 = x0 + 1 < iw ? x0 + 1 : x0, y1 = y0 + 1 < ih ? y0 + 1 : y0;
      const tx = fx - x0, ty = fy - y0;
      const w00 = (1 - tx) * (1 - ty), w10 = tx * (1 - ty), w01 = (1 - tx) * ty, w11 = tx * ty;
      const i00 = (y0 * iw + x0) << 2, i10 = (y0 * iw + x1) << 2, i01 = (y1 * iw + x0) << 2, i11 = (y1 * iw + x1) << 2;
      let m = weight;
      if (feather) {                                         // smoothstep fade toward the edges that have a band
        let ex = 1, ey = 1, t;
        if (bl > 0) ex = u / bl;
        if (br > 0) { t = (iw - u) / br; if (t < ex) ex = t; }
        if (bt > 0) ey = v / bt;
        if (bb > 0) { t = (ih - v) / bb; if (t < ey) ey = t; }
        ex = ex < 0 ? 0 : ex > 1 ? 1 : ex; ey = ey < 0 ? 0 : ey > 1 ? 1 : ey;
        m *= ex * ex * (3 - 2 * ex) * ey * ey * (3 - 2 * ey);
      }
      acc[at] += (px[i00] * w00 + px[i10] * w10 + px[i01] * w01 + px[i11] * w11) * m;
      acc[at + 1] += (px[i00 + 1] * w00 + px[i10 + 1] * w10 + px[i01 + 1] * w01 + px[i11 + 1] * w11) * m;
      acc[at + 2] += (px[i00 + 2] * w00 + px[i10 + 2] * w10 + px[i01 + 2] * w01 + px[i11 + 2] * w11) * m;
      acc[at + 3] += (px[i00 + 3] * w00 + px[i10 + 3] * w10 + px[i01 + 3] * w01 + px[i11 + 3] * w11) * m;
    }
  }
}

function drawCPU(state, key, img, plan, W, H, ow, oh) {
  let homs = plan.homs;
  if (homs.length > CPU_SAMPLES) homs = Array.from({ length: CPU_SAMPLES }, (_, i) => homs[Math.round((i * (homs.length - 1)) / (CPU_SAMPLES - 1))]);
  // A blurred plate has little detail to lose: more samples are drawn smaller, so a plate costs about the same either way.
  const k = Math.min(1, Math.sqrt(CPU_SAMPLE_PIXELS / (ow * oh * Math.max(1, homs.filter(Boolean).length))));
  if (k < 1) { ow = Math.max(8, Math.round(ow * k)); oh = Math.max(8, Math.round(oh * k)); }
  const plate = plateBytes(state.bytes, key, img);
  const n = ow * oh * 4;     // the buffers only ever grow, so plates of different sizes do not reallocate them
  if (!state.acc || state.acc.length < n) { state.acc = new Float32Array(n); state.out = new Uint8ClampedArray(n); }
  const acc = state.acc, d = state.out.subarray(0, n);
  acc.fill(0, 0, n);
  for (const Hm of homs) if (Hm) sampleInto(acc, plate, Hm, plan.band, 1 / homs.length, W, H, ow, oh);
  const c = state.canvas || (state.canvas = document.createElement('canvas'));
  if (c.width !== ow || c.height !== oh) { c.width = ow; c.height = oh; }
  const mk = plan.mask ? maskPixels(plan.mask, ow, oh) : null, flip = plan.mask && plan.mask.invert;   // the holdout: it only scales alpha
  for (let i = 0, p = 0; i < n; i += 4, p++) {
    const a = acc[i + 3];
    if (!(a > 0)) { d[i] = d[i + 1] = d[i + 2] = d[i + 3] = 0; continue; }
    const inv = 255 / a;                                  // putImageData wants straight alpha
    d[i] = acc[i] * inv; d[i + 1] = acc[i + 1] * inv; d[i + 2] = acc[i + 2] * inv;
    d[i + 3] = mk ? a * ((flip ? 255 - mk[p] : mk[p]) / 255) : a;
  }
  c.getContext('2d').putImageData(new ImageData(d, ow, oh), 0, 0);
  return c;
}

// createPlateRenderer({webgl}) -> {render, renderStack, warm, clear}
//   render(key, img, plan, W, H, ow, oh) -> {canvas, backend, rect} | null  one plate, on the GPU or else the CPU
//   renderStack(items, W, H, ow, oh) -> {canvas, backend, rect} | null      items [{key, img, plan, opacity}] bottom to top;
//                                                                           GPU only (null: draw them one by one with render)
//   rect  [x, y, w, h] in output pixels: the part of the ow x oh picture the canvas holds (all of it, unless plan.rect asked for
//         less, which saves reading back what is empty: a holdout only covers where its blocks are)
//   key   identifies the plate image (a texture is kept for it), img its decoded <img>
//   plan  platePlan() of compositor-plate.js: {homs, band, live}, plus {mask} for a holdout (see the top of this file)
//   W, H  the shot frame; ow, oh the size of the picture wanted (the whole frame seen through the staging camera)
// Never throws: a failing GL path falls back to the CPU sampler, and a failing CPU path gives null.
export function createPlateRenderer({ webgl = true } = {}) {
  let st = null, glOff = !webgl, fails = 0;
  const cpu = { bytes: new Map(), acc: null, out: null, canvas: null };

  const glState = () => {
    if (glOff) return null;
    if (st && st.gl.isContextLost()) st = null;
    if (st) return st;
    try {
      st = makeGL((canvas) => { if (st && st.canvas === canvas) st = null; });
    } catch (e) { console.warn('plates: WebGL failed, drawing on the CPU instead', e); st = null; }
    if (!st) glOff = true;
    return st;
  };
  const failed = (e) => { console.warn('plates: WebGL draw failed', e); if (++fails >= 3) glOff = true; };

  return {
    render(key, img, plan, W, H, ow, oh) {
      const s = glState();
      if (s) {
        try {
          const rect = plan.rect || [0, 0, ow, oh];
          sizeCanvas(s, rect[2], rect[3]);
          s.gl.disable(s.gl.BLEND);
          return { canvas: drawGL(s, key, img, plan, W, H, ow, oh, 1, rect), backend: 'webgl', rect };
        } catch (e) { failed(e); }
      }
      try { return { canvas: drawCPU(cpu, key, img, plan, W, H, ow, oh), backend: 'cpu', rect: [0, 0, ow, oh] }; } catch (e) {
        console.error('plates: could not draw a camera-mapped plate', e);
        return null;
      }
    },
    renderStack(items, W, H, ow, oh) {
      const s = glState();
      if (!s) return null;
      try {
        const { gl } = s;
        let x0 = ow, y0 = oh, x1 = 0, y1 = 0;   // the part of the picture that any of the plates covers
        for (const it of items) {
          const [x, y, w, h] = it.plan.rect || [0, 0, ow, oh];
          x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x + w); y1 = Math.max(y1, y + h);
        }
        const rect = [x0, y0, x1 - x0, y1 - y0];
        sizeCanvas(s, rect[2], rect[3]);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);   // premultiplied "over"
        for (const it of items) drawGL(s, it.key, it.img, it.plan, W, H, ow, oh, it.opacity, rect);
        gl.disable(gl.BLEND);
        return { canvas: s.canvas, backend: 'webgl', rect };
      } catch (e) { failed(e); return null; }
    },
    // Get the plate ready before it is first drawn (the GPU context and shader, its texture; else its pixels), so playback
    // does not stall when a plate comes into view for the first time.
    warm(key, img) {
      try {
        const s = glState();
        if (s) plateTexture(s, key, img);
        else plateBytes(cpu.bytes, key, img);
      } catch (e) { console.warn('plates: could not prepare a plate', e); }
    },
    clear() {
      if (st && !st.gl.isContextLost()) for (const t of st.textures.values()) st.gl.deleteTexture(t);
      if (st) st.textures.clear();
      cpu.bytes.clear(); cpu.acc = cpu.out = null;
    },
  };
}
