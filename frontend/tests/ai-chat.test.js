import test from 'node:test'
import assert from 'node:assert/strict'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { clock, deferred, modules, setupComponent, streamingResponse } from './helpers.js'

async function fixture(t, options = {}) {
  setActivePinia(createPinia())
  const requests = []
  const env = modules({
    mocks: {
      'api/index.js': {
        ai: { chatStreamUrl: '/mock' },
        // stores/user.js 会从 api 导入 auth；本组件测试不触发登录，仅需可链接的桩
        auth: { login: async () => ({}), register: async () => ({}) },
        recommendations: { prompts: async () => ({ items: [] }) },
        users: { conversationDetail: options.detail || (async () => ({ messages: [] })) },
      },
      ...(options.realSSE ? {} : { 'utils/sse.js': { streamSSE(opts) {
        const pending = deferred()
        requests.push({ ...pending, ...opts })
        return pending.promise
      } } }),
    },
    globals: options.globals,
  })
  const component = await env.load('components/AiChatDialog.vue')
  const mounted = setupComponent(t, component.default, { visible: true })
  const { useAiChatStore } = await env.load('stores/aiChat.js')
  const { state } = mounted
  return {
    ...env, ...mounted, requests, store: useAiChatStore(),
    send(text) { state.inputText.value = text; return state.sendMessage() },
  }
}

function contents(state) { return Array.from(state.messages.value, message => message.content) }

// watcher 的 pre 刷新 + 组件内部的异步历史加载都要等到
async function flushOpen() {
  await nextTick()
  await new Promise(resolve => setTimeout(resolve, 0))
}

for (const ending of ['resolve', 'reject']) {
  test(`新对话取消旧流，忽略旧 chunk/DONE/${ending}/会话 ID，不清理新请求`, async t => {
    const f = await fixture(t)
    const old = f.send('旧问题')
    f.requests[0].onChunk('旧内容')
    f.state.newChat()
    assert.equal(f.requests[0].signal.aborted, true)
    assert.deepEqual(contents(f.state), [])
    const current = f.send('新问题')
    f.requests[1].onChunk('新内容')
    f.requests[0].onChunk('过时的增量')
    f.requests[0].onDone()
    if (ending === 'resolve') f.requests[0].resolve({ conversationId: '111' })
    else f.requests[0].reject(new Error('late old failure'))
    await old
    assert.equal(f.state.streamText.value, '新内容')
    assert.equal(f.state.streaming.value, true)
    assert.equal(f.state.conversationId.value, null)
    assert.deepEqual(contents(f.state), ['新问题'])
    assert.equal(f.errors.length, 0)
    assert.equal(f.notifications.length, 0)
    f.state.abortStream()
    assert.equal(f.requests[1].signal.aborted, true)
    f.requests[1].reject(new DOMException('Aborted', 'AbortError'))
    await current
    assert.deepEqual(contents(f.state), ['新问题', '新内容\n\n_(已中断)_'])
  })
}

test('等待阶段文案由 stage 事件驱动，完成与中断后清空', async t => {
  const f = await fixture(t)
  const sending = f.send('问题')
  assert.equal(f.state.stageText.value, '正在理解你的问题…')
  f.requests[0].onStage({ type: 'stage', stage: 'retrieve', text: '正在召回相关菜谱…' })
  assert.equal(f.state.stageText.value, '正在召回相关菜谱…')
  f.requests[0].onChunk('答复')
  f.requests[0].onDone()
  assert.equal(f.state.stageText.value, '')
  f.requests[0].resolve({ conversationId: '42' })
  await sending
  assert.deepEqual(contents(f.state), ['问题', '答复'])

  const aborted = f.send('再问')
  f.requests[1].onStage({ type: 'stage', stage: 'generate', text: '正在生成回答…' })
  f.state.abortStream()
  assert.equal(f.state.stageText.value, '')
  f.requests[1].reject(new DOMException('Aborted', 'AbortError'))
  await aborted
})

test('旧 onDone 后的新请求不会被旧 Promise 收尾或返回 ID 覆盖', async t => {
  const f = await fixture(t)
  const old = f.send('第一问')
  f.requests[0].onChunk('第一答')
  f.requests[0].onDone()
  const current = f.send('第二问')
  f.requests[1].onChunk('第二答')
  f.requests[0].resolve({ conversationId: '111' })
  await old
  assert.equal(f.state.conversationId.value, null)
  assert.equal(f.state.streaming.value, true)
  assert.equal(f.state.streamText.value, '第二答')
  f.requests[1].onDone()
  f.requests[1].resolve({ conversationId: '222' })
  await current
  assert.equal(f.state.conversationId.value, 222)
  assert.deepEqual(contents(f.state), ['第一问', '第一答', '第二问', '第二答'])
})

test('初始化历史会话取消旧流并使用历史会话 ID 继续提问', async t => {
  const history = deferred()
  const f = await fixture(t, { detail: () => history.promise })
  const old = f.send('旧问题')
  f.store.open(72)
  const opening = f.state.initOpen()
  assert.equal(f.requests[0].signal.aborted, true)
  history.resolve({ messages: [{ id: 1, role: 'user', content: '历史问题' }] })
  await opening
  f.requests[0].onChunk('旧内容')
  f.requests[0].onDone()
  f.requests[0].resolve({ conversationId: '111' })
  await old
  assert.deepEqual(contents(f.state), ['历史问题'])
  assert.equal(f.state.conversationId.value, 72)
  const current = f.send('继续提问')
  assert.equal(f.requests[1].body.conversation_id, 72)
  f.requests[1].onChunk('续答')
  f.requests[1].onDone()
  f.requests[1].resolve({ conversationId: '72' })
  await current
  assert.deepEqual(contents(f.state), ['历史问题', '继续提问', '续答'])
})

