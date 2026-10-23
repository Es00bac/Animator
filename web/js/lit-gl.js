// The lit animatic on the GPU (docs/design.md "Lit look"): WebGL2, the same picture as animator/lit_render.py and lit-cpu.js. Change the three together.
//
// One frame: the sky and the floor (a full-screen pass that also writes their depth), then every opaque block and character as triangles into a
// 4x multisampled float target, then the see-through blocks blended over it far to near. The target is resolved, the characters outlined, what is
// bright (and what glows) blurred at a quarter of the size and added back, and the result square-rooted to the canvas. Light is added in linear space.
import { apply, blockMatrix, cameraAt, objectsAt } from './rig3d.js';
import { effectiveLook, lightsAt } from './lit-data.js';
import { buildBlock, buildFigure, EYE_DIRS, MOUTH } from './lit-geom.js';
import { C, MOUTHS, makeScene, lightCoef } from './lit-shade.js';
import { figureBoxes, viewOf } from './lit-cpu.js';

const NEAR = 0.05, FAR = 4000, MAXL = 8, MAXF = 12;

// Whether any of a block can be on the picture: not wholly behind the lens, nor wholly off one side of it (its bounding box, through the camera). A scene holds
// every set its cuts visit (an episode's opening: 1,667 blocks) and one cut sees a few dozen; a block left out changes no pixel, since blocks cast no shadows.
function inView(ob, V) {
  const R = blockMatrix(ob), [w, h, d] = (ob.size || [1, 1, 1]).map((v) => Math.max(Math.abs(+v), 1e-3)), pos = ob.pos || [0, 0, 0];
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, behind = 0;
  for (const y of [0, h]) {
    for (const [sx, sz] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
      const q = apply(R, [sx * w / 2, y, sz * d / 2]);
      const dx = pos[0] + q[0] - V.E[0], dy = pos[1] + q[1] - V.E[1], dz = pos[2] + q[2] - V.E[2];
      const z = dx * V.fwd[0] + dy * V.fwd[1] + dz * V.fwd[2];
      if (z <= NEAR) { behind++; continue; }
      const k = V.focal / z, x = V.cx + (dx * V.right[0] + dy * V.right[1] + dz * V.right[2]) * k, yy = V.cy - (dx * V.up[0] + dy * V.up[1] + dz * V.up[2]) * k;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (yy < y0) y0 = yy;
      if (yy > y1) y1 = yy;
    }
  }
  if (behind === 8) return false;
  if (behind) return true;   // through the lens plane: its outline on the picture is not this box
  return x1 >= 0 && y1 >= 0 && x0 <= V.w && y0 <= V.h;
}
const f2 = (x) => (Number.isInteger(x) ? `${x}.0` : String(x));
const v2 = (a) => `vec2(${f2(a[0])}, ${f2(a[1])})`;
const v3 = (a) => `vec3(${a.map(f2).join(', ')})`;

