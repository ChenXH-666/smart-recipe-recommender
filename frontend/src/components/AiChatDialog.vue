<template>
  <transition name="ai-panel">
    <div v-if="visible" class="ai-panel" role="dialog" aria-label="AI 烹饪助手">
      <header class="ai-header">
        <div class="ai-brand">
          <div class="ai-logo">
            <el-icon :size="20"><MagicStick /></el-icon>
          </div>
          <div class="ai-titles">
            <h3>AI 烹饪助手</h3>
            <p>推荐菜谱 · 搭配套餐 · 解答技巧</p>
          </div>
        </div>
        <div class="ai-header-actions">
          <el-tooltip content="开始新对话" placement="bottom">
            <button class="icon-btn" type="button" @click="newChat">
              <el-icon :size="18"><Plus /></el-icon>
            </button>
          </el-tooltip>
          <el-tooltip content="关闭" placement="bottom">
            <button class="icon-btn" type="button" @click="handleClose">
              <el-icon :size="18"><Close /></el-icon>
            </button>
          </el-tooltip>
        </div>
      </header>

      <div class="chat-messages" ref="msgContainer">
        <div v-if="messages.length === 0 && !streaming" class="chat-empty">
          <div class="empty-icon">
            <el-icon :size="30"><MagicStick /></el-icon>
          </div>
          <h3>我是你的 AI 烹饪助手</h3>
          <p class="empty-desc">告诉我你想吃什么，我来帮你挑</p>
          <div class="tips-label">猜你想问</div>
          <div class="quick-tips">
            <div
              v-for="tip in quickTips"
              :key="tip.label"
              class="qt"
              @click="sendQuickTip(tip.prompt)"
            >
              <span class="qt-text">{{ tip.label }}</span>
              <el-icon class="qt-arrow"><ArrowRight /></el-icon>
            </div>
          </div>
        </div>

        <div v-for="(msg, idx) in messages" :key="msg._key" :class="['message', msg.role]">
          <div class="msg-avatar">
            <el-avatar
              v-if="msg.role === 'user'"
              :size="32"
              :src="userStore.user?.avatar_url || undefined"
              :icon="User"
            />
            <el-icon v-else :size="16"><MagicStick /></el-icon>
          </div>
          <div class="msg-body">
            <div class="msg-bubble">
              <!-- 用户与 AI 消息统一用 Markdown 渲染，并去除内容首尾多余空行 -->
              <!-- html 为进列表时预计算的结果：v-for 中的 v-html 若直接调方法，
                   流式期间每个 chunk 触发重渲染都会对所有历史消息重新执行
                   marked.parse + DOMPurify.sanitize，长对话时明显卡顿 -->
              <div class="markdown-body" v-html="msg.html"></div>
            </div>
            <!-- 用户消息支持"任意位置重答"：编辑该条 → 删除其后所有消息并重新生成 -->
            <div v-if="msg.role === 'user' && editingIndex !== idx" class="msg-tools">
              <button class="text-btn" type="button" :disabled="streaming" @click="startEdit(idx)">
                <el-icon :size="13"><EditPen /></el-icon>编辑
              </button>
            </div>
            <div v-if="msg.role === 'user' && editingIndex === idx" class="edit-panel">
              <el-input
                v-model="editText"
                type="textarea"
                :rows="2"
                placeholder="修改这条消息"
                @keydown.enter.exact.prevent="confirmEdit"
              />
              <div class="edit-actions">
                <el-button size="small" @click="cancelEdit">取消</el-button>
                <el-button type="primary" size="small" @click="confirmEdit">确认</el-button>
              </div>
            </div>
          </div>
        </div>

        <div v-if="streaming" class="message assistant">
          <div class="msg-avatar">
            <el-icon :size="16"><MagicStick /></el-icon>
          </div>
          <div class="msg-body">
            <div class="msg-bubble">
              <div v-if="streamText" class="markdown-body" v-html="renderMsg(streamText)"></div>
              <div v-else class="chat-stage" role="status" aria-live="polite">
                <el-icon class="is-loading"><Loading /></el-icon>
                <span>{{ stageText || '正在准备回答…' }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="chat-input">
        <div class="composer">
          <textarea
            ref="inputEl"
            v-model="inputText"
            rows="2"
            placeholder="输入你的问题，Enter 发送，Shift+Enter 换行"
            @keydown.enter.exact.prevent="sendMessage"
          ></textarea>
          <button
            v-if="streaming"
            class="send-btn is-stop"
            type="button"
            title="中断生成"
            @click="abortStream"
          >
            <el-icon :size="16"><VideoPause /></el-icon>
          </button>
          <button
            v-else
            class="send-btn"
            type="button"
            title="发送"
            :disabled="!inputText.trim()"
            @click="sendMessage"
          >
            <el-icon :size="16"><Promotion /></el-icon>
          </button>
        </div>
      </div>
    </div>
  </transition>
</template>

<script setup>
/**
 * AI 对话组件
 * ============
 * 右下角浮动聊天面板：由导航栏的 AI 悬浮按钮唤出，不遮挡页面主体，
 * 用户可以边看菜谱边追问。
 *
 * SSE（Server-Sent Events）流式传输设计：
 * =======================================
 * 1. 为什么不用 WebSocket？
 *    - AI 对话是单向流（服务器 → 客户端逐字推送），SSE 更轻量
 *    - 基于 HTTP，无需额外协议握手，与 JWT 认证自然兼容
 *    - 实现简单：fetch + ReadableStream + TextDecoder 即可
 *
 * 2. SSE 解析流程：
 *    a. fetch('/api/ai/chat') 发送 POST 请求
 *    b. 从 response.body 获取 ReadableStream
 *    c. 使用 TextDecoder 将 Uint8Array 解码为字符串
 *    d. 按换行符分割，逐行解析 'data: ...' 格式的 SSE 事件
 *    e. `[DONE]` 标记流结束，将 streamText 追加到 messages 列表
 *
 * 3. 为什么用 fetch 而非 axios？
 *    - axios 不支持 ReadableStream 的 response.body.getReader() 流式读取
 *    - 必须使用原生 fetch API 才能逐 chunk 处理 SSE 数据流
 *
 * 4. 会话管理：
 *    - 首次对话时 conversation_id 为 null，后端自动创建
 *    - 后续对话通过 X-Conversation-Id 响应头返回 conversation_id，保持上下文连续性
 *
 * 5. Markdown 渲染：
 *    - AI 返回的内容通常是 Markdown 格式（列表、加粗、代码块等）
 *    - 使用 marked 库将 Markdown 渲染为 HTML，提升可读性
 *
 * 6. 中断按钮（PRD 6.4 要求）：
 *    - 用户可在流式输出过程中点击"中断"按钮立即停止接收
 *    - 使用 AbortController 取消 fetch 请求
 *    - 已接收的内容会作为完整回复保留在对话列表中
 */
import { ref, watch, nextTick, onBeforeUnmount } from 'vue'
import { ElMessage, ElNotification } from 'element-plus'
// Markdown 渲染统一走公共工具（marked + DOMPurify 净化，防 XSS）
import { renderAiReply } from '../utils/markdown'
// SSE 流式读取与 token 校验统一走公共工具
import { streamSSE } from '../utils/sse'
import { getAuthToken } from '../utils/auth'
import { recommendations, users, ai } from '../api'
import { useAiChatStore } from '../stores/aiChat'
import { useUserStore } from '../stores/user'

const props = defineProps({ visible: Boolean })
const emit = defineEmits(['update:visible'])

const aiChatStore = useAiChatStore()
const userStore = useUserStore()

const messages = ref([])
const inputText = ref('')
const streaming = ref(false)
const streamText = ref('')
// 等待阶段的实时状态文案（由后端 stage 事件驱动，不再显示闪烁光标）
const stageText = ref('')
const msgContainer = ref(null)
const inputEl = ref(null)
const conversationId = ref(null)
// AbortController：用于中断进行中的 fetch 请求
let abortController = null
let chatVersion = 0
// 已处理的「打开指定会话」请求序号，避免 visible 与请求序号两个 watcher 重复载入
let handledRequestSeq = -1

// 编辑消息（任意位置重答）状态
const editingIndex = ref(-1)
const editText = ref('')

const quickTips = ref([
  { label: '减脂晚餐', prompt: '帮我推荐几道适合减脂的晚餐，健康又美味' },
  { label: '快手家常菜', prompt: '我想做几道快手家常菜，简单省时' },
  { label: '川菜推荐', prompt: '我想吃川菜，帮我推荐几道正宗又好吃的' },
  { label: '高蛋白食谱', prompt: '帮我推荐几道高蛋白的菜' },
  { label: '50元以内二人餐', prompt: '我想在50元以内做一顿二人餐，帮我搭配' },
])

// 渲染消息：先去除内容首尾的多余空白/换行，再走 Markdown 渲染，避免前后出现空白行
const renderMsg = (t) => renderAiReply((t || '').trim())

// 本地消息自增 key：v-for 不能用 index 作 key（编辑重答会截断数组，
// index 复用会导致 DOM 状态错乱）；历史消息优先用服务端 id，本地新消息用自增序号
let msgUid = 0
// 包装消息：进入列表时预计算 Markdown HTML（历史消息渲染一次即缓存复用，
// 流式重渲染不再重复解析；流式中的 streamText 仍逐 chunk 渲染，属打字机必要开销）
const withHtml = (m) => ({ ...m, html: renderMsg(m.content), _key: m.id ?? `local-${++msgUid}` })

// 打开面板时加载个性化"猜你想问"预设备题（登录后按用户偏好动态生成）
async function loadQuickTips() {
  try {
    const res = await recommendations.prompts({ limit: 6 })
    if (res.items && res.items.length) quickTips.value = res.items
  } catch (e) {
    console.error(e)
  }
}

// 载入指定历史会话的消息，并把 conversationId 设为该会话，后续提问自动续接上下文
async function loadConversationMessages(convId) {
  const version = chatVersion
  try {
    const res = await users.conversationDetail(convId)
    if (version !== chatVersion) return
    conversationId.value = convId
    messages.value = (res.messages || []).map(withHtml)
    nextTick(scrollToBottom)
  } catch (e) {
    console.error(e)
  }
}

// 开始一段全新对话：清空本地状态与 AI 助手内存中的上下文
function newChat() {
  newChatCleanup()
  loadQuickTips()
  nextTick(scrollToBottom)
}

// 面板打开时初始化对话：
//  - 从"对话记录"页面继续某个会话 → 载入该会话的历史消息
//  - 否则默认开启全新对话（不自动续接最近会话，由用户点"开始新对话"控制）
async function initOpen() {
  handledRequestSeq = aiChatStore.conversationRequestSeq
  newChatCleanup()
  const targetConvId = aiChatStore.consumeConversationId()
  if (targetConvId) {
    await loadConversationMessages(targetConvId)
  } else {
    loadQuickTips()
  }
  nextTick(scrollToBottom)
}

// 面板已打开时再次点「继续对话」：visible 不会变化，
// 只能靠请求序号触发切换，清空当前上下文后载入新的历史会话
async function handleOpenRequest() {
  if (!props.visible) return
  if (aiChatStore.conversationRequestSeq === handledRequestSeq) return
  await initOpen()
}

// 面板打开时清理流式与输入状态（供 initOpen 复用）
function newChatCleanup() {
  chatVersion += 1
  abortController?.abort()
  abortController = null
  messages.value = []
  streamText.value = ''
  stageText.value = ''
  inputText.value = ''
  streaming.value = false
  conversationId.value = null
  editingIndex.value = -1
  editText.value = ''
}

// handleClose：关闭聊天面板
function handleClose() {
  emit('update:visible', false)
}

// Esc 关闭：面板是浮层而非模态框，不拦焦点，用户可随时用 Esc 收起
function onKeydown(e) {
  if (e.key === 'Escape' && props.visible) handleClose()
}

// renderAiReply 由 ../utils/markdown 提供（marked + DOMPurify 净化 + 引用编号转链接）

function scrollToBottom() {
  if (msgContainer.value) {
    nextTick(() => {
      msgContainer.value.scrollTop = msgContainer.value.scrollHeight
    })
  }
}

// 流式期间的滚动做节流：SSE 高频推流时每个 chunk 都 nextTick 会让微任务队列堆积，
// 长对话出现渲染卡顿；150ms 一次的滚动节奏肉眼无感
let lastScrollAt = 0
function scrollToBottomThrottled() {
  const now = Date.now()
  if (now - lastScrollAt < 150) return
  lastScrollAt = now
  scrollToBottom()
}

function sendQuickTip(tip) {
  // 点击预设标签：只把问题填入输入框并聚焦，不自动发送，由用户确认后再发送
  inputText.value = tip
  nextTick(() => inputEl.value?.focus())
}

// 中断流式输出：保留已接收内容作为完整回复
function abortStream() {
  if (abortController) {
    abortController.abort()
    abortController = null
  }
  if (streaming.value) {
    // 将已接收的流文本作为 AI 回复保留
    if (streamText.value) {
      messages.value.push(withHtml({ role: 'assistant', content: streamText.value + '\n\n_(已中断)_' }))
    }
    streamText.value = ''
    stageText.value = ''
    streaming.value = false
    scrollToBottom()
  }
}

async function sendMessage() {
  const text = inputText.value.trim()
  if (!text || streaming.value) return

  const token = getAuthToken()
  if (!token) {
    ElMessage.warning('请先登录后使用 AI 对话')
    return
  }

  messages.value.push(withHtml({ role: 'user', content: text }))
  inputText.value = ''
  streaming.value = true
  streamText.value = ''
  stageText.value = '正在理解你的问题…'
  scrollToBottom()

  // 为本次请求创建独立的 AbortController
  const requestController = new AbortController()
  abortController = requestController
  const isCurrentRequest = () => abortController === requestController && !requestController.signal.aborted

  try {
    const { conversationId: convId } = await streamSSE({
      url: ai.chatStreamUrl,
      body: {
        message: text,
        conversation_id: conversationId.value,
      },
      signal: requestController.signal,
      onChunk: (chunk) => {
        if (!isCurrentRequest()) return
        streamText.value += chunk
        scrollToBottomThrottled()
      },
      onStage: (stage) => {
        if (!isCurrentRequest()) return
        if (stage && stage.text) stageText.value = stage.text
      },
      onDone: () => {
        if (!isCurrentRequest()) return
        // 流结束：将累积的流文本作为 AI 回复保留
        messages.value.push(withHtml({ role: 'assistant', content: streamText.value }))
        streamText.value = ''
        stageText.value = ''
        streaming.value = false
        scrollToBottom()
      },
    })
    if (!isCurrentRequest()) return
    // 从响应头获取会话 ID（streamSSE 返回），后续多轮对话复用
    if (convId) conversationId.value = parseInt(convId)
    // 兜底：流自然结束但未触发 onDone 时收敛 UI 状态
    if (streaming.value) {
      if (streamText.value) {
        messages.value.push(withHtml({ role: 'assistant', content: streamText.value }))
      }
      streamText.value = ''
      stageText.value = ''
      streaming.value = false
    }
    // AI 完整回复结束：若面板是关闭状态（用户在别的页面），弹通知，点击可回到聊天窗口
    notifyAiFinished()
  } catch (e) {
    if (!isCurrentRequest()) return
    // 记录真实原因到控制台，便于排查（如网络/热重载导致的流中断）
    console.error('AI 流式对话失败:', e)
    messages.value.push(withHtml({ role: 'assistant', content: 'AI 服务暂时不可用，请稍后重试。' }))
    streamText.value = ''
    stageText.value = ''
    streaming.value = false
  } finally {
    if (abortController === requestController) abortController = null
    // 会话已创建/更新（含中断保留的部分回复）：通知对话记录页刷新
    aiChatStore.markConversationChanged()
  }
}

// 编辑指定用户消息：进入内联编辑态
function startEdit(idx) {
  if (streaming.value) return
  const msg = messages.value[idx]
  if (!msg || msg.role !== 'user') return
  editingIndex.value = idx
  editText.value = msg.content
}

function cancelEdit() {
  editingIndex.value = -1
  editText.value = ''
}

// 确认编辑：先取权威消息 ID，调用后端"重答编辑"（删除其后所有消息），
// 截断本地历史，再自动从该处重新生成回答
async function confirmEdit() {
  const text = editText.value.trim()
  const idx = editingIndex.value
  editingIndex.value = -1
  editText.value = ''
  if (!text || idx < 0) return

  try {
    // 重新拉取权威会话列表，拿到该位置用户消息的真实 id（新发送的消息本地可能没有 id）
    const detail = await users.conversationDetail(conversationId.value)
    const serverMsgs = detail.messages || []
    const target = serverMsgs[idx]
    if (!target || target.role !== 'user') {
      ElMessage.warning('该消息暂不可编辑')
      return
    }
    await ai.rewindEdit(conversationId.value, {
      message_id: target.id,
      new_content: text,
    })
    // 保留该条之前的消息，作为本次重答的上下文
    messages.value = messages.value.slice(0, idx)
    inputText.value = text
    scrollToBottom()
    // 自动从该处重新生成
    sendMessage()
  } catch (e) {
    console.error('重答编辑失败:', e)
    ElMessage.error('修改失败，请稍后再试')
  }
}

// AI 完整回复后提醒：右上角非侵入通知，点击回到聊天窗口（不抢焦点）
function notifyAiFinished() {
  if (props.visible) return // 面板正开着，用户在看着，无需提醒
  const last = messages.value[messages.value.length - 1]
  const summary = (last && last.content ? String(last.content) : '')
    .replace(/\s+/g, ' ').slice(0, 60)
  ElNotification({
    title: 'AI 烹饪助手已回复',
    message: summary || 'AI 已完成回复，点击查看',
    type: 'success',
    position: 'top-right',
    duration: 6000,
    onClick: () => {
      aiChatStore.open(conversationId.value)
    },
  })
}

watch(() => props.visible, (val) => {
  if (val) {
    handleOpenRequest()
    window.addEventListener('keydown', onKeydown)
  } else {
    window.removeEventListener('keydown', onKeydown)
  }
})

// 面板已打开时切换会话：open(id) 只改请求序号，不会触发上面的 visible watcher
watch(
  () => aiChatStore.conversationRequestSeq,
  () => handleOpenRequest()
)

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<style scoped>
/* 右下角浮动面板：贴悬浮按钮左侧展开，不遮罩页面主体，用户可边浏览边追问 */
.ai-panel {
  position: fixed;
  right: 104px;
  bottom: 32px;
  width: min(580px, calc(100vw - 136px));
  height: min(760px, calc(100vh - 104px));
  background: #ffffff;
  border: 1px solid var(--border-subtle);
  border-radius: 18px;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.18), 0 2px 10px rgba(15, 23, 42, 0.06);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  z-index: 2000;
}

