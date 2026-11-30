/**
 * SSE（Server-Sent Events）流式请求工具
 * ========================
 * 统一封装 AI 对话的 SSE 流式读取逻辑，供 AiChatDialog 使用
 * （fetch + ReadableStream + TextDecoder + data: 协议解析）。
 *
 * 为什么不用 axios？
 *   axios 不支持 response.body.getReader() 流式读取，必须用原生 fetch。
 *
 * SSE 协议（与后端 app/api/ai.py 约定）：
 *   - : keepalive                → 注释行（忽略，后端用于保活防代理超时）
 *   - data: {json-encoded-text}  → 文本 chunk（用 JSON 编码防止换行破坏协议）
 *   - data: {"type":"stage",...} → 阶段状态（不进入正文，用于等待提示）
 *   - data: [DONE]               → 流结束标记
 *
 * 用法：
 *   const { conversationId } = await streamSSE({
 *     url: '/api/ai/chat',
 *     body: { message: '你好', conversation_id: null },
 *     onChunk: (text) => { ... },
 *     onDone: () => { ... },
 *     signal: abortController.signal,
 *   })
 */
import { getAuthToken } from './auth'

/**
 * 发起 SSE 流式请求并逐 chunk 回调。
 *
 * @param {Object} opts
 * @param {string} opts.url 请求地址（如 /api/ai/chat）
 * @param {Object} opts.body 请求体（将 JSON.stringify）
 * @param {Object} [opts.headers] 额外请求头
 * @param {Function} [opts.onChunk] 文本 chunk 回调：(text: string) => void
 * @param {Function} [opts.onStage] 阶段状态回调：(payload: {stage:string,text:string}) => void
 * @param {Function} [opts.onDone] 流结束回调：() => void
 * @param {AbortSignal} [opts.signal] 中断信号（AbortController.signal）
 * @param {number} [opts.connectTimeoutMs=30000] 连接超时（首字节等待时间，默认 30s）
 * @returns {Promise<{conversationId: string|null}>} 会话 ID（从 X-Conversation-Id 响应头获取）
 */
export async function streamSSE({
  url,
  body,
  headers = {},
  onChunk,
  onStage,
  onDone,
  signal,
  connectTimeoutMs = 30000,
}) {
  const token = getAuthToken()
  const finalHeaders = { 'Content-Type': 'application/json', ...headers }
  if (token) finalHeaders['Authorization'] = `Bearer ${token}`

  const controller = new AbortController()
  let timeoutId = null
  let timedOut = false
  let reader

  const clearConnectTimeout = () => {
    if (timeoutId !== null) clearTimeout(timeoutId)
    timeoutId = null
  }
  const onAbort = () => {
    clearConnectTimeout()
    controller.abort(signal.reason)
  }
  if (signal?.aborted) onAbort()
  else signal?.addEventListener('abort', onAbort, { once: true })

  if (!controller.signal.aborted && connectTimeoutMs > 0) {
    timeoutId = setTimeout(() => {
      timedOut = true
      controller.abort()
    }, connectTimeoutMs)
  }

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: finalHeaders,
      body: JSON.stringify(body),
      signal: controller.signal,
    })

    const conversationId = response.headers.get('X-Conversation-Id')
    if (!response.ok) {
      let errMsg = `请求失败 (${response.status})`
      try {
        const errBody = await response.json()
        errMsg = errBody.message || errBody.detail || errMsg
      } catch (_e) { /* 响应体非 JSON，使用默认错误信息 */ }
      throw new Error(errMsg)
    }

    reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      if (controller.signal.aborted) throw controller.signal.reason
      if (done) break

      // 首字节等待覆盖 fetch 和 reader.read；收到数据后不限制生成时长。
      if (value.byteLength > 0) clearConnectTimeout()

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        if (!line || line.startsWith(':')) continue
        if (!line.startsWith('data: ')) continue
        const data = line.slice(6)

        if (data === '[DONE]') {
          if (onDone) onDone()
          return { conversationId }
        }

        let parsed
        try {
          parsed = JSON.parse(data)
        } catch (_e) {
          parsed = data
        }
        // 阶段状态是对象，不属于正文 chunk；单独回调以便展示"正在召回/生成…"
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed) && parsed.type === 'stage') {
          if (onStage) onStage(parsed)
          continue
        }
        if (onChunk) onChunk(parsed)
      }
    }

    // 保留正常 EOF 未收到 [DONE] 时的成功兜底。
    if (onDone) onDone()
    return { conversationId }
  } catch (e) {
    if (timedOut) {
      const err = new Error('连接超时，请检查网络后重试')
      err.name = 'TimeoutError'
      throw err
    }
    if (controller.signal.aborted) throw controller.signal.reason
    throw e
  } finally {
    clearConnectTimeout()
    signal?.removeEventListener('abort', onAbort)
    if (reader) {
      try {
        await reader.cancel()
      } catch (_e) { /* 已中止或出错的流可能无法取消 */ }
      reader.releaseLock()
    }
  }
}

export default streamSSE
