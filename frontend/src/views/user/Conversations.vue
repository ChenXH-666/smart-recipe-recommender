<template>
  <div class="conversations-page">
    <el-card class="header-card" shadow="never">
      <div class="page-header">
        <div class="header-info">
          <h1>AI 对话记录</h1>
        </div>
        <span class="conv-count">共 {{ total }} 条对话</span>
      </div>
    </el-card>

    <div class="content">
      <div v-if="loading" class="conv-grid">
        <SkeletonCard v-for="i in 6" :key="i" variant="text" />
      </div>

      <div v-else-if="items.length" class="conv-grid">
        <div
          v-for="c in items"
          :key="c.id"
          class="conv-card"
          @click="showDetail(c.id)"
        >
          <!-- 顶部：用户提问作为卡片标题 + 右上角查看详情入口 -->
          <div class="conv-head">
            <h3 class="conv-title">{{ c.user_message || c.title || '新对话' }}</h3>
            <div class="arrow-btn" title="查看详情">
              <el-icon :size="15"><TopRight /></el-icon>
            </div>
          </div>

          <!-- 中部：AI 回复摘要预览（Markdown 渲染 + 行数截断） -->
          <div class="ai-preview">
            <div class="markdown-body" v-html="renderMarkdown(c.ai_reply || '暂无回复内容')"></div>
          </div>

          <!-- 底部：删除（弱化）+ 继续对话（主操作） -->
          <div class="card-footer">
            <button class="del-btn" type="button" @click.stop="onDelete(c)">
              <el-icon :size="14"><Delete /></el-icon>删除
            </button>
            <el-button type="primary" plain size="small" @click.stop="continueChat(c.id)">
              <el-icon><ChatDotSquare /></el-icon>继续对话
            </el-button>
          </div>
        </div>
      </div>

      <EmptyState
        v-if="items.length === 0 && !loading"
        :icon="ChatDotSquare"
        text="暂无对话记录，去和 AI 助手聊聊吧～"
      />
    </div>

    <div class="pagination" v-if="total > pageSize">
      <el-pagination
        background
        layout="prev, pager, next"
        :total="total"
        :page-size="pageSize"
        v-model:current-page="page"
        @current-change="() => load()"
      />
    </div>

    <!-- 对话详情弹窗：完整展示用户提问与 AI 全部回复 -->
    <el-dialog v-model="dialogVisible" title="对话详情" width="740px" align-center>
      <div v-if="detailMessages.length" class="msg-list">
        <div v-for="msg in detailMessages" :key="msg.id" :class="['msg', msg.role]">
          <div class="msg-avatar">
            <el-icon v-if="msg.role === 'user'" :size="16"><User /></el-icon>
            <el-icon v-else :size="16"><MagicStick /></el-icon>
          </div>
          <div class="msg-body">
            <div class="msg-bubble">
              <div class="markdown-body" v-html="renderMsg(msg.content)"></div>
            </div>
            <span class="msg-time">{{ formatDate(msg.created_at) }}</span>
          </div>
        </div>
      </div>
      <div v-else class="empty-inline">
        暂无对话内容
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
/**
 * AI 对话记录页面（卡片网格布局）
 * ==============================
 * 设计模式：会话卡片网格 → 点击卡片打开对话详情（Dialog）
 *
 * 数据模型（AiConversationOut）：
 *   id, title, user_message（首条用户提问）, ai_reply（最后一条 AI 回复）
 *   - 卡片标题展示 user_message
 *   - 摘要区展示 ai_reply（前端按行数截断）
 *
 * 交互：
 *   - 点击卡片任意区域 → 打开对话详情弹窗
 *   - 左下角"删除" → 二次确认 → 删除该条会话（复用原删除接口）
 *   - 右下角"继续对话" → 打开 AI 面板并续接该会话
 */
import { ChatDotSquare } from '@element-plus/icons-vue'
import EmptyState from '../../components/EmptyState.vue'
import { ref, watch, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { users, ai } from '../../api'
import { useAiChatStore } from '../../stores/aiChat'
import { renderMarkdown, renderAiReply } from '../../utils/markdown'
import SkeletonCard from '../../components/SkeletonCard.vue'

const aiChatStore = useAiChatStore()

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 12
const loading = ref(false)
const dialogVisible = ref(false)
const detailMessages = ref([])

// 渲染消息：去除首尾多余空白/换行后按 Markdown 渲染，避免前后出现空白行
const renderMsg = (t) => renderAiReply((t || '').trim())

function formatDate(d) {
  if (!d) return '—'
  const date = new Date(d)
  return date.toLocaleDateString('zh-CN') + ' ' + date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}

// silent=true 用于后台静默刷新，避免用户正在看面板时页面闪加载遮罩
async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const res = await users.conversations({ page: page.value, page_size: pageSize })
    items.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    // 错误已由全局拦截器提示
  } finally {
    if (!silent) loading.value = false
  }
}

