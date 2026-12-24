import { EDITORS_ZH_CN } from './editors'
import { SHELL_ZH_CN } from './shell'
import { STUDIO_INSPECTOR_ZH_CN } from './studioInspector'
import { TRACKS_MIXER_ZH_CN } from './tracksMixer'

export const ZH_CN_MESSAGES: Record<string, string> = {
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