const HEAD = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D;
uniform vec3 uEye, uRight, uUp, uFwd;
uniform vec3 uCam;          // focal length in pixels, principal point x, y
uniform vec2 uRes;
uniform vec3 uAmbE;         // ambient * exposure
uniform int uNL;
uniform vec4 uLRole[${MAXL}];   // x role (0 key, 1 fill, 2 rim, 3 practical); y 1 when it has a direction (else a position); z 1 / radius^2
uniform vec3 uLRgb[${MAXL}];    // color * intensity (* exposure for key and fill)
uniform vec3 uLVec[${MAXL}];    // direction (toward the light) or position
uniform vec3 uSkyTop, uSkyHor, uFogColor, uGround;
uniform vec4 uFog;          // near, far, 1 when there is fog
uniform vec2 uFloor;        // 1 when the camera is above the floor; the focal scale of the grid
uniform vec4 uFig[${MAXF}]; // x, z of a character's feet, 1 / radius^2
uniform int uNFig;
float sstep(float a, float b, float x) { float t = clamp((x - a) / (b - a), 0.0, 1.0); return t * t * (3.0 - 2.0 * t); }
vec3 fogMix(vec3 rgb, float dist) {
  if (uFog.z < 0.5) return rgb;
  return mix(rgb, uFogColor, sstep(uFog.x, uFog.y, dist));
}
// the light on a surface: P position, N and V unit normal and unit vector to the eye, A albedo, sp specular strength
vec3 shadeSurface(vec3 P, vec3 N, vec3 V, vec3 A, float sp, bool figure, bool rim, vec2 specEdge) {
  vec3 irr = uAmbE, spec = vec3(0.0);
  float fres = -1.0;
  for (int i = 0; i < ${MAXL}; i++) {
    if (i >= uNL) break;
    float role = uLRole[i].x;
    vec3 ldir; float d2 = -1.0;
    if (uLRole[i].y > 0.5) ldir = uLVec[i];
    else { vec3 dv = uLVec[i] - P; d2 = dot(dv, dv); ldir = dv / sqrt(max(d2, 1e-8)); }
    float ndl = dot(N, ldir);
    vec3 c = uLRgb[i];
    if (role > 1.5 && role < 2.5) {
      if (!rim) continue;
      if (fres < 0.0) fres = 1.0 - clamp(dot(N, V), 0.0, 1.0);
      float m = sstep(${f2(C.RIM_FRES[0])}, ${f2(C.RIM_FRES[1])}, fres) * sstep(${f2(C.RIM_FACE[0])}, ${f2(C.RIM_FACE[1])}, ndl);
      spec += (A * ${f2(1 - C.RIM_BASE)} + ${f2(C.RIM_BASE)}) * m * c;
      continue;
    }
    float stp = role < 0.5 ? sstep(${f2(C.KEY_EDGE[0])}, ${f2(C.KEY_EDGE[1])}, ndl) : role < 1.5 ? sstep(${f2(C.FILL_EDGE[0])}, ${f2(C.FILL_EDGE[1])}, ndl) : sstep(${f2(C.KEY_EDGE[0])}, ${f2(C.KEY_EDGE[1])}, ndl);
    if (role > 2.5 && d2 >= 0.0) stp *= 1.0 / (1.0 + d2 * uLRole[i].z);
    irr += c * stp;
    if (sp > 0.0 && (role < 0.5 || role > 2.5)) {
      vec3 H = ldir + V;
      float hl = sstep(specEdge.x, specEdge.y, dot(N, H) / sqrt(max(dot(H, H), 1e-8))) * stp * sp;
      spec += c * hl;
    }
  }
  vec3 rgb = A * irr + spec;
  if (figure) {
    if (fres < 0.0) fres = 1.0 - clamp(dot(N, V), 0.0, 1.0);
    rgb += uSkyHor * (A * 0.6 + 0.4) * (sstep(${f2(C.SKY_RIM_FRES[0])}, ${f2(C.SKY_RIM_FRES[1])}, fres) * ${f2(C.SKY_RIM)});
  }
  return rgb;
}
// the depth a camera-space depth z gets (the same for the meshes and for the floor, which writes its own)
float depthOf(float z) { return ${f2(FAR / (FAR - NEAR))} - ${f2((FAR * NEAR) / (FAR - NEAR))} / z; }
vec3 skyAt(vec3 r, float rn) {
  float e = r.y / rn;
  float t = clamp(e * ${f2(1 / C.SKY_LIFT)}, 0.0, 1.0);
  t = t * t * (3.0 - 2.0 * t);
  vec3 rgb = mix(uSkyHor, uSkyTop, t);
  if (uFog.z > 0.5) rgb = mix(rgb, uFogColor, 1.0 - sstep(0.0, ${f2(C.FOG_SKY_BAND)}, e));
  return rgb;
}
`;

const MESH_VS = `${HEAD}
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNrm;
layout(location = 2) in vec3 aSph;
layout(location = 3) in float aMat;
out vec3 vPos; out vec3 vNrm; out vec3 vSph; flat out int vMat;
void main() {
  vec3 d = aPos - uEye;
  float x = dot(d, uRight), y = dot(d, uUp), z = dot(d, uFwd);
  float zc = max(z, 0.0001);
  float px = uCam.y + x * uCam.x / zc, py = uCam.z - y * uCam.x / zc;
  gl_Position = vec4((px / uRes.x * 2.0 - 1.0) * zc, (1.0 - py / uRes.y * 2.0) * zc, (depthOf(zc) * 2.0 - 1.0) * zc, zc);
  if (z <= ${f2(NEAR)}) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);   // behind the lens: not drawn
  vPos = aPos; vNrm = aNrm; vSph = aSph; vMat = int(aMat + 0.5);
}`;

const MESH_FS = `${HEAD}
uniform sampler2D uMat;     // a material row: 4 texels
uniform bool uGlass;
in vec3 vPos; in vec3 vNrm; in vec3 vSph; flat in int vMat;
layout(location = 0) out vec4 oColor;
layout(location = 1) out vec4 oAux;
const vec4 MOUTHS[7] = vec4[7](${MOUTHS.map(([k, a, b, dy]) => `vec4(${k === 'rect' ? '0.0' : '1.0'}, ${f2(a)}, ${f2(b)}, ${f2(dy)})`).join(', ')});
const vec3 EYE_DIRS[2] = vec3[2](${EYE_DIRS.map((e) => { const n = Math.hypot(...e); return v3(e.map((x) => x / n)); }).join(', ')});
void main() {
  vec4 t0 = texelFetch(uMat, ivec2(0, vMat), 0), t1 = texelFetch(uMat, ivec2(1, vMat), 0), t2 = texelFetch(uMat, ivec2(2, vMat), 0), t3 = texelFetch(uMat, ivec2(3, vMat), 0);
  vec3 A = t0.rgb; float em = t0.a, sp = t1.x, kind = t1.y; vec3 hair = vec3(t1.z, t1.w, t2.x);
  float mouthCode = t2.y, shut = t2.z, hairSp = t2.w; float rimOn = t3.x, figure = t3.y, opacity = t3.z;
  vec3 N = normalize(vNrm), P = vPos, V = normalize(uEye - P);
  if (kind > 0.5) {   // a head: the hair, the eyes and the mouth are painted on its skin from where on the sphere this point is
    vec3 s = normalize(vSph);
    float h = max(1.0 - sstep(-0.17, -0.13, s.z), sstep(0.53, 0.57, s.y) * (1.0 - sstep(0.33, 0.37, s.z)));
    A = mix(A, hair, h); sp = mix(sp, hairSp, h);
    float on = sstep(0.78, 0.82, s.z), eyes = 0.0;
    for (int e = 0; e < 2; e++) {
      float dist = length(s - EYE_DIRS[e]);
      float dotE = 1.0 - sstep(0.065, 0.095, dist);
      float bar = (1.0 - sstep(0.075, 0.095, abs(s.x - EYE_DIRS[e].x))) * (1.0 - sstep(0.012, 0.022, abs(s.y - EYE_DIRS[e].y)));
      eyes = max(eyes, shut > 0.5 ? bar : dotE);
    }
    A = mix(A, ${v3(C.EYE_COLOR)}, eyes * on);
    vec4 m = MOUTHS[int(mouthCode + 0.5)];
    float mx = s.x, my = s.y + 0.47, sd;
    if (m.x < 0.5) sd = max(abs(mx) - m.y, abs(my) - m.z);
    else sd = (sqrt((mx / m.y) * (mx / m.y) + ((my - m.w) / m.z) * ((my - m.w) / m.z)) - 1.0) * min(m.y, m.z);
    float teeth = int(mouthCode + 0.5) == ${MOUTH.teeth} ? 1.0 - sstep(-0.006, 0.006, max(abs(mx) - 0.17, abs(my) - 0.012)) : 0.0;
    A = mix(A, ${v3(C.MOUTH_COLOR)}, (1.0 - sstep(-0.008, 0.008, sd)) * on);
    A = mix(A, ${v3(C.TEETH_COLOR)}, teeth * on);
  }
  vec3 rgb = shadeSurface(P, N, V, A, sp, figure > 0.5, rimOn > 0.5, ${v2(C.SPEC_EDGE)});
  if (figure < 0.5) rgb = mix(rgb, A, em);   // a block: emissive is unlit, the color itself
  rgb = fogMix(rgb, length(P - uEye));
  oColor = vec4(rgb, uGlass ? opacity : 1.0);
  oAux = vec4(figure, figure < 0.5 ? em : 0.0, 0.0, 1.0);
}`;

const FULL_VS = `#version 300 es
void main() { vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2)); gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0); }`;

// the sky and the floor, a pixel at a time (the floor writes its depth)
const BG_FS = `${HEAD}
layout(location = 0) out vec4 oColor;
layout(location = 1) out vec4 oAux;
void main() {
  vec2 pix = vec2(gl_FragCoord.x, uRes.y - gl_FragCoord.y);
  float x = (pix.x - uCam.y) / uCam.x, y = -(pix.y - uCam.z) / uCam.x;
  vec3 r = uRight * x + uUp * y + uFwd;
  float rn = sqrt(x * x + y * y + 1.0);
  vec3 rgb; float z = 1.0e9;
  if (uFloor.x > 0.5 && r.y < -1.0e-5) {
    float t = -uEye.y / r.y; z = t;
    vec3 P = uEye + r * t, V = -r / rn;
    rgb = shadeSurface(P, vec3(0.0, 1.0, 0.0), V, uGround, ${f2(C.FLOOR_SPEC)}, false, false, ${v2(C.FLOOR_SPEC_EDGE)});
    float dist = t * rn;
    float gx = abs(P.x - floor(P.x + 0.5)), gz = abs(P.z - floor(P.z + 0.5));
    float fp = dist / uCam.x * ${f2(C.GRID_SOFT)} / max(-r.y / rn, 0.2);
    float line = max(clamp(1.0 - gx / (0.8 * fp), 0.0, 1.0), clamp(1.0 - gz / (0.8 * fp), 0.0, 1.0));
    rgb *= 1.0 - ${f2(C.GRID_ALPHA)} * line * clamp(1.0 - dist / ${f2(C.GRID_FADE)}, 0.0, 1.0);
    for (int i = 0; i < ${MAXF}; i++) {
      if (i >= uNFig) break;
      vec2 dd = P.xz - uFig[i].xy;
      rgb *= 1.0 - ${f2(C.CONTACT)} * exp(-dot(dd, dd) * uFig[i].z);
    }
    if (uFog.z > 0.5) rgb = fogMix(rgb, dist); else rgb = mix(rgb, uSkyHor, 1.0 - exp(-dist / ${f2(C.HAZE)}));
  } else rgb = skyAt(r, rn);
  oColor = vec4(rgb, 1.0);
  oAux = vec4(0.0, 0.0, 0.0, 1.0);
  gl_FragDepth = z > 1.0e8 ? 1.0 : depthOf(z);
}`;

// outline: the dark line just inside a character's silhouette; and the bright source of the glow
const POST_FS = `#version 300 es
precision highp float; precision highp sampler2D;
uniform sampler2D uColor, uAux;
uniform float uPx, uScene;
layout(location = 0) out vec4 oColor;
float cov(ivec2 p, ivec2 size) { return (p.x < 0 || p.y < 0 || p.x >= size.x || p.y >= size.y) ? 0.0 : texelFetch(uAux, p, 0).r; }
void main() {
  ivec2 p = ivec2(gl_FragCoord.xy), size = textureSize(uColor, 0);
  vec4 c = texelFetch(uColor, p, 0);
  float a = cov(p, size);
  if (a > 0.0) {
    int k = int(uPx);
    float inner = min(min(cov(p + ivec2(-k, 0), size), cov(p + ivec2(k, 0), size)), min(cov(p + ivec2(0, -k), size), cov(p + ivec2(0, k), size)));
    c.rgb *= 1.0 - ${f2(C.OUTLINE)} * a * (1.0 - inner);
  }
  oColor = c;
}`;

// the glow's source at a quarter of the size: the mean over each 4 x 4 block (of the pixels there are) of what is bright and what glows
const SRC_FS = `#version 300 es
precision highp float; precision highp sampler2D;
uniform sampler2D uColor, uAux;
layout(location = 0) out vec4 oColor;
void main() {
  ivec2 q = ivec2(gl_FragCoord.xy), size = textureSize(uColor, 0);
  int rows = (size.y + 3) / 4, ty = rows - 1 - q.y;   // (the blocks count from the top of the picture, the rows of a texture from the bottom)
  vec3 sum = vec3(0.0); float n = 0.0;
  for (int j = 0; j < 4; j++) for (int i = 0; i < 4; i++) {
    int py = ty * 4 + j;
    ivec2 p = ivec2(q.x * 4 + i, size.y - 1 - py);
    if (p.x >= size.x || py >= size.y) continue;
    vec3 c = texelFetch(uColor, p, 0).rgb;
    float s = max(clamp((max(c.r, max(c.g, c.b)) - ${f2(C.BLOOM_FROM)}) / ${f2(1 - C.BLOOM_FROM)}, 0.0, 1.0), texelFetch(uAux, p, 0).g);
    sum += c * s; n += 1.0;
  }
  oColor = vec4(sum / max(n, 1.0), 1.0);
}`;

// one box blur of radius uR along uDir, edges repeated
const BLUR_FS = `#version 300 es
precision highp float; precision highp sampler2D;
uniform sampler2D uTex;
uniform ivec2 uDir;
uniform int uR;
layout(location = 0) out vec4 oColor;
void main() {
  ivec2 p = ivec2(gl_FragCoord.xy), size = textureSize(uTex, 0);
  vec3 sum = vec3(0.0);
  for (int i = -32; i <= 32; i++) {
    if (i < -uR || i > uR) continue;
    sum += texelFetch(uTex, clamp(p + uDir * i, ivec2(0), size - 1), 0).rgb;
  }
  oColor = vec4(sum / float(2 * uR + 1), 1.0);
}`;

// the picture: color + the glow, square-rooted; for a stand-in (no scene) the premultiplied color of what the characters cover
const OUT_FS = `#version 300 es
precision highp float; precision highp sampler2D;
uniform sampler2D uColor, uGlow1, uGlow2;
uniform float uScene, uAmount;
uniform vec2 uInv;       // 1 / size of the picture
layout(location = 0) out vec4 oColor;
void main() {
  ivec2 p = ivec2(gl_FragCoord.xy);
  vec4 c = texelFetch(uColor, p, 0);
  vec2 uv = (gl_FragCoord.xy) * uInv;
  vec3 rgb = c.rgb + uAmount * (${f2(0.55)} * texture(uGlow1, uv).rgb + ${f2(0.45)} * texture(uGlow2, uv).rgb);
  if (uScene > 0.5) oColor = vec4(sqrt(clamp(rgb, 0.0, 1.0)), 1.0);
  else { float a = clamp(c.a, 0.0, 1.0); oColor = vec4(sqrt(clamp(rgb / max(a, 1.0e-6), 0.0, 1.0)) * a, a); }
}`;

function compile(gl, vs, fs) {
  const sh = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(`lit shader: ${gl.getShaderInfoLog(s)}`);
    return s;
  };
  const p = gl.createProgram();
  gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(`lit shader: ${gl.getProgramInfoLog(p)}`);
  const u = {};
  const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
  for (let i = 0; i < n; i++) { const info = gl.getActiveUniform(p, i); u[info.name.replace(/\[0\]$/, '')] = gl.getUniformLocation(p, info.name); }
  return { p, u };
}

// Pack what the meshes need: one vertex array {tri, nrm, sph, mat} per call is appended to a growing Float32Array of (pos, nrm, sph, mat row) vertices.
function packMeshes(parts, V) {
  let n = 0;
  for (const p of parts) n += p.mat.length * 3;
  const out = new Float32Array(n * 10);
  let at = 0;
  for (const p of parts) {
    for (let t = 0; t < p.mat.length; t++) {
      let ok = true;   // a triangle with a corner at or behind the lens is not drawn (as on the CPU)
      for (let v = 0; v < 3 && ok; v++) {
        const o = (t * 3 + v) * 3;
        if ((p.tri[o] - V.E[0]) * V.fwd[0] + (p.tri[o + 1] - V.E[1]) * V.fwd[1] + (p.tri[o + 2] - V.E[2]) * V.fwd[2] <= NEAR) ok = false;
      }
      if (!ok) continue;
      for (let v = 0; v < 3; v++) {
        const o = (t * 3 + v) * 3;
        out.set([p.tri[o], p.tri[o + 1], p.tri[o + 2], p.nrm[o], p.nrm[o + 1], p.nrm[o + 2], p.sph ? p.sph[o] : 0, p.sph ? p.sph[o + 1] : 0, p.sph ? p.sph[o + 2] : 0, p.mat[t]], at);
        at += 10;
      }
    }
  }
  return { data: out.subarray(0, at), count: at / 10 };
}

export function createLitGL() {
  // Built blocks, kept by what they are: a set seldom moves, and building a block is a few hundred small arrays (playing makes a picture a frame).
  const built = new Map();
  const blockOf = (ob) => {
    const key = JSON.stringify(ob);
    let b = built.get(key);
    if (!b) {
      b = buildBlock(ob, blockMatrix(ob));
      built.set(key, b);
      if (built.size > 4000) built.delete(built.keys().next().value);
    }
    return b;
  };
  const canvas = document.createElement('canvas');
  const gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: true });
  if (!gl || !gl.getExtension('EXT_color_buffer_float')) return null;
  const progs = { mesh: compile(gl, MESH_VS, MESH_FS), bg: compile(gl, FULL_VS, BG_FS), post: compile(gl, FULL_VS, POST_FS), src: compile(gl, FULL_VS, SRC_FS), blur: compile(gl, FULL_VS, BLUR_FS), out: compile(gl, FULL_VS, OUT_FS) };
  const vao = gl.createVertexArray(), emptyVao = gl.createVertexArray(), vbo = gl.createBuffer(), matTex = gl.createTexture();
  let targets = null;   // the framebuffers for the current size
  const tex = (w, h, filter = gl.NEAREST) => {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, filter], [gl.TEXTURE_MAG_FILTER, filter], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    return t;
  };
  const fbo = (...ts) => {
    const f = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    ts.forEach((t, i) => gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0 + i, gl.TEXTURE_2D, t, 0));
    return f;
  };
  function makeTargets(w, h) {
    if (targets && targets.w === w && targets.h === h) return targets;
    if (targets) disposeTargets();
    const W4 = Math.ceil(w / 4), H4 = Math.ceil(h / 4), T = { w, h, W4, H4 };
    const samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES));
    T.msFbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, T.msFbo);
    T.msColor = [0, 1].map((i) => {
      const rb = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.RGBA16F, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0 + i, gl.RENDERBUFFER, rb);
      return rb;
    });
    T.msDepth = gl.createRenderbuffer();
    gl.bindRenderbuffer(gl.RENDERBUFFER, T.msDepth);
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, w, h);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, T.msDepth);
    T.color = tex(w, h); T.aux = tex(w, h); T.outlined = tex(w, h);
    T.resolve0 = fbo(T.color); T.resolve1 = fbo(T.aux);
    T.outFbo = fbo(T.outlined);
    T.small = tex(W4, H4); T.blurA = tex(W4, H4, gl.LINEAR); T.blurB = tex(W4, H4, gl.LINEAR); T.glow1 = tex(W4, H4, gl.LINEAR); T.glow2 = tex(W4, H4, gl.LINEAR);
    T.fSmall = fbo(T.small); T.fA = fbo(T.blurA); T.fB = fbo(T.blurB); T.fG1 = fbo(T.glow1); T.fG2 = fbo(T.glow2);
    return (targets = T);
  }
  function disposeTargets() {
    const T = targets;
    if (!T) return;
    for (const f of [T.msFbo, T.resolve0, T.resolve1, T.outFbo, T.fSmall, T.fA, T.fB, T.fG1, T.fG2]) gl.deleteFramebuffer(f);
    for (const r of [...T.msColor, T.msDepth]) gl.deleteRenderbuffer(r);
    for (const t of [T.color, T.aux, T.outlined, T.small, T.blurA, T.blurB, T.glow1, T.glow2]) gl.deleteTexture(t);
    targets = null;
  }
  function setScene(u, V, S, look, lights, figures, w, h) {
    gl.uniform3fv(u.uEye, V.E); gl.uniform3fv(u.uRight, V.right); gl.uniform3fv(u.uUp, V.up); gl.uniform3fv(u.uFwd, V.fwd);
    gl.uniform3f(u.uCam, V.focal, V.cx, V.cy); gl.uniform2f(u.uRes, w, h);
    gl.uniform3fv(u.uAmbE, S.ambE);
    const role = new Float32Array(MAXL * 4), rgb = new Float32Array(MAXL * 3), vec = new Float32Array(MAXL * 3);
    const roles = { key: 0, fill: 1, rim: 2, practical: 3 };
    const ls = lights.filter((L) => L.role !== 'ambient');
    ls.forEach((L, i) => {
      role.set([roles[L.role], L.dir ? 1 : 0, 1 / (L.radius * L.radius), 0], i * 4);
      rgb.set(lightCoef(L, S.expo), i * 3);
      vec.set(L.dir || L.pos, i * 3);
    });
    gl.uniform1i(u.uNL, ls.length); gl.uniform4fv(u.uLRole, role); gl.uniform3fv(u.uLRgb, rgb); gl.uniform3fv(u.uLVec, vec);
    gl.uniform3fv(u.uSkyTop, look.sky_top); gl.uniform3fv(u.uSkyHor, look.sky_hor); gl.uniform3fv(u.uGround, look.ground);
    gl.uniform3fv(u.uFogColor, look.fog ? look.fog.color : [0, 0, 0]);
    gl.uniform4f(u.uFog, look.fog ? look.fog.near : 0, look.fog ? look.fog.far : 1, look.fog ? 1 : 0, 0);
    gl.uniform2f(u.uFloor, S.floor ? 1 : 0, 1);
    const fig = new Float32Array(MAXF * 4);
    figures.slice(0, MAXF).forEach((fg, i) => { const r = 0.3 * fg.height / 1.7; fig.set([fg.pos[0], fg.pos[2], 1 / (r * r), 0], i * 4); });
    gl.uniform4fv(u.uFig, fig); gl.uniform1i(u.uNFig, Math.min(figures.length, MAXF));
  }
  const full = (prog, T, fb, w, h, bind) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
    gl.viewport(0, 0, w, h);
    gl.useProgram(prog.p);
    gl.bindVertexArray(emptyVao);
    bind(prog.u);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const bindTex = (unit, t, loc) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, t); gl.uniform1i(loc, unit); };

  // The picture: draws into this object's canvas (w x h) and returns it. o: as lit-cpu renderLitCPU (castIds, scene, camera, view, lightCam, mouths, eyes, parts).
  function render(rig, shot, f, w, h, o = {}) {
    if (gl.isContextLost()) throw new Error('the WebGL context was lost');   // (lit-view.js then draws in software)
    const camd = o.camera || cameraAt(shot, f);
    const V = viewOf(camd, w, h, o.view || {});
    const look = effectiveLook(shot), lights = lightsAt(shot, f, o.lightCam || camd);
    const S = makeScene(look, lights, V.E, V.E[1] > 0.02, V.focal);
    const scene = o.scene !== false;
    const cast = shot.cast || [];
    const chosen = cast.filter((c) => !o.castIds || o.castIds.includes(c.id));
    const objs = objectsAt(shot, f).filter((ob) => inView(ob, V)).map(blockOf);
    const solid = objs.filter((b) => b.opacity >= 0.999), glass = objs.filter((b) => b.opacity < 0.999);
    const figures = chosen.map((c) => buildFigure(rig, c, f, cast.indexOf(c), { mouth: o.mouths ? o.mouths[c.id] ?? null : null, blink: o.eyes ? o.eyes[c.id] === 'blink' : false }));
    if (o.parts) o.parts.push(...figureBoxes(V, figures, chosen));
    // materials: a row of 4 RGBA32F texels per block and per figure material
    const rows = [], mine = new Set(chosen.map((c) => c.id));
    const blockRow = (b) => { rows.push([...b.color, b.emissive, b.spec, 0, 0, 0, 0, 0, 0, 0, b.round ? 1 : 0, 0, b.opacity, 0]); return rows.length - 1; };
    const parts = [];   // opaque meshes: {tri, nrm, sph, mat (row per triangle)}
    const heldParts = [], occluders = [];
    solid.forEach((b) => {
      const n = b.tri.length / 9;
      const part = { tri: b.tri, nrm: b.nrm, sph: null, mat: new Float32Array(n).fill(blockRow(b)) };
      (scene || (b.holder && mine.has(b.holder)) ? parts : occluders).push(part);
    });
    for (const fg of figures) {
      const base = rows.length;
      for (let r = 0; r < fg.table.length / 12; r++) rows.push([...fg.table.slice(r * 12, r * 12 + 12), 1, 1, 1, 0]);
      parts.push({ tri: fg.tri, nrm: fg.nrm, sph: fg.sph, mat: Float32Array.from(fg.mat, (m) => base + m) });
    }
    const glassParts = glass.map((b) => ({ b, part: { tri: b.tri, nrm: b.nrm, sph: null, mat: new Float32Array(b.tri.length / 9).fill(blockRow(b)) } }));
    const matData = new Float32Array(Math.max(1, rows.length) * 16);
    rows.forEach((r, i) => matData.set(r, i * 16));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const T = makeTargets(w, h);
    gl.activeTexture(gl.TEXTURE5);
    gl.bindTexture(gl.TEXTURE_2D, matTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 4, Math.max(1, rows.length), 0, gl.RGBA, gl.FLOAT, matData);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    const drawMesh = (list, mask) => {
      const { data, count } = packMeshes(list, V);
      if (!count) return;
      gl.bindVertexArray(vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STREAM_DRAW);
      for (let i = 0; i < 3; i++) { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, 3, gl.FLOAT, false, 40, i * 12); }
      gl.enableVertexAttribArray(3); gl.vertexAttribPointer(3, 1, gl.FLOAT, false, 40, 36);
      gl.colorMask(mask, mask, mask, mask);
      gl.drawArrays(gl.TRIANGLES, 0, count);
      gl.colorMask(true, true, true, true);
    };
    // 1. the multisampled target: the floor and the sky, the opaque meshes
    gl.bindFramebuffer(gl.FRAMEBUFFER, T.msFbo);
    gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.COLOR_ATTACHMENT1]);
    gl.viewport(0, 0, w, h);
    gl.clearColor(0, 0, 0, 0); gl.clearDepth(1);
    gl.disable(gl.BLEND); gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LESS); gl.depthMask(true); gl.disable(gl.CULL_FACE);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    if (scene) {
      const bg = progs.bg;
      gl.useProgram(bg.p); gl.bindVertexArray(emptyVao);
      setScene(bg.u, V, S, look, lights, figures, w, h);
      gl.depthFunc(gl.LEQUAL);   // (the sky is at the far depth the buffer was cleared to)
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.depthFunc(gl.LESS);
    }
    const mp = progs.mesh;
    gl.useProgram(mp.p);
    setScene(mp.u, V, S, look, lights, figures, w, h);
    bindTex(5, matTex, mp.u.uMat);
    gl.uniform1i(mp.u.uGlass, 0);
    gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK); gl.frontFace(gl.CCW);   // (every mesh is wound counter-clockwise seen from outside)
    if (occluders.length) drawMesh(occluders, false);   // (a stand-in: blocks hide what is behind them but are not drawn)
    drawMesh(parts, true);
    // 2. see-through blocks, far to near, blended over the color only
    if (scene && glassParts.length) {
      gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.NONE]);
      gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false);
      gl.uniform1i(mp.u.uGlass, 1);
      const d = (g) => Math.hypot(g.b.tri[0] - V.E[0], g.b.tri[1] - V.E[1], g.b.tri[2] - V.E[2]);
      glassParts.sort((a, b) => d(b) - d(a));
      for (const g of glassParts) drawMesh([g.part], true);
      gl.disable(gl.BLEND); gl.depthMask(true);
    }
    // 3. resolve
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, T.msFbo);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, T.resolve0);
    gl.readBuffer(gl.COLOR_ATTACHMENT0);
    gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, T.resolve1);
    gl.readBuffer(gl.COLOR_ATTACHMENT1);
    gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.disable(gl.DEPTH_TEST); gl.disable(gl.CULL_FACE);
    // 4. the outline, then the glow
    const px = Math.max(1, Math.round(h / 540));
    full(progs.post, T, T.outFbo, w, h, (u) => { bindTex(0, T.color, u.uColor); bindTex(1, T.aux, u.uAux); gl.uniform1f(u.uPx, px); gl.uniform1f(u.uScene, scene ? 1 : 0); });
    const glowOn = scene && look.bloom > 0;
    if (glowOn) {
      full(progs.src, T, T.fSmall, T.W4, T.H4, (u) => { bindTex(0, T.outlined, u.uColor); bindTex(1, T.aux, u.uAux); });
      [[Math.max(1, Math.round(0.017 * T.H4)), T.fG1, T.glow1], [Math.max(2, Math.round(0.06 * T.H4)), T.fG2, T.glow2]].forEach(([r, dest]) => {
        let src = T.small;
        for (let i = 0; i < 3; i++) {
          full(progs.blur, T, T.fA, T.W4, T.H4, (u) => { bindTex(0, src, u.uTex); gl.uniform2i(u.uDir, 1, 0); gl.uniform1i(u.uR, r); });
          full(progs.blur, T, i === 2 ? dest : T.fB, T.W4, T.H4, (u) => { bindTex(0, T.blurA, u.uTex); gl.uniform2i(u.uDir, 0, 1); gl.uniform1i(u.uR, r); });
          src = i === 2 ? null : T.blurB;
        }
      });
    }
    // 5. the picture
    full(progs.out, T, null, w, h, (u) => {
      bindTex(0, T.outlined, u.uColor); bindTex(1, T.glow1, u.uGlow1); bindTex(2, T.glow2, u.uGlow2);
      gl.uniform1f(u.uScene, scene ? 1 : 0); gl.uniform1f(u.uAmount, glowOn ? look.bloom * C.BLOOM_GAIN : 0); gl.uniform2f(u.uInv, 1 / w, 1 / h);
    });
    return canvas;
  }
  return { canvas, render, dispose() { disposeTargets(); } };
}