.ai-panel-enter-active,
.ai-panel-leave-active {
  transition: opacity 0.22s ease, transform 0.22s ease;
  transform-origin: bottom right;
}
.ai-panel-enter-from,
.ai-panel-leave-to {
  opacity: 0;
  transform: translateY(16px) scale(0.97);
}

.ai-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 14px 14px 16px;
  border-bottom: 1px solid #eef2f8;
  flex-shrink: 0;
}

.ai-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ai-logo {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: linear-gradient(140deg, #3b82f6 0%, #2563eb 55%, #1d4ed8 100%);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.ai-titles {
  min-width: 0;
}

.ai-titles h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #0f172a;
  line-height: 1.3;
}

.ai-titles p {
  margin: 2px 0 0;
  font-size: 12px;
  color: #94a3b8;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ai-header-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.icon-btn {
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #64748b;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 0.2s ease, color 0.2s ease;
}

.icon-btn:hover {
  background: #f1f5f9;
  color: #2563eb;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 22px 22px;
  background: #f7f9fc;
}

/* ===== 空态 ===== */
/* 面板较高时空态若顶对齐，下方会留一大片空白；改为整体垂直居中 */
.chat-empty {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 4px;
  text-align: center;
}

.empty-icon {
  width: 60px;
  height: 60px;
  margin: 0 auto 16px;
  border-radius: 18px;
  background: #eff6ff;
  color: #2563eb;
  display: flex;
  align-items: center;
  justify-content: center;
}

