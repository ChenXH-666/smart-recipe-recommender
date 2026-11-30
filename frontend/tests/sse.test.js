import test from 'node:test'
import assert from 'node:assert/strict'
import { getEventListeners } from 'node:events'
import { setImmediate } from 'node:timers/promises'
import { clock, deferred, modules, streamingResponse } from './helpers.js'

async function fixture(stage = 'reader', options = {}) {
  const timer = clock()
  const external = new AbortController()
  const started = deferred()
  let transport
  const env = modules({ globals: {
    ...timer,
    fetch: async (_url, { signal }) => {
      if (stage === 'fetch') {
        return new Promise((_resolve, reject) => {
          const abort = () => reject(signal.reason)
          if (signal.aborted) abort()
          else signal.addEventListener('abort', abort, { once: true })
          started.resolve()
        })
      }
      transport = streamingResponse(signal)
      transport.readStarted.promise.then(started.resolve)
      return transport.response
    },
  } })
  const { streamSSE } = await env.load('utils/sse.js')
  const chunks = []
  const stages = []
  let done = 0
  const promise = streamSSE({ url: '/mock', body: {}, signal: external.signal,
    onChunk: value => chunks.push(value), onStage: value => stages.push(value),
    onDone: () => done++, ...options })
  await started.promise
  return {
    promise, timer, external, transport, chunks, stages, get done() { return done },
    assertClean() {
      assert.equal(timer.timers.size, 0)
      assert.equal(getEventListeners(external.signal, 'abort').length, 0)
      if (transport) assert.deepEqual(transport.calls, { cancel: 1, release: 1 })
    },
  }
}

for (const stage of ['fetch', 'reader']) {
  test(`首字节超时在 ${stage} 阶段统一返回 TimeoutError 并释放资源`, async () => {
    const f = await fixture(stage)
    const check = assert.rejects(f.promise, { name: 'TimeoutError', message: '连接超时，请检查网络后重试' })
    f.timer.fire()
    await check
    assert.equal(f.done, 0)
    f.assertClean()
  })

  test(`外部中断在 ${stage} 阶段保持 AbortError 并释放资源`, async () => {
    const f = await fixture(stage)
    const check = assert.rejects(f.promise, { name: 'AbortError' })
    f.external.abort()
    f.timer.fire()
    await check
    assert.equal(f.done, 0)
    f.assertClean()
  })
}

test('超时先发生，紧随的外部中断不掩盖 TimeoutError', async () => {
  const f = await fixture()
  const check = assert.rejects(f.promise, { name: 'TimeoutError' })
  f.timer.fire()
  f.external.abort()
  await check
  f.assertClean()
})

test('预先中断的 signal 不启动超时计时器', async () => {
  const external = new AbortController()
  external.abort()
  const timer = clock()
  const env = modules({ globals: { ...timer, fetch: async (_url, { signal }) => { throw signal.reason } } })
  const { streamSSE } = await env.load('utils/sse.js')
  await assert.rejects(streamSSE({ url: '/mock', signal: external.signal }), { name: 'AbortError' })
  assert.equal(timer.timers.size, 0)
  assert.equal(getEventListeners(external.signal, 'abort').length, 0)
})

test('空 chunk 不算首字节，仍可触发首字节超时', async () => {
  const f = await fixture()
  f.transport.controller.enqueue(new Uint8Array())
  await setImmediate()
  const check = assert.rejects(f.promise, { name: 'TimeoutError' })
  f.timer.fire()
  await check
  f.assertClean()
})

test('首字节含 keepalive 即取消计时器，长回复仍可继续并完成', async () => {
  const f = await fixture()
  f.transport.controller.enqueue(new TextEncoder().encode(': keepalive\n\n'))
  await setImmediate()
  assert.equal(f.timer.timers.size, 0)
  f.timer.fire()
  assert.equal(f.external.signal.aborted, false)
  f.transport.controller.enqueue(new TextEncoder().encode('data: "答复"\n\ndata: [DONE]\n\n'))
  assert.equal((await f.promise).conversationId, '42')
  assert.deepEqual(f.chunks, ['答复'])
  assert.equal(f.done, 1)
  f.assertClean()
})