test('尚未加载完成的旧历史会话不能覆盖新对话', async t => {
  const history = deferred()
  const f = await fixture(t, { detail: () => history.promise })
  f.store.open(72)
  const opening = f.state.initOpen()
  f.state.newChat()
  history.resolve({ messages: [{ role: 'user', content: '过期历史' }] })
  await opening
  assert.equal(f.state.conversationId.value, null)
  assert.deepEqual(contents(f.state), [])
})

for (const partial of ['', '已经生成的内容']) {
  test(`用户中断保留原显示语义：${partial ? '有部分回复' : '尚无回复'}`, async t => {
    const f = await fixture(t)
    const sending = f.send('问题')
    if (partial) f.requests[0].onChunk(partial)
    f.state.abortStream()
    assert.equal(f.requests[0].signal.aborted, true)
    f.requests[0].onChunk('迟到内容')
    f.requests[0].onDone()
    f.requests[0].reject(new DOMException('Aborted', 'AbortError'))
    await sending
    assert.deepEqual(contents(f.state), partial ? ['问题', partial + '\n\n_(已中断)_'] : ['问题'])
    assert.equal(f.state.streaming.value, false)
    assert.equal(f.state.streamText.value, '')
    assert.equal(f.errors.length, 0)
  })
}

test('关闭弹窗不取消生成，完成后通知仍可打开返回的会话', async t => {
  const f = await fixture(t)
  const sending = f.send('问题')
  f.state.handleClose()
  assert.deepEqual(f.emitted, [['update:visible', false]])
  f.props.visible = false
  await nextTick()
  assert.equal(f.requests[0].signal.aborted, false)
  f.requests[0].onChunk('关闭后的答复')
  f.requests[0].onDone()
  f.requests[0].resolve({ conversationId: '42' })
  await sending
  assert.deepEqual(contents(f.state), ['问题', '关闭后的答复'])
  assert.equal(f.notifications.length, 1)
  assert.equal(f.notifications[0].message, '关闭后的答复')
  f.notifications[0].onClick()
  assert.equal(f.store.openConversationId, 42)
})

test('当前请求正常完成或未调用 onDone 时均收敛状态并更新会话 ID', async t => {
  const f = await fixture(t)
  for (const hasDone of [true, false]) {
    const sending = f.send('问题')
    const request = f.requests.at(-1)
    request.onChunk('答复')
    if (hasDone) request.onDone()
    request.resolve({ conversationId: '42' })
    await sending
    assert.equal(f.state.streaming.value, false)
    assert.equal(f.state.streamText.value, '')
    assert.equal(f.state.conversationId.value, 42)
  }
  assert.equal(f.requests[1].body.conversation_id, 42)
  assert.deepEqual(contents(f.state), ['问题', '答复', '问题', '答复'])
})

test('真实 SSE 在 reader 首字节超时后退出生成状态，允许再次发送', async t => {
  const timer = clock()
  const ready = deferred()
  const f = await fixture(t, { realSSE: true, globals: {
    ...timer,
    fetch: async (_url, { signal }) => {
      const transport = streamingResponse(signal)
      transport.readStarted.promise.then(ready.resolve)
      return transport.response
    },
  } })
  const sending = f.send('问题')
  await ready.promise
  timer.fire()
  await sending
  assert.equal(f.errors[0][1].name, 'TimeoutError')
  assert.equal(f.state.streaming.value, false)
  assert.equal(f.state.streamText.value, '')
  assert.deepEqual(contents(f.state), ['问题', 'AI 服务暂时不可用，请稍后重试。'])
  const retry = f.send('重试')
  assert.equal(f.state.streaming.value, true)
  f.state.abortStream()
  await retry
  assert.equal(f.errors.length, 1)
})

test('非用户触发的 AbortError 不再让 streaming 卡死', async t => {
  const f = await fixture(t)
  const sending = f.send('问题')
  f.requests[0].reject(new DOMException('Transport aborted', 'AbortError'))
  await sending
  assert.equal(f.state.streaming.value, false)
  assert.deepEqual(contents(f.state), ['问题', 'AI 服务暂时不可用，请稍后重试。'])
})

test('面板已打开时再次继续对话会切换到新的历史会话', async t => {
  const requested = []
  const f = await fixture(t, { detail: async (id) => {
    requested.push(id)
    return { messages: [{ id: id * 10, role: 'user', content: `历史${id}` }] }
  } })
  // fixture 初始 visible=true，模拟用户已经打开面板
  f.store.open(11)
  await flushOpen()
  assert.deepEqual(requested, [11])
  assert.equal(f.state.conversationId.value, 11)
  assert.deepEqual(contents(f.state), ['历史11'])

  // visible 仍为 true，只靠请求序号触发第二次切换
  f.store.open(22)
  await flushOpen()
  assert.deepEqual(requested, [11, 22])
  assert.equal(f.state.conversationId.value, 22)
  assert.deepEqual(contents(f.state), ['历史22'])
})

test('一轮问答结束后递增会话版本号，供对话记录页实时刷新', async t => {
  const f = await fixture(t)
  assert.equal(f.store.conversationsVersion, 0)
  const sending = f.send('问题')
  f.requests[0].onChunk('答复')
  f.requests[0].onDone()
  f.requests[0].resolve({ conversationId: '7' })
  await sending
  assert.equal(f.store.conversationsVersion, 1)
})