async function showDetail(id) {
  try {
    const res = await users.conversationDetail(id)
    detailMessages.value = res.messages || []
    dialogVisible.value = true
  } catch (e) {
    console.error(e)
  }
}

// 继续对话：打开 AI 面板并载入该历史会话，问题可直接续追问
function continueChat(id) {
  aiChatStore.open(id)
}

// 删除会话 —— PRD FR-A04，调用 DELETE /ai/conversations/:id
async function onDelete(conv) {
  const display = conv.title || conv.user_message || '新对话'
  try {
    await ElMessageBox.confirm(
      `确定要删除会话 "${display}" 吗？删除后无法恢复。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await ai.deleteConversation(conv.id)
    ElMessage.closeAll()  // 清除残留的 ElMessageBox 遮罩和 toast
    ElMessage.success('会话已删除')
    // 如果当前页只剩一条且不是第一页，删除后回到上一页
    if (items.value.length === 1 && page.value > 1) {
      page.value -= 1
    }
    load()
  } catch (e) {
    // 拦截器已显示错误
  }
}

// AI 面板完成一轮问答后静默重拉列表：卡片的最后回复、提问标题和总数即时更新，
// 用户不必先离开再回到本页（面板可能仍开着，不能依赖路由重新挂载）
watch(
  () => aiChatStore.conversationsVersion,
  () => load(true)
)

onMounted(() => load())
</script>

<style scoped>
.conversations-page {
  max-width: 1200px;
  margin: 0 auto;
}

.header-card {
  margin-bottom: 20px;
  border-radius: 14px;
  border: 1px solid #e6ecf5;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.header-info h1 {
  margin: 0;
  font-size: 24px;
  color: #1e293b;
  font-weight: 700;
  letter-spacing: 0.2px;
}

.conv-count {
  color: #2563eb;
  font-size: 14px;
  background: #eff6ff;
  border-radius: 16px;
  padding: 4px 14px;
}

.content {
  min-height: 300px;
}

/* 卡片网格：自适应列数（宽屏 3 列，渐窄自动减少）。
   minmax(0, 1fr) 而非 1fr：1fr 等价于 minmax(auto, 1fr)，
   长代码块/不可断行内容会撑大轨道最小宽度，导致第三列明显更宽 */
.conv-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 20px;
  margin-bottom: 24px;
}

@media (max-width: 1200px) {
  .conv-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .conv-grid {
    grid-template-columns: 1fr;
  }
}

/* 卡片：白底、圆角、轻阴影；同一行卡片等高，底部操作栏贴底对齐 */
.conv-card {
  background: #fff;
  border-radius: 14px;
  border: 1px solid var(--border-subtle);
  box-shadow: var(--shadow-xs);
  padding: 18px;
  cursor: pointer;
  /* 允许卡片在等宽轨道内收缩，内容再由内部 overflow 截断 */
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition: box-shadow 0.25s ease, transform 0.25s ease, border-color 0.25s ease;
}

.conv-card:hover {
  box-shadow: 0 14px 32px rgba(37, 99, 235, 0.12);
  border-color: #c7d9f5;
  transform: translateY(-2px);
}

.conv-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.conv-title {
  margin: 0;
  flex: 1;
  min-width: 0;
  font-size: 15px;
  font-weight: 600;
  color: #0f172a;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.arrow-btn {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: #f1f5f9;
  color: #64748b;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background-color 0.2s ease, color 0.2s ease;
}

.conv-card:hover .arrow-btn {
  background: #2563eb;
  color: #fff;
}

/* 中部：AI 回复摘要预览，Markdown 渲染后按行数截断 */
.ai-preview {
  flex: 1;
  min-width: 0;
  max-width: 100%;
  color: #64748b;
  font-size: 13px;
  line-height: 1.65;
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 注意：不要再给 .markdown-body 加 overflow:hidden，
   会让外层 .ai-preview 的 -webkit-line-clamp 失效，摘要变成全文展开 */

.ai-preview .markdown-body :deep(p) {
  margin: 2px 0;
  color: #64748b;
}

.ai-preview .markdown-body :deep(h1),
.ai-preview .markdown-body :deep(h2),
.ai-preview .markdown-body :deep(h3),
.ai-preview .markdown-body :deep(h4) {
  margin: 4px 0 2px;
  font-size: 14px;
  color: #374151;
}

.ai-preview .markdown-body :deep(ul),
.ai-preview .markdown-body :deep(ol) {
  margin: 2px 0;
  padding-left: 18px;
}

.ai-preview .markdown-body :deep(li) {
  margin: 1px 0;
}

.ai-preview .markdown-body :deep(strong) {
  font-weight: 600;
  color: #374151;
}

.ai-preview .markdown-body :deep(table) {
  display: none;
}

/* 底部：删除（弱化为文字按钮）+ 继续对话 */
.card-footer {
  margin-top: auto;
  padding-top: 12px;
  border-top: 1px dashed #eef2f7;
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.del-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 6px;
  border: none;
  border-radius: 6px;
  background: transparent;
  font-size: 13px;
  color: #94a3b8;
  cursor: pointer;
  transition: color 0.2s ease, background-color 0.2s ease;
}

.del-btn:hover {
  color: #dc2626;
  background: #fef2f2;
}



.pagination {
  display: flex;
  justify-content: center;
  padding: 20px 0 8px;
}

/* ===== 对话详情弹窗：与 AI 聊天面板同一套气泡语言 ===== */
.msg-list {
  display: flex;
  flex-direction: column;
  gap: 18px;
  max-height: 62vh;
  overflow-y: auto;
  padding: 18px 16px;
  background: #f7f9fc;
  border-radius: 12px;
}

.msg {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.msg.user {
  flex-direction: row-reverse;
}

.msg-avatar {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  flex-shrink: 0;
}

.msg.user .msg-avatar {
  background: #94a3b8;
}

.msg.assistant .msg-avatar {
  background: linear-gradient(140deg, #3b82f6 0%, #1d4ed8 100%);
}

.msg-body {
  flex: 1 1 auto;
  min-width: 0;
  max-width: 82%;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.msg.user .msg-body {
  align-items: flex-end;
}

.msg.assistant .msg-body {
  align-items: flex-start;
}

.msg-bubble {
  width: fit-content;
  max-width: 100%;
  padding: 10px 14px;
  border-radius: 14px;
  line-height: 1.65;
  font-size: 14px;
  word-break: break-word;
}

.msg.user .msg-bubble {
  background: #2563eb;
  color: #fff;
  border-bottom-right-radius: 4px;
}

.msg.assistant .msg-bubble {
  background: #ffffff;
  color: #1e293b;
  border: 1px solid #e6ecf5;
  border-bottom-left-radius: 4px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}

.msg-bubble p {
  margin: 0 0 4px;
  white-space: pre-wrap;
  word-break: break-word;
}

/* Markdown 渲染样式（适配对话气泡） */
.msg-bubble .markdown-body :deep(h1),
.msg-bubble .markdown-body :deep(h2),
.msg-bubble .markdown-body :deep(h3),
.msg-bubble .markdown-body :deep(h4) {
  margin: 8px 0 6px;
  font-weight: 600;
  line-height: 1.4;
}

.msg-bubble .markdown-body :deep(p) {
  margin: 6px 0;
  white-space: normal;
  word-break: break-word;
}

.msg-bubble .markdown-body :deep(ul),
.msg-bubble .markdown-body :deep(ol) {
  margin: 6px 0;
  padding-left: 20px;
}

.msg-bubble .markdown-body :deep(li) {
  margin: 2px 0;
}

.msg-bubble .markdown-body :deep(strong) {
  font-weight: 600;
}

.msg-bubble .markdown-body :deep(code) {
  background: #f1f5f9;
  color: #db2777;
  padding: 2px 6px;
  border-radius: 4px;
  font-family: 'Consolas', 'Monaco', monospace;
  font-size: 13px;
}

.msg-bubble .markdown-body :deep(pre) {
  background: #1e293b;
  color: #e2e8f0;
  padding: 12px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 8px 0;
}

.msg-bubble .markdown-body :deep(pre code) {
  background: transparent;
  color: inherit;
  padding: 0;
}

.msg-bubble .markdown-body :deep(blockquote) {
  margin: 8px 0;
  padding: 6px 12px;
  border-left: 3px solid #2563eb;
  border-radius: 0 8px 8px 0;
  background: #f8fafd;
  color: #6b7280;
}

.msg-bubble .markdown-body :deep(table) {
  border-collapse: collapse;
  margin: 8px 0;
  width: 100%;
  font-size: 13px;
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

.msg-bubble .markdown-body :deep(th),
.msg-bubble .markdown-body :deep(td) {
  border: 1px solid #e5e7eb;
  padding: 6px 10px;
  text-align: left;
}

.msg-bubble .markdown-body :deep(th) {
  background: #f8fafd;
  font-weight: 600;
}

/* 用户气泡蓝底白字：Markdown 内文字保持白色 */
.msg.user .markdown-body :deep(p),
.msg.user .markdown-body :deep(li),
.msg.user .markdown-body :deep(strong),
.msg.user .markdown-body :deep(h1),
.msg.user .markdown-body :deep(h2),
.msg.user .markdown-body :deep(h3),
.msg.user .markdown-body :deep(h4) {
  color: #fff;
}

.msg.user .markdown-body :deep(code) {
  background: rgba(255, 255, 255, 0.18);
  color: #fff;
}

.msg-time {
  font-size: 11px;
  color: #a8b3c4;
}

.empty-inline {
  text-align: center;
  padding: 40px 20px;
  color: #94a3b8;
  font-size: 14px;
}

@media (max-width: 767px) {
  .page-header {
    flex-wrap: wrap;
    gap: 10px;
  }
}
</style>