test('首字节后外部中断仍有效，不触发 onDone', async () => {
  const f = await fixture()
  f.transport.controller.enqueue(new TextEncoder().encode('data: "部分回复"\n\n'))
  await setImmediate()
  const check = assert.rejects(f.promise, { name: 'AbortError' })
  f.external.abort()
  await check
  assert.deepEqual(f.chunks, ['部分回复'])
  assert.equal(f.done, 0)
  f.assertClean()
})

test('stage 阶段事件单独回调，不计入正文 chunk', async () => {
  const f = await fixture()
  const frames = [
    'data: {"type":"stage","stage":"retrieve","text":"正在召回相关菜谱…"}\n\n',
    'data: "正文"\n\n',
    'data: [DONE]\n\n',
  ]
  for (const frame of frames) {
    f.transport.controller.enqueue(new TextEncoder().encode(frame))
  }
  assert.equal((await f.promise).conversationId, '42')
  // 跨 VM 上下文的普通对象原型不同，逐字段断言避免 deepStrictEqual 误报
  assert.equal(f.stages.length, 1)
  assert.equal(f.stages[0].type, 'stage')
  assert.equal(f.stages[0].stage, 'retrieve')
  assert.equal(f.stages[0].text, '正在召回相关菜谱…')
  assert.deepEqual(f.chunks, ['正文'])
  assert.equal(f.done, 1)
  f.assertClean()
})

test('跨字节 UTF-8、JSON 换行、原始文本与 DONE 均按协议解析', async () => {
  const f = await fixture()
  const bytes = new TextEncoder().encode(': comment\n\ndata: "你好\\n菜谱"\n\ndata: plain\n\ndata: [DONE]\n\ndata: "ignored"\n')
  for (const byte of bytes) f.transport.controller.enqueue(new Uint8Array([byte]))
  assert.equal((await f.promise).conversationId, '42')
  assert.deepEqual(f.chunks, ['你好\n菜谱', 'plain'])
  assert.equal(f.done, 1)
  f.assertClean()
})

for (const content of ['', 'data: "已有内容"\n\n']) {
  test(`正常 EOF 缺少 DONE 保持成功兜底：${content ? '有内容' : '空流'}`, async () => {
    const f = await fixture()
    if (content) f.transport.controller.enqueue(new TextEncoder().encode(content))
    f.transport.controller.close()
    assert.equal((await f.promise).conversationId, '42')
    assert.deepEqual(f.chunks, content ? ['已有内容'] : [])
    assert.equal(f.done, 1)
    f.assertClean()
  })
}

test('onChunk 抛错仍清理 reader、timer 和外部监听器', async () => {
  const error = new Error('render failed')
  const f = await fixture('reader', { onChunk() { throw error } })
  const check = assert.rejects(f.promise, value => value === error)
  f.transport.controller.enqueue(new TextEncoder().encode('data: "text"\n'))
  await check
  assert.equal(f.done, 0)
  f.assertClean()
})

for (const response of [
  { status: 503, json: async () => ({ message: '服务繁忙' }), message: '服务繁忙' },
  { status: 502, json: async () => { throw new SyntaxError() }, message: '请求失败 (502)' },
]) {
  test(`HTTP ${response.status} 保留明确错误并清理资源`, async () => {
    const timer = clock()
    const external = new AbortController()
    const env = modules({ globals: { ...timer, fetch: async () => ({ ...response, ok: false, headers: new Headers() }) } })
    const { streamSSE } = await env.load('utils/sse.js')
    await assert.rejects(streamSSE({ url: '/mock', signal: external.signal }), { message: response.message })
    assert.equal(timer.timers.size, 0)
    assert.equal(getEventListeners(external.signal, 'abort').length, 0)
  })
}

test('网络失败不伪装为超时，且清理所有等待资源', async () => {
  const timer = clock()
  const external = new AbortController()
  const error = new TypeError('Failed to fetch')
  const env = modules({ globals: { ...timer, fetch: async () => { throw error } } })
  const { streamSSE } = await env.load('utils/sse.js')
  await assert.rejects(streamSSE({ url: '/mock', signal: external.signal }), value => value === error)
  assert.equal(timer.timers.size, 0)
  assert.equal(getEventListeners(external.signal, 'abort').length, 0)
})

test('connectTimeoutMs=0 禁用超时但不影响外部中断', async () => {
  const f = await fixture('reader', { connectTimeoutMs: 0 })
  assert.equal(f.timer.timers.size, 0)
  const check = assert.rejects(f.promise, { name: 'AbortError' })
  f.external.abort()
  await check
  f.assertClean()
})