.chat-empty h3 {
  margin: 0 0 6px;
  font-size: 18px;
  color: #0f172a;
  font-weight: 600;
}

.empty-desc {
  margin: 0 0 26px;
  font-size: 14px;
  color: #94a3b8;
}

.tips-label {
  text-align: left;
  font-size: 12px;
  color: #94a3b8;
  margin-bottom: 10px;
}

/* 面板变宽后预设问题排两列，避免一列细长条显得空 */
.quick-tips {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.qt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  background: #ffffff;
  border: 1px solid #e6ecf5;
  border-radius: 12px;
  font-size: 13px;
  color: #334155;
  cursor: pointer;
  transition: border-color 0.2s ease, background-color 0.2s ease,
    color 0.2s ease, transform 0.2s ease;
}

.qt:hover {
  border-color: #93c5fd;
  background: #eff6ff;
  color: #2563eb;
  transform: translateX(2px);
}

.qt-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qt-arrow {
  flex-shrink: 0;
  color: #cbd5e1;
  transition: color 0.2s ease;
}

.qt:hover .qt-arrow {
  color: #2563eb;
}

/* ===== 消息 ===== */
.message {
  display: flex;
  gap: 10px;
  margin-bottom: 16px;
  align-items: flex-start;
}

.message.user {
  flex-direction: row-reverse;
}

