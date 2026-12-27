// WebGL2 background and final composite passes for the MV renderer.

const VERT = `#version 300 es
in vec2 a; out vec2 uv;
void main(){ uv = a*0.5+0.5; gl_Position = vec4(a,0.,1.); }`

const COMMON = `#version 300 es
precision highp float;
in vec2 uv; out vec4 o;
float h21(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p+45.32); return fract(p.x*p.y); }
vec2 h22(vec2 p){ float n = h21(p); return vec2(n, h21(p+n)); }
float vnoise(vec2 p){ vec2 i=floor(p), f=fract(p); f=f*f*(3.-2.*f);
  return mix(mix(h21(i),h21(i+vec2(1,0)),f.x), mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),f.x), f.y); }
float fbm(vec2 p){ float v=0., a=.5; mat2 m = mat2(1.6,1.2,-1.2,1.6); for(int k=0;k<5;k++){ v+=a*vnoise(p); p=m*p; a*=.5; } return v; }
float luma(vec3 c){ return dot(c, vec3(.2126,.7152,.0722)); }
mat2 rot(float a){ float c=cos(a), s=sin(a); return mat2(c,-s,s,c); }
`

const BG_FRAG = `${COMMON}
uniform int uMode; uniform float uTime; uniform vec2 uRes; uniform float uSeed;
uniform float uMotion; uniform float uLevel; uniform float uPulse; uniform float uLight;
uniform vec3 uBase; uniform vec3 uMid; uniform vec3 uAccent;
uniform sampler2D uCover; uniform float uHasCover;
uniform sampler2D uMedia; uniform float uHasMedia; uniform float uMediaAspect;
uniform float uCeil;

vec3 capLuma(vec3 c, float ceil){ float l = luma(c); return l > ceil ? c * (ceil / l) : c; }

vec3 fluidField(vec2 p, float t){
  vec2 q = vec2(fbm(p + vec2(0.0, t) + uSeed), fbm(p + vec2(5.2, -t*.8) + uSeed*1.3));
  vec2 r = vec2(fbm(p + 3.0*q + vec2(1.7, 9.2) + t*.5), fbm(p + 3.0*q + vec2(8.3, 2.8) - t*.4));
  float f = fbm(p + 2.6*r);
  vec3 c = mix(uBase, uMid, smoothstep(.15, .75, f));
  c = mix(c, uAccent, smoothstep(.62, 1.0, f) * .32);
  return c;
}

void main(){
  float aspect = uRes.x / uRes.y;
  vec2 p = (uv - .5) * vec2(aspect, 1.);
  float t = uTime;
  vec3 col;
  float speed = (.018 + .03*uMotion) * (1. + .5*uLevel);
  if (uMode == 0 && uHasCover > .5) {
    float tt = t * speed;
    vec2 q = vec2(fbm(p*1.1 + vec2(tt, -tt*.7) + uSeed), fbm(p*1.1 + vec2(-tt*.8, tt*.6) + uSeed*1.7));
    vec2 w = p + (q - .5) * .7;
    vec3 a = texture(uCover, rot(tt*.9) * w * .7 + .5).rgb;
    vec3 b = texture(uCover, rot(-tt*.7 + 2.1) * (w + vec2(.25,-.12)) * .9 + .5).rgb;
    float m = smoothstep(.25, .75, fbm(p*.9 - vec2(tt*.6, 0.) + uSeed*2.3));
    col = mix(a, b, m);
    col = mix(vec3(luma(col)), col, 1.3);
    col = mix(uBase, col, .92);
  } else if (uMode == 0 || uMode == 1) {
    col = fluidField(p*1.15, t*speed*1.2);
  } else if (uMode == 2) {
    float n = fbm(p*1.6 + vec2(t*.01, 0.) + uSeed);
    col = mix(uBase, uMid*.7, smoothstep(.35, .95, n)*.8);
    col = mix(col, uBase*.6, smoothstep(.0, 1.2, uv.y)*.4);
    float stars = 0.;
    for (int k = 0; k < 3; k++){
      float fk = float(k);
      float scale = 18. + fk*22.;
      vec2 sp = p*scale + vec2(uSeed*7. + fk*13., -t*(.06 + fk*.05));
      vec2 cell = floor(sp);
      vec2 jitter = h22(cell);
      float present = step(.72 - fk*.05, h21(cell + 7.1));
      vec2 d = fract(sp) - jitter;
      float tw = .55 + .45*sin(t*(1.2 + jitter.x*2.) + jitter.y*30.);
      float s = smoothstep(.09 - fk*.02, .0, length(d)) * present * tw * (.55 + .3*fk);
      stars += s;
    }
    col += mix(vec3(1.), uAccent, .3) * stars * (.65 + .35*uLevel);
  } else if (uMode == 3) {
    col = mix(uBase*1.15, uBase*.55, uv.y);
    col = mix(col, uMid*.55, fbm(p*1.2 + uSeed)*.5);
    for (int k = 0; k < 2; k++){
      float fk = float(k);
      vec2 bp = p*(3.5 + fk*2.5) + vec2(uSeed*3. + fk*5., t*.03*(1.+fk));
      vec2 cell = floor(bp); vec2 j = h22(cell);
      float on = step(.62, h21(cell + 3.3));
      float d = length(fract(bp) - j);
      float r = .18 + .2*h21(cell+1.);
      vec3 bc = mix(uAccent, uMid*1.6, h21(cell+9.));
      col += bc * smoothstep(r, r*.35, d) * on * (.10 - fk*.03);
    }
    vec2 rp = vec2(p.x*90. + uSeed*11., p.y*2.2 + t*2.6);
    float colId = floor(rp.x);
    float streak = smoothstep(.04, .0, abs(fract(rp.x) - .5)) * smoothstep(.72, 1., fract(rp.y + h21(vec2(colId, 2.))*7.));
    col += vec3(.75) * streak * step(.55, h21(vec2(colId, 5.))) * .09;
  } else if (uMode == 4) {
    col = uBase;
    float band = smoothstep(.55, .0, abs(dot(p, normalize(vec2(1., -.65))) - .35*sin(t*.05 + uSeed)));
    col = mix(col, uMid, band*.18);
    vec2 g = abs(fract(uv*vec2(12., 12./aspect)) - .5);
    float line = smoothstep(.497, .5, max(g.x, g.y));
    col = mix(col, uLight > .5 ? uBase*.82 : uMid*1.5, line*.14);
  } else {
    if (uHasMedia > .5) {
      float z = 1.07 + .045*sin(t*.045) * (.45 + uMotion*.55);
      vec2 m = (uv - .5) / z;
      float ra = aspect / uMediaAspect;
      if (ra > 1.) m.y /= ra; else m.x *= ra;
      m += vec2(.012*sin(t*.032), .009*cos(t*.026));
      col = texture(uMedia, vec2(m.x + .5, .5 - m.y)).rgb;
      float l = luma(col);
      col = mix(vec3(l), col, .9);
      col = mix(col, uBase, .14);
    } else {
      col = fluidField(p, t*speed);
    }
  }
  if (uLight < .5) col = capLuma(col, uCeil * (1. + .25*uLevel*uMotion) + uPulse*.02);
  o = vec4(col, 1.);
}`

