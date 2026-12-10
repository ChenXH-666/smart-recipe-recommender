import { readFileSync, existsSync, statSync } from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createContext, SourceTextModule, SyntheticModule } from 'node:vm'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as vue from 'vue'
import * as pinia from 'pinia'
import axios from 'axios'

const src = new URL('../src/', import.meta.url)

export function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

export function memoryStorage(initial = {}) {
  const entries = new Map(Object.entries(initial))
  return {
    getItem: key => entries.get(key) ?? null,
    setItem: (key, value) => entries.set(key, String(value)),
    removeItem: key => entries.delete(key),
  }
}

export function clock() {
  const timers = new Map()
  let id = 0
  return {
    timers,
    setTimeout(fn) { timers.set(++id, fn); return id },
    clearTimeout(id) { timers.delete(id) },
    fire() {
      for (const [id, fn] of [...timers]) { timers.delete(id); fn() }
    },
  }
}

// Execute real source modules; only replace browser/UI/network boundaries.
export function modules({ mocks = {}, globals = {} } = {}) {
  const notifications = [], warnings = [], errors = [], redirects = []
  const context = createContext({
    console: { ...console, error: (...args) => errors.push(args) },
    AbortController, AbortSignal, DOMException, TextDecoder, TextEncoder,
    setTimeout, clearTimeout,
    localStorage: memoryStorage({ token: 'header.payload.signature' }),
    window: { location: { href: '' }, addEventListener() {}, removeEventListener() {} },
    fetch: () => { throw new Error('Unexpected network request in test') },
    ...globals,
  })
  const replacements = {
    vue, pinia, axios: { default: axios },
    'element-plus': {
      ElMessage: { warning: value => warnings.push(value), error: value => errors.push(value), success() {} },
      ElNotification: value => notifications.push(value),
      ElMessageBox: { confirm: async () => true },
    },
    'router/index.js': { default: { push: value => redirects.push(value) } },
    'utils/markdown.js': { renderMarkdown: value => value, renderAiReply: value => value },
    ...mocks,
  }
  const cache = new Map()
  function resolve(specifier, parent = new URL('entry.js', src).href) {
    if (!specifier.startsWith('.') && !specifier.startsWith('@/') && !specifier.startsWith('file:')) return specifier
    const url = specifier.startsWith('@/') ? new URL(specifier.slice(2), src) : new URL(specifier, parent)
    const path = fileURLToPath(url)
    const fullPath = [path, `${path}.js`, `${path}/index.js`].find(candidate => existsSync(candidate) && statSync(candidate).isFile())
    return pathToFileURL(fullPath || path).href
  }
  function getModule(specifier, parent) {
    const key = resolve(specifier, parent)
    if (cache.has(key)) return cache.get(key)
    const relative = key.startsWith(src.href) ? decodeURIComponent(key.slice(src.href.length)) : key
    let module
    if (Object.hasOwn(replacements, relative)) {
      const exports = replacements[relative]
      module = new SyntheticModule(Object.keys(exports), function () {
        for (const [name, value] of Object.entries(exports)) this.setExport(name, value)
      }, { context, identifier: key })
    } else {
      if (!key.startsWith(src.href)) throw new Error(`Unmocked import: ${key}`)
      let code = readFileSync(fileURLToPath(key), 'utf8')
      if (key.endsWith('.vue')) {
        const { descriptor } = parse(code, { filename: fileURLToPath(key) })
        code = compileScript(descriptor, { id: 'regression-test' }).content
      }
      module = new SourceTextModule(code, {
        context, identifier: key,
        importModuleDynamically: async (specifier, parent) => evaluate(getModule(specifier, parent.identifier)),
      })
    }
    cache.set(key, module)
    return module
  }
  async function evaluate(module) {
    if (module.status === 'unlinked') await module.link((specifier, parent) => getModule(specifier, parent.identifier))
    if (module.status === 'linked') await module.evaluate()
    return module
  }
  return {
    context, notifications, warnings, errors, redirects,
    async load(path) { return (await evaluate(getModule(new URL(path, src).href))).namespace },
  }
}

export function setupComponent(t, component, initialProps = {}) {
  const props = vue.reactive(initialProps)
  const emitted = []
  const scope = vue.effectScope()
  const state = scope.run(() => component.setup(props, { expose() {}, emit: (...args) => emitted.push(args) }))
  t.after(() => scope.stop())
  return { state, props, emitted }
}

export function streamingResponse(signal) {
  let controller
  const readStarted = deferred()
  const stream = new ReadableStream({ start(value) { controller = value } })
  const reader = stream.getReader()
  const calls = { cancel: 0, release: 0 }
  const abort = () => controller.error(signal.reason)
  if (signal.aborted) abort()
  else signal.addEventListener('abort', abort, { once: true })
  return {
    controller, calls, readStarted,
    response: {
      ok: true,
      headers: new Headers({ 'X-Conversation-Id': '42' }),
      body: { getReader: () => ({
        read() { readStarted.resolve(); return reader.read() },
        cancel() { calls.cancel++; return reader.cancel() },
        releaseLock() { calls.release++; signal.removeEventListener('abort', abort); reader.releaseLock() },
      }) },
    },
  }
}