.msg-avatar {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  flex-shrink: 0;
  overflow: hidden;
}

/* AI 用主色、用户用中性灰蓝：整屏只保留一套蓝色，气泡与头像不再撞色 */
.message.user .msg-avatar {
  background: #94a3b8;
}

.message.assistant .msg-avatar {
  background: linear-gradient(140deg, #3b82f6 0%, #1d4ed8 100%);
}

.msg-bubble {
  width: fit-content;
  max-width: 100%;
  min-width: 40px;
  padding: 10px 14px;
  border-radius: 14px;
  line-height: 1.65;
  font-size: 14px;
  word-break: break-word;
}

/* 消息主体列：气泡 + 编辑控件（用户消息右对齐，AI 左对齐） */
.msg-body {
  flex: 1 1 auto;
  min-width: 0;
  max-width: 78%;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.message.user .msg-body {
  align-items: flex-end;
}
.message.assistant .msg-body {
  align-items: flex-start;
}

.msg-tools {
  line-height: 1;
}

.text-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 4px;
  border: none;
  background: transparent;
  font-size: 12px;
  color: #94a3b8;
  cursor: pointer;
  transition: color 0.2s ease;
}

.text-btn:hover:not(:disabled) {
  color: #2563eb;
}

.text-btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.edit-panel {
  width: 100%;
  max-width: 320px;
  background: #ffffff;
  border: 1px solid #d9e2f0;
  border-radius: 10px;
  padding: 10px;
  box-shadow: 0 6px 18px rgba(37, 99, 235, 0.1);
}

.edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}