const POST_FRAG = `${COMMON}
uniform sampler2D uBg; uniform sampler2D uFg; uniform vec2 uRes; uniform float uFrame;
uniform float uGrain; uniform float uVignette; uniform float uLift; uniform vec3 uBase; uniform float uLight;
void main(){
  vec3 bg = texture(uBg, uv).rgb;
  vec4 fg = texture(uFg, vec2(uv.x, 1. - uv.y));
  vec3 col = bg * (1. - fg.a) + fg.rgb;
  vec2 q = (uv - .5) * vec2(uRes.x/uRes.y, 1.);
  float v = smoothstep(1.25, .25, length(q*vec2(.8, 1.)));
  col *= mix(1. - uVignette, 1., v);
  col = mix(col, mix(uBase, vec3(1.), uLight), uLift);
  vec2 px = uv * uRes;
  // Temporally stable fine grain (no 30fps pixel boiling) + static 1/255 anti-banding dither
  float g = h21(floor(px * 0.5) + 19.3) - .5;
  float shadowAtten = mix(.3, 1., smoothstep(.03, .28, luma(col)));
  col += g * uGrain * shadowAtten;
  col += (h21(px*1.37 + 11.) - .5) / 255.;
  o = vec4(col, 1.);
}`

export interface BgUniforms {
  mode: number
  time: number
  seed: number
  motion: number
  level: number
  pulse: number
  light: boolean
  base: [number, number, number]
  mid: [number, number, number]
  accent: [number, number, number]
  ceil: number
  mediaAspect: number
}

