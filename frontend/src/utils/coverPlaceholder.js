// 低饱和、同色系的占位渐变：仅保留轻微色相差异，避免列表页出现"十张卡片十种颜色"的视觉噪音。
// 起始色亮度统一压在 L≈0.22~0.30，保证白色标题对比度 ≥3:1（大字号标准）。
const GRADIENTS = [
  ['#6b7fc4', '#a9b8e6'], // 靛蓝
  ['#5f93c2', '#a8c8e6'], // 天蓝
  ['#5f9aa8', '#a9d0da'], // 青
  ['#6f9c86', '#b4d3c4'], // 灰绿
  ['#8a79b0', '#c3b6dc'], // 淡紫
  ['#b08f68', '#dcc5a8'], // 暖沙
  ['#b07f76', '#dcb9b2'], // 陶土
  ['#7c8a9c', '#bcc6d2'], // 石板灰
]

export function isDefaultCoverUrl(url) {
  return !url || /\/static\/(?:recipe_covers\/(?:default|recipe_\d+)|meal_plan_covers\/(?:default|meal_plan_\d+))\.jpg(?:$|\?)/.test(url)
}

export function coverPlaceholderStyle(title = '') {
  let hash = 0
  for (const ch of String(title || '')) {
    hash = (hash * 31 + ch.codePointAt(0)) >>> 0
  }
  const [from, to] = GRADIENTS[hash % GRADIENTS.length]
  return { backgroundImage: `linear-gradient(135deg, ${from} 0%, ${to} 100%)` }
}
