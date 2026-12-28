// WebGL2 final pass for the MV renderer: vignette, grain and dither over the drawn frame.

const VERT = `#version 300 es
in vec2 a; out vec2 uv;
void main(){ uv = a*0.5+0.5; gl_Position = vec4(a,0.,1.); }`

const FRAG = `#version 300 es
precision highp float;
in vec2 uv; out vec4 o;
uniform sampler2D uFg; uniform vec2 uRes;
uniform float uGrain; uniform float uVignette; uniform float uLift; uniform vec3 uBase; uniform float uLight;
float h21(vec2 p){ p = fract(p*vec2(123.34, 456.21)); p += dot(p, p+45.32); return fract(p.x*p.y); }
float luma(vec3 c){ return dot(c, vec3(.2126,.7152,.0722)); }
void main(){
  vec4 fg = texture(uFg, vec2(uv.x, 1. - uv.y));
  vec3 col = uBase * (1. - fg.a) + fg.rgb;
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
  private program: WebGLProgram
  private texture: WebGLTexture
  private width: number
  private height: number
  private locs = new Map<string, WebGLUniformLocation | null>()

  constructor(canvas: HTMLCanvasElement | OffscreenCanvas, width: number, height: number) {
    const gl = canvas.getContext('webgl2', { antialias: false, premultipliedAlpha: false, preserveDrawingBuffer: true }) as WebGL2RenderingContext | null
    if (!gl) throw new Error('WebGL2 is not available')
    this.gl = gl
    this.width = width
    this.height = height
    this.program = this.link()
    const buf = gl.createBuffer()
    gl.bindBuffer(gl.ARRAY_BUFFER, buf)
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW)
    gl.enableVertexAttribArray(0)
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
    this.texture = gl.createTexture()!
    gl.bindTexture(gl.TEXTURE_2D, this.texture)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
  }

  private link(): WebGLProgram {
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
    gl.attachShader(p, make(gl.FRAGMENT_SHADER, FRAG))
    gl.bindAttribLocation(p, 0, 'a')
    gl.linkProgram(p)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || 'program link failed')
    return p
  }

  private loc(name: string) {
    if (!this.locs.has(name)) this.locs.set(name, this.gl.getUniformLocation(this.program, name))
    return this.locs.get(name)!
  }

  draw(frame: TexImageSource, post: PostUniforms) {
    const gl = this.gl
    gl.viewport(0, 0, this.width, this.height)
    gl.useProgram(this.program)
    gl.activeTexture(gl.TEXTURE0)
    gl.bindTexture(gl.TEXTURE_2D, this.texture)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, frame)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
    gl.uniform1i(this.loc('uFg'), 0)
    gl.uniform2f(this.loc('uRes'), this.width, this.height)
    gl.uniform1f(this.loc('uGrain'), post.grain)
    gl.uniform1f(this.loc('uVignette'), post.vignette)
    gl.uniform1f(this.loc('uLift'), post.lift)
    gl.uniform3fv(this.loc('uBase'), post.base)
    gl.uniform1f(this.loc('uLight'), post.light ? 1 : 0)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
  }

  dispose() {
    this.gl.deleteTexture(this.texture)
    this.gl.deleteProgram(this.program)
  }
}
