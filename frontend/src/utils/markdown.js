/**
 * Markdown 安全渲染工具
 * ========================
 * 统一封装 marked + DOMPurify，用于渲染 AI 回复、烹饪心得等富文本内容。
 *
 * 安全设计（PRD 3.2 要求）：
 *   - marked v12 已移除内置 sanitizer，单独使用 marked.parse 会有 XSS 风险
 *     （如 <img onerror=...>、<script> 等恶意标签会原样输出）。
 *   - 因此在 marked.parse 之后追加 DOMPurify.sanitize，剥离所有危险标签与属性。
 *   - 解析失败时退化为 HTML 转义文本，确保永不抛出异常。
 *
 * 使用方式：在 v-html 处调用 renderMarkdown(text)，例如：
 *   <div class="markdown-body" v-html="renderMarkdown(content)"></div>
 */
import { marked } from 'marked'
import DOMPurify from 'dompurify'

// marked 全局配置：仅启用有效选项，避免 marked v12 已废弃选项的告警
marked.setOptions({
  breaks: true, // 换行符转 <br>
  gfm: true, // 启用 GitHub Flavored Markdown（表格、删除线等）
})

/**
 * 将 Markdown 文本渲染为经过净化的安全 HTML。
 * @param {string} text 原始 Markdown 文本
 * @returns {string} 净化后的 HTML 字符串（空输入返回空串）
 */
export function renderMarkdown(text) {
  if (!text) return ''
  try {
    const html = marked.parse(text)
    // DOMPurify 剥离 <script>、on* 事件属性、javascript: 协议等危险内容
    const clean = DOMPurify.sanitize(html, {
      ALLOWED_TAGS: [
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'p', 'br', 'hr', 'span', 'div',
        'strong', 'em', 'del', 's', 'sub', 'sup',
        'ul', 'ol', 'li',
        'blockquote', 'code', 'pre',
        'a', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
      ],
      ALLOWED_ATTR: ['href', 'src', 'alt', 'title', 'class'],
      ALLOW_DATA_ATTR: false,
    })
    // 净化后再统一给所有链接补 target/rel：正文里的链接都是外链，
    // 覆盖当前标签页会把用户正在进行的对话顶掉。
    // 放在 sanitize 之后是因为 target/rel 不在白名单里，先加会被剥掉。
    return clean.replace(
      /<a\s(?![^>]*\btarget=)/gi,
      '<a target="_blank" rel="noopener noreferrer" '
    )
  } catch {
    // 兜底：marked 解析失败时退化为转义文本，避免抛出异常中断渲染
    return '<p>' + String(text).replace(/[<>&]/g, (ch) => ({
      '<': '&lt;', '>': '&gt;', '&': '&amp;',
    }[ch])) + '</p>'
  }
}

// AI 回复末尾的参考资料行，形如 "[1] https://www.zhihu.com/question/xxx"
const REF_LINE = /^\s*\[(\d+)\]\s*(https?:\/\/\S+)\s*$/
// 正文中的引用编号 [1]、[4]；排除 Markdown 链接 [1](url) 与引用定义 [1]: url
const INLINE_CITE = /\[(\d+)\](?![(:])/g

const escapeAttr = (s) =>
  s.replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]))

/**
 * 从 AI 回复中切出末尾的参考资料列表。
 * @returns {{ body: string, refs: string, sources: Record<string, string> }}
 */
function splitReferences(text) {
  const lines = text.split('\n')
  const sources = {}
  let start = lines.length
  for (let i = lines.length - 1; i >= 0; i--) {
    if (!lines[i].trim()) continue
    const m = lines[i].match(REF_LINE)
    if (!m) break
    sources[m[1]] = m[2]
    start = i
  }
  return {
    body: lines.slice(0, start).join('\n'),
    refs: lines.slice(start).join('\n'),
    sources,
  }
}

/**
 * 渲染 AI 回复：把正文里的 [n] 引用编号转成指向第 n 条参考资料的链接。
 *
 * 知识通道联网增强（CAP-001-WEB）会让模型在结论后标注 [1][2] 并在结尾列出
 * 链接，编号与链接的对应关系就在回复末尾的资料列表里，因此无需后端额外
 * 下发来源数据。流式输出期间资料列表尚未生成，[n] 保持纯文本，
 * 回复结束后自动变为可点击的上标链接。
 *
 * @param {string} text 原始 Markdown 文本
 * @returns {string} 净化后的 HTML 字符串
 */
export function renderAiReply(text) {
  if (!text) return ''
  const { body, refs, sources } = splitReferences(text)
  if (!Object.keys(sources).length) return renderMarkdown(text)
  const linked = body.replace(INLINE_CITE, (m, n) => {
    const url = sources[n]
    if (!url) return m
    return `<a class="cite" href="${escapeAttr(url)}" title="${escapeAttr(url)}">${n}</a>`
  })
  return renderMarkdown(refs ? `${linked}\n${refs}` : linked)
}

export default renderMarkdown
