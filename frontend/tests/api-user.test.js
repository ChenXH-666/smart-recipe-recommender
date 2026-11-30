import test from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate } from 'node:timers/promises'
import { createPinia, setActivePinia } from 'pinia'
import axios from 'axios'
import { memoryStorage, modules, setupComponent } from './helpers.js'

const token = 'header.payload.signature'
const user = { id: 7, role: 'admin', username: 'test-user' }

function rejectWith(status, data = { message: '拒绝访问' }) {
  return async config => {
    throw new axios.AxiosError('Request failed', 'ERR_BAD_REQUEST', config, null, { status, data, config })
  }
}

async function fixture({ active = true, initialized = true, storeFirst = false } = {}) {
  const pinia = active ? createPinia() : undefined
  setActivePinia(pinia)
  const storage = memoryStorage({ token, user: JSON.stringify(user) })
  const env = modules({ globals: { localStorage: storage } })
  let store
  if (initialized && storeFirst) store = (await env.load('stores/user.js')).useUserStore(pinia)
  const api = (await env.load('api/index.js')).default
  if (initialized && !storeFirst) store = (await env.load('stores/user.js')).useUserStore(pinia)
  return { ...env, api, store, storage, pinia }
}

for (const storeFirst of [false, true]) {
  test(`受保护接口 401 同时清除 Pinia 和缓存，无循环初始化问题（${storeFirst ? 'store' : 'api'} 先加载）`, async () => {
    const f = await fixture({ storeFirst })
    assert.equal(f.store.isLoggedIn, true)
    assert.equal(f.store.isAdmin, true)
    f.api.defaults.adapter = rejectWith(401)
    await assert.rejects(f.api.get('/users/profile'), error => error.response.status === 401)
    assert.equal(f.store.token, '')
    assert.equal(f.store.user, null)
    assert.equal(f.store.isLoggedIn, false)
    assert.equal(f.store.isAdmin, false)
    assert.equal(f.storage.getItem('token'), null)
    assert.equal(f.storage.getItem('user'), null)
    assert.deepEqual(f.redirects, ['/login'])
    assert.deepEqual(f.warnings, ['登录已过期，请重新登录'])
  })
}

for (const active of [false, true]) {
  test(`没有初始化 user store 时 401 也可安全清缓存和跳转（Pinia ${active ? '存在' : '不存在'}）`, async () => {
    const f = await fixture({ active, initialized: false })
    f.api.defaults.adapter = rejectWith(401)
    await assert.rejects(f.api.get('/auth/me'), error => error.response.status === 401)
    assert.equal(f.storage.getItem('token'), null)
    assert.equal(f.storage.getItem('user'), null)
    assert.deepEqual(f.redirects, ['/login'])
    if (active) assert.equal(f.pinia.state.value.user, undefined)
  })
}

for (const data of [{ message: '权限不足', detail: null }, { detail: '禁止执行' }, {}]) {
  test(`403 只提示错误，不退出登录：${JSON.stringify(data)}`, async () => {
    const f = await fixture()
    f.api.defaults.adapter = rejectWith(403, data)
    await assert.rejects(f.api.get('/admin/users'), error => error.response.status === 403)
    assert.equal(f.store.token, token)
    assert.equal(f.store.user.id, user.id)
    assert.equal(f.store.isLoggedIn, true)
    assert.equal(f.storage.getItem('token'), token)
    assert.equal(f.storage.getItem('user'), JSON.stringify(user))
    assert.deepEqual(f.redirects, [])
    assert.deepEqual(f.errors, [data.message || data.detail || '权限不足，无法执行此操作'])
  })
}

for (const endpoint of ['login', 'register']) {
  test(`${endpoint} 请求 401 不误清现有登录态`, async () => {
    const f = await fixture()
    f.api.defaults.adapter = rejectWith(401, { message: '凭据无效' })
    const request = endpoint === 'login' ? f.store.login('name', 'wrong-password') : f.store.register({ username: 'name' })
    await assert.rejects(request, error => error.response.status === 401)
    assert.equal(f.store.token, token)
    assert.equal(f.store.user.id, user.id)
    assert.equal(f.store.isLoggedIn, true)
    assert.equal(f.storage.getItem('token'), token)
    assert.equal(f.storage.getItem('user'), JSON.stringify(user))
    assert.deepEqual(f.redirects, [])
    assert.deepEqual(f.warnings, [])
    assert.deepEqual(f.errors, ['凭据无效'])
  })
}

test('成功登录后 store 和缓存仍同步，共享请求继续携带新 token', async () => {
  const f = await fixture()
  const nextToken = 'new.payload.signature'
  f.api.defaults.adapter = async config => ({ status: 200, config, data: { access_token: nextToken, user } })
  await f.store.login('name', 'password')
  assert.equal(f.store.token, nextToken)
  assert.equal(f.storage.getItem('token'), nextToken)
  assert.equal(f.store.isLoggedIn, true)
  f.api.defaults.adapter = async config => {
    assert.equal(config.headers.Authorization, `Bearer ${nextToken}`)
    return { status: 200, config, data: { ok: true } }
  }
  assert.deepEqual(await f.api.get('/users/profile'), { ok: true })
})

for (const status of [401, 403, 503]) {
  test(`启动校验 ${status} ${status === 401 ? '静默清理' : '保留'}登录态`, async t => {
    const f = await fixture()
    t.mock.method(axios, 'get', async () => { throw { response: { status } } })
    assert.equal(await f.store.validateSession(), false)
    assert.equal(f.store.token, status === 401 ? '' : token)
    assert.equal(f.store.isLoggedIn, status !== 401)
    assert.equal(f.storage.getItem('token'), status === 401 ? null : token)
    assert.equal(f.storage.getItem('user'), status === 401 ? null : JSON.stringify(user))
    assert.deepEqual(f.redirects, [])
    assert.deepEqual(f.warnings, [])
  })
}

test('MyRecipes 全部发送 mine=1 且无 status；状态筛选显式传值，切回全部移除 status', async t => {
  const f = await fixture()
  const requests = []
  const items = ['approved', 'pending', 'draft', 'rejected'].map((status, id) => ({ id, status }))
  f.api.defaults.adapter = async config => {
    requests.push(config)
    return { status: 200, config, data: { items, total: items.length } }
  }
  const component = await f.load('views/user/MyRecipes.vue')
  const { state } = setupComponent(t, component.default)
  await setImmediate()
  assert.equal(requests[0].url, '/recipes')
  assert.equal(requests[0].params.mine, 1)
  assert.equal(Object.hasOwn(requests[0].params, 'status'), false)
  assert.equal(new URL(f.api.getUri(requests[0]), 'http://test.invalid').searchParams.has('status'), false)
  assert.deepEqual(Array.from(state.items.value, item => item.status), ['approved', 'pending', 'draft', 'rejected'])
  for (const status of ['approved', 'pending', 'draft', 'rejected', '']) {
    state.page.value = 3
    state.setFilter(status)
    await setImmediate()
    const config = requests.at(-1)
    assert.equal(config.params.mine, 1)
    assert.equal(config.params.page, 1)
    assert.equal(config.params.page_size, 12)
    assert.equal(config.params.status, status || undefined)
    assert.equal(Object.hasOwn(config.params, 'status'), Boolean(status))
    assert.equal(new URL(f.api.getUri(config), 'http://test.invalid').searchParams.has('status'), Boolean(status))
  }
})
