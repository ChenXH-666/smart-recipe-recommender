const GRADIENTS = [
  ['#7c8ee6', '#b7c7f5'],
  ['#e6b566', '#f6dfae'],
  ['#5ebd91', '#b8e6cd'],
  ['#e58a8a', '#f4c1c1'],
  ['#9a86d9', '#d8c9f2'],
  ['#72b8d9', '#bce0ef'],
  ['#c49b76', '#e5cfb9'],
  ['#78c7b7', '#c5e9e1'],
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
