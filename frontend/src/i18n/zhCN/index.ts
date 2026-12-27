import { EDITORS_ZH_CN } from './editors'
import { MV_ZH_CN } from './mv'
import { SHELL_ZH_CN } from './shell'
import { STUDIO_INSPECTOR_ZH_CN } from './studioInspector'
import { TRACKS_MIXER_ZH_CN } from './tracksMixer'

export const ZH_CN_MESSAGES: Record<string, string> = {
  ...MV_ZH_CN,
  ...SHELL_ZH_CN,
  ...TRACKS_MIXER_ZH_CN,
  ...EDITORS_ZH_CN,
  ...STUDIO_INSPECTOR_ZH_CN,
}

type DynamicRule = readonly [RegExp, (...args: string[]) => string]

const DYNAMIC_ZH_RULES: readonly DynamicRule[] = [
  [/^(\d+) selected$/, (_m, n) => `已选 ${n} 项`],
  [/^(\d+) selected · (\d+)\/(\d+) tracks$/, (_m, s, a, t) => `已选 ${s} 项 · ${a}/${t} 轨`],
  [/^(\d+) selected clip(?:s)?$/, (_m, n) => `已选 ${n} 个片段`],
  [/^(\d+) note(?:s)?$/, (_m, n) => `${n} 个音符`],
  [/^(\d+) track(?:s)?$/, (_m, n) => `${n} 条轨道`],
  [/^(\d+) clip(?:s)?$/, (_m, n) => `${n} 个片段`],
  [/^Saved local template “(.+)”$/, (_m, name) => `已保存本地模板「${name}」`],
  [/^(.+) timed out$/, (_m, label) => `${label} 已超时`],
  [/^vocal clip (\d+)\/(\d+): waiting for (.+) VRAM slot$/, (_m, i, n, engine) => `人声片段 ${i}/${n}：正在等待 ${engine} 显存槽位`],
  [/^vocal clip (\d+)\/(\d+): cache reuse$/, (_m, i, n) => `人声片段 ${i}/${n}：复用缓存`],
  [/^vocal clip (\d+)\/(\d+): complete$/, (_m, i, n) => `人声片段 ${i}/${n}：已完成`],
  [/^vocal clip (\d+)\/(\d+): (.+)$/, (_m, i, n, msg) => `人声片段 ${i}/${n}：${translateDynamicZh(msg) ?? ZH_CN_MESSAGES[msg] ?? msg}`],
  [/^waiting for (.+) VRAM slot$/, (_m, engine) => `正在等待 ${engine} 显存槽位`],
  [/^Invalid number for (.+): "(.+)"$/, (_m, label, val) => `「${label}」的数值无效：「${val}」`],
  [/^Render job failed:\s*(.+)$/i, (_m, msg) => `渲染任务失败：${translateDynamicZh(msg) ?? ZH_CN_MESSAGES[msg] ?? msg}`],
  [/^save failed:\s*(.+)$/i, (_m, msg) => `保存失败：${translateDynamicZh(msg) ?? ZH_CN_MESSAGES[msg] ?? msg}`],
  [/^(?:(?:HTTP\s+)?\d{3}\s*:\s*)?No ready DiffSinger ONNX voicebank is installed.*$/i, () => '尚未安装可用的 DiffSinger ONNX 声库，请前往环境页一键安装或导入声库。'],
  [/^(?:(?:HTTP\s+)?\d{3}\s*:\s*)?local acemusic service not running on 127\.0\.0\.1:23765[-–]23784.*$/i, () => '本地 acemusic 服务未在 127.0.0.1:23765–23784 运行（16 GB 显存建议使用 acemusic service start --staged）。'],
  [/^(?:(?:HTTP\s+)?\d{3}\s*:\s*)?Install and start local acemusic on 127\.0\.0\.1:23765[-–]23784.*$/i, () => '请在本地安装并启动 acemusic 服务（127.0.0.1:23765–23784；16 GB 显存建议使用 acemusic service start --staged）。'],
  [/^ACE Music v1 Flash code is Apache-2\.0;.*$/i, () => 'ACE Music v1 Flash 代码采用 Apache-2.0 许可；模型权重采用 ACE Music v1 Flash 社区许可（个人、开源及年营收 50 万美元以下商用免费，禁止用于竞品托管 API）。BDF Studio 仅连接您本地安装的 acemusic 服务，不会内置或打包模型权重。'],
  [/^Windows PowerShell short ASCII-path workaround.*?(?:\$env:.*)?$/i, (m) => {
    const idx = m.indexOf('$env:')
    const cmd = idx >= 0 ? m.slice(idx) : ''
    return cmd
      ? `Windows PowerShell 短纯英文路径启动建议（可避免 vLLM MAX_PATH 与 tvm-ffi 非 ASCII 路径 DLL 加载错误）：${cmd}`
      : 'Windows PowerShell 短纯英文路径启动建议（可避免 vLLM MAX_PATH 与 tvm-ffi 非 ASCII 路径 DLL 加载错误）。'
  }],
  [/^BDF Studio connects only to your local acemusic service.*$/i, () => 'BDF Studio 仅连接您本地安装的 acemusic 服务，不会内置或打包其模型权重。'],
  [/^Apache-2\.0\s*\/\s*Non-commercial demo terms$/i, () => 'Apache-2.0 协议 / 非商用演示条款'],
  [/^(?:(?:HTTP\s+)?\d{3}\s*:\s*)?.*Unison preset references missing or deleted voice ['"“]([^'"”]+)['"”].*$/i, (_m, name) => `齐唱预设引用了缺失或已删除的音色「${name}」，请更新或重新创建预设后再应用。`],
  [/^(?:(?:HTTP\s+)?\d{3}\s*:\s*)?.*Unison preset references missing reference audio ['"“]([^'"”]+)['"”].*$/i, (_m, name) => `齐唱预设引用了缺失的参考音频「${name}」，请更新或重新创建预设后再应用。`],
  [/^Saved local Unison preset [“"](.+)[”"]\.?$/i, (_m, name) => `已保存本地齐唱预设“${name}”。`],
  [/^Applied local Unison preset [“"](.+)[”"]\.?$/i, (_m, name) => `已应用本地齐唱预设“${name}”。`],
  [/^Renamed local Unison preset to [“"](.+)[”"]\.?$/i, (_m, name) => `已将本地齐唱预设重命名为“${name}”。`],
  [/^Deleted local Unison preset [“"](.+)[”"]\.?$/i, (_m, name) => `已删除本地齐唱预设“${name}”。`],
  [/^.*FluidSynth shared library is not installed.*$/i, () => '未安装 FluidSynth 动态库；MIDI 导出将使用内置回退合成器。'],
  [/^.*FluidSynth shared library is installed, but no GM SF2 SoundFont was found.*$/i, () => '已安装 FluidSynth 动态库，但尚未找到 GM SF2 音色库；请一键安装开源 SoundFont。'],
  [/^.*requeued after backend restart.*$/i, () => '服务端重启后已重新排队'],
  [/^.*Tempo changes were summarized to the initial header BPM for ABC score compatibility.*$/i, () => '为兼容 ABC 曲谱格式，速度变化已汇总为曲头初始 BPM'],
  [/^.*huggingface-hub.*(?:>=|<|mismatch|required).*$/i, () => 'SoulX 环境的 huggingface-hub 版本不兼容，请前往环境页更新或修复依赖。'],
  [/^(?:(?:HTTP\s+)?422\s*:\s*)(.+)$/i, (_m, msg) => {
    const inner = translateDynamicZh(msg) ?? ZH_CN_MESSAGES[msg]
    return inner ? inner : `参数校验未通过：${msg}`
  }],
  [/^Queued · ([0-9.]+)s waiting$/i, (_m, seconds) => `排队中 · 已等待 ${seconds} 秒`],
]

export function translateDynamicZh(text: string): string | null {
  for (const [pattern, formatter] of DYNAMIC_ZH_RULES) {
    const match = text.match(pattern)
    if (match) {
      return formatter(...match)
    }
  }
  return null
}