.message.user .msg-bubble {
  background: #2563eb;
  color: #ffffff;
  border-bottom-right-radius: 4px;
}

.message.assistant .msg-bubble {
  background: #ffffff;
  color: #1e293b;
  border: 1px solid #e6ecf5;
  border-bottom-left-radius: 4px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}

.msg-bubble p {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

/* Markdown 渲染样式 —— 适配聊天气泡内的标题、列表、代码块等 */
/* 用户气泡为蓝底白字，Markdown 内文字保持白色以保证可读性 */
.message.user .markdown-body :deep(p),
.message.user .markdown-body :deep(li),
.message.user .markdown-body :deep(h1),
.message.user .markdown-body :deep(h2),
.message.user .markdown-body :deep(h3),
.message.user .markdown-body :deep(h4),
.message.user .markdown-body :deep(strong),
.message.user .markdown-body :deep(em),
.message.user .markdown-body :deep(blockquote) {
  color: #ffffff;
}

.message.user .markdown-body :deep(a) {
  color: #bfdbfe;
}

.message.user .markdown-body :deep(code) {
  background: rgba(255, 255, 255, 0.18);
  color: #ffffff;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin: 8px 0 6px;
  font-weight: 600;
  line-height: 1.4;
}

.markdown-body :deep(h1) { font-size: 17px; }
.markdown-body :deep(h2) { font-size: 16px; }
.markdown-body :deep(h3) { font-size: 15px; }
.markdown-body :deep(h4) { font-size: 14px; }

.markdown-body :deep(p) {
  margin: 6px 0;
  word-break: break-word;
}

.markdown-body :deep(p:first-child),
.markdown-body :deep(h1:first-child),
.markdown-body :deep(h2:first-child),
.markdown-body :deep(h3:first-child) {
  margin-top: 0;
}

.markdown-body :deep(p:last-child) {
  margin-bottom: 0;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  margin: 6px 0;
  padding-left: 20px;
}

.markdown-body :deep(li) {
  margin: 2px 0;
}

.markdown-body :deep(strong) {
  font-weight: 600;
  color: #1e293b;
}

.markdown-body :deep(em) {
  font-style: italic;
  color: #64748b;
}

.markdown-body :deep(code) {
  background: #f1f5f9;
  color: #db2777;
  padding: 2px 6px;
  border-radius: 4px;
  font-family: 'Consolas', 'Monaco', monospace;
  font-size: 13px;
}

.markdown-body :deep(pre) {
  background: #1e293b;
  color: #e2e8f0;
  padding: 12px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 8px 0;
}

.markdown-body :deep(pre code) {
  background: transparent;
  color: inherit;
  padding: 0;
}

.markdown-body :deep(blockquote) {
  margin: 8px 0;
  padding: 8px 12px;
  border-left: 3px solid #2563eb;
  border-radius: 0 8px 8px 0;
  background: #f8fafd;
  color: #64748b;
}

.markdown-body :deep(table) {
  border-collapse: collapse;
  margin: 8px 0;
  width: 100%;
  font-size: 13px;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  border: 1px solid #e5e7eb;
  padding: 6px 10px;
  text-align: left;
}

.markdown-body :deep(th) {
  background: #f8fafd;
  font-weight: 600;
}

.markdown-body :deep(a) {
  color: #2563eb;
  text-decoration: none;
}

.markdown-body :deep(a:hover) {
  text-decoration: underline;
}

/* 引用编号 [n]：小号上标胶囊，点击在新标签页打开对应参考资料 */
.markdown-body :deep(a.cite) {
  display: inline-block;
  min-width: 16px;
  padding: 0 4px;
  margin: 0 1px;
  font-size: 11px;
  line-height: 16px;
  text-align: center;
  color: #2563eb;
  background: #eff6ff;
  border-radius: 4px;
  text-decoration: none;
  vertical-align: super;
}

.markdown-body :deep(a.cite:hover) {
  background: #dbeafe;
  color: #1d4ed8;
}

/* 等待阶段状态：用加载图标 + 文案替代闪烁光标 */
.chat-stage {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #64748b;
  font-size: 13px;
  line-height: 1.6;
}

.chat-stage .el-icon {
  color: #2563eb;
  font-size: 15px;
  flex-shrink: 0;
}

/* ===== 输入区：输入框与发送按钮合成一个圆角容器 ===== */
.chat-input {
  padding: 12px 14px 14px;
  border-top: 1px solid #eef2f8;
  background: #ffffff;
  flex-shrink: 0;
}

.composer {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 8px 8px 8px 14px;
  border: 1px solid #dbe4f0;
  border-radius: 14px;
  background: #ffffff;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}

.composer:focus-within {
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.12);
}

.composer textarea {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  resize: none;
  background: transparent;
  padding: 4px 0;
  max-height: 120px;
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  color: #1e293b;
}

.composer textarea::placeholder {
  color: #a8b3c4;
}

.send-btn {
  width: 36px;
  height: 36px;
  border: none;
  border-radius: 10px;
  background: #2563eb;
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.2s ease, opacity 0.2s ease;
}

.send-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.send-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.send-btn.is-stop {
  background: #fef2f2;
  color: #dc2626;
}

.send-btn.is-stop:hover {
  background: #fee2e2;
}

/* 移动端：铺满整屏，避免窄屏下面板被挤压 */
@media (max-width: 767px) {
  .ai-panel {
    right: 0;
    bottom: 0;
    width: 100%;
    height: 100%;
    border: none;
    border-radius: 0;
  }
  .ai-panel-enter-from,
  .ai-panel-leave-to {
    transform: translateY(24px);
  }
  .quick-tips {
    grid-template-columns: 1fr;
  }
}
</style>