export interface PostUniforms {
  frame: number
  grain: number
  vignette: number
  lift: number
  base: [number, number, number]
  light: boolean
}

export class GlPipeline {
  readonly gl: WebGL2RenderingContext
  private bgProg: WebGLProgram
  private postProg: WebGLProgram
  private fbo: WebGLFramebuffer
  private bgTex: WebGLTexture
  private fgTex: WebGLTexture
  private coverTex: WebGLTexture
  private mediaTex: WebGLTexture
  private hasCover = false
  private hasMedia = false
  private width: number
  private height: number
  private locs = new Map<string, WebGLUniformLocation | null>()

  constructor(canvas: HTMLCanvasElement | OffscreenCanvas, width: number, height: number) {
    const gl = canvas.getContext('webgl2', { antialias: false, premultipliedAlpha: false, preserveDrawingBuffer: true }) as WebGL2RenderingContext | null
    if (!gl) throw new Error('WebGL2 is not available')
    this.gl = gl
    this.width = width
    this.height = height
    this.bgProg = this.program(BG_FRAG)
    this.postProg = this.program(POST_FRAG)
    const buf = gl.createBuffer()
    gl.bindBuffer(gl.ARRAY_BUFFER, buf)
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW)
    gl.enableVertexAttribArray(0)
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
    this.bgTex = this.texture()
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
    this.fbo = gl.createFramebuffer()!
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo)
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.bgTex, 0)
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    this.fgTex = this.texture()
    this.coverTex = this.texture(gl.MIRRORED_REPEAT)
    this.mediaTex = this.texture()
  }

  private program(frag: string): WebGLProgram {
    const gl = this.gl
    const make = (type: number, src: string) => {
      const s = gl.createShader(type)!
      gl.shaderSource(s, src)
      gl.compileShader(s)
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'shader compile failed')
      return s
    }
    const p = gl.createProgram()!
    gl.attachShader(p, make(gl.VERTEX_SHADER, VERT))
    gl.attachShader(p, make(gl.FRAGMENT_SHADER, frag))
    gl.bindAttribLocation(p, 0, 'a')
    gl.linkProgram(p)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || 'program link failed')
    return p
  }

  private texture(wrap?: number): WebGLTexture {
    const gl = this.gl
    const tex = gl.createTexture()!
    gl.bindTexture(gl.TEXTURE_2D, tex)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap ?? gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap ?? gl.CLAMP_TO_EDGE)
    return tex
  }

  private loc(prog: WebGLProgram, name: string) {
    const key = `${prog === this.bgProg ? 'b' : 'p'}:${name}`
    if (!this.locs.has(key)) this.locs.set(key, this.gl.getUniformLocation(prog, name))
    return this.locs.get(key)!
  }

  setCover(source: TexImageSource | null) {
    const gl = this.gl
    this.hasCover = !!source
    if (!source) return
    gl.bindTexture(gl.TEXTURE_2D, this.coverTex)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source)
  }

  setMedia(source: TexImageSource | null) {
    const gl = this.gl
    this.hasMedia = !!source
    if (!source) return
    gl.bindTexture(gl.TEXTURE_2D, this.mediaTex)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source)
  }

  draw(bg: BgUniforms, fg: TexImageSource, post: PostUniforms) {
    const gl = this.gl
    const W = this.width
    const H = this.height
    // background pass
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo)
    gl.viewport(0, 0, W, H)
    gl.useProgram(this.bgProg)
    const b = this.bgProg
    gl.activeTexture(gl.TEXTURE0)
    gl.bindTexture(gl.TEXTURE_2D, this.coverTex)
    gl.uniform1i(this.loc(b, 'uCover'), 0)
    gl.activeTexture(gl.TEXTURE1)
    gl.bindTexture(gl.TEXTURE_2D, this.mediaTex)
    gl.uniform1i(this.loc(b, 'uMedia'), 1)
    gl.uniform1i(this.loc(b, 'uMode'), bg.mode)
    gl.uniform1f(this.loc(b, 'uTime'), bg.time)
    gl.uniform2f(this.loc(b, 'uRes'), W, H)
    gl.uniform1f(this.loc(b, 'uSeed'), bg.seed)
    gl.uniform1f(this.loc(b, 'uMotion'), bg.motion)
    gl.uniform1f(this.loc(b, 'uLevel'), bg.level)
    gl.uniform1f(this.loc(b, 'uPulse'), bg.pulse)
    gl.uniform1f(this.loc(b, 'uLight'), bg.light ? 1 : 0)
    gl.uniform1f(this.loc(b, 'uCeil'), bg.ceil)
    gl.uniform1f(this.loc(b, 'uHasCover'), this.hasCover ? 1 : 0)
    gl.uniform1f(this.loc(b, 'uHasMedia'), this.hasMedia ? 1 : 0)
    gl.uniform1f(this.loc(b, 'uMediaAspect'), bg.mediaAspect || 1.7778)
    gl.uniform3fv(this.loc(b, 'uBase'), bg.base)
    gl.uniform3fv(this.loc(b, 'uMid'), bg.mid)
    gl.uniform3fv(this.loc(b, 'uAccent'), bg.accent)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)

    // foreground upload + composite
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    gl.viewport(0, 0, W, H)
    gl.useProgram(this.postProg)
    const p = this.postProg
    gl.activeTexture(gl.TEXTURE0)
    gl.bindTexture(gl.TEXTURE_2D, this.bgTex)
    gl.uniform1i(this.loc(p, 'uBg'), 0)
    gl.activeTexture(gl.TEXTURE1)
    gl.bindTexture(gl.TEXTURE_2D, this.fgTex)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, fg)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
    gl.uniform1i(this.loc(p, 'uFg'), 1)
    gl.uniform2f(this.loc(p, 'uRes'), W, H)
    gl.uniform1f(this.loc(p, 'uFrame'), post.frame)
    gl.uniform1f(this.loc(p, 'uGrain'), post.grain)
    gl.uniform1f(this.loc(p, 'uVignette'), post.vignette)
    gl.uniform1f(this.loc(p, 'uLift'), post.lift)
    gl.uniform3fv(this.loc(p, 'uBase'), post.base)
    gl.uniform1f(this.loc(p, 'uLight'), post.light ? 1 : 0)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
  }

  dispose() {
    const gl = this.gl
    gl.deleteTexture(this.bgTex)
    gl.deleteTexture(this.fgTex)
    gl.deleteTexture(this.coverTex)
    gl.deleteTexture(this.mediaTex)
    gl.deleteFramebuffer(this.fbo)
    gl.deleteProgram(this.bgProg)
    gl.deleteProgram(this.postProg)
  }
}
