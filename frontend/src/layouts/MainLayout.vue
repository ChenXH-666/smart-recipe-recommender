<template>
  <div class="main-layout">
    <!-- ===== 顶部导航栏 ===== -->
    <div class="layout-header">
      <div class="header-left" @click="$router.push('/')">
        <div class="logo">
          <el-icon :size="28" color="#fff"><DishDot /></el-icon>
          <span class="logo-text">智能菜谱推荐系统</span>
        </div>
      </div>
      <!-- 移动端：导航以横向滑动标签栏展示于下方独立一行，无需汉堡按钮 -->
      <div class="header-center">
        <el-menu
          mode="horizontal"
          :default-active="activeMenu"
          @select="handleMenu"
          :ellipsis="false"
          class="header-menu"
          background-color="transparent"
          text-color="#fff"
          active-text-color="#fff"
        >
          <el-menu-item index="/">首页</el-menu-item>
          <el-menu-item index="/recipes">菜谱浏览</el-menu-item>
          <el-menu-item index="/meal-plans">套餐广场</el-menu-item>
          <el-menu-item index="/cooking-notes">烹饪心得</el-menu-item>
        </el-menu>
      </div>
      <div class="header-right">
        <template v-if="userStore.isLoggedIn">
          <el-dropdown @command="handleCommand">
            <span class="user-info">
              <el-avatar :size="34" :src="userStore.user?.avatar_url || undefined" :icon="User" style="background:#409EFF" />
              <span class="user-name">{{ userStore.user?.nickname || userStore.user?.username }}</span>
              <el-icon><ArrowDown /></el-icon>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="profile">
                  <el-icon><User /></el-icon>个人中心
                </el-dropdown-item>
                <el-dropdown-item v-if="userStore.isAdmin" command="admin" divided>
                  <el-icon><Setting /></el-icon>后台管理
                </el-dropdown-item>
                <el-dropdown-item command="logout" divided>
                  <el-icon><SwitchButton /></el-icon>退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </template>
        <template v-else>
          <el-button type="primary" @click="$router.push('/login')">登录</el-button>
          <el-button type="primary" @click="$router.push('/register')">注册</el-button>
        </template>
      </div>
    </div>

    <!-- ===== 主体内容区 ===== -->
    <div class="layout-body">
      <div class="layout-main">
        <!-- 面包屑导航 -->
        <div class="breadcrumb-bar">
          <el-breadcrumb separator="/">
            <el-breadcrumb-item :to="{ path: '/' }">首页</el-breadcrumb-item>
            <el-breadcrumb-item
              v-for="(item, idx) in breadcrumbs"
              :key="idx"
              :to="item.path ? { path: item.path } : undefined"
            >
              {{ item.name }}
            </el-breadcrumb-item>
          </el-breadcrumb>
        </div>

        <!-- 页面内容（带淡入淡出过渡，:key 强制同级路由切换时重新渲染） -->
        <div class="page-content">
          <router-view v-slot="{ Component, route }">
            <component :is="Component" :key="route.path" />
          </router-view>
        </div>
      </div>
    </div>

    <!-- ===== 页脚 ===== -->
    <footer class="layout-footer">
      <span class="footer-brand">
        <el-icon :size="15"><DishDot /></el-icon>
        智能菜谱推荐系统
      </span>
      <span class="footer-sep">·</span>
      <span>基于 AI 大模型的个性化美食推荐平台</span>
      <span class="footer-sep">·</span>
      <span>© {{ year }}</span>
    </footer>

    <!-- ===== 菜谱合集悬浮入口 + AI 助手悬浮按钮（仅登录用户可见） ===== -->
    <div class="float-stack" v-if="userStore.isLoggedIn">
      <el-tooltip content="菜谱合集（一键生成套餐）" placement="left">
        <div class="cart-float" @click="cartVisible = true">
          <el-icon :size="24"><Collection /></el-icon>
          <span v-if="cart.count" class="cart-badge">{{ cart.count }}</span>
        </div>
      </el-tooltip>
      <el-tooltip content="待做清单" placement="left">
        <div class="todo-float" @click="todoVisible = true">
          <el-icon :size="24"><Timer /></el-icon>
          <span v-if="todo.count" class="cart-badge">{{ todo.count }}</span>
        </div>
      </el-tooltip>
      <el-tooltip content="AI 烹饪助手" placement="left">
        <div class="ai-float" @click="aiChatStore.open()">
          <el-icon :size="24"><ChatDotSquare /></el-icon>
        </div>
      </el-tooltip>
    </div>

    <!-- A：菜谱合集（收集菜谱 → 一键生成套餐） -->
    <el-dialog v-model="cartVisible" title="菜谱合集（一键生成套餐）" width="520px" align-center>
      <p v-if="!cart.count" class="cart-empty">
        还没有选菜。去菜谱列表点卡片右上角第一个图标收集，随后一键生成套餐。
      </p>
      <div v-else class="cart-list">
        <div v-for="it in cart.items" :key="it.id" class="cart-row">
          <span class="cart-title">{{ it.title }}</span>
          <el-button size="small" type="danger" plain circle @click="cart.remove(it.id)">
            <el-icon><Close /></el-icon>
          </el-button>
        </div>
      </div>
      <div class="cart-actions">
        <el-button @click="cart.clear()" :disabled="!cart.count">清空</el-button>
        <el-button type="primary" :disabled="!cart.count" @click="createPlanFromCart">
          <el-icon><Plus /></el-icon>一键生成套餐
        </el-button>
      </div>
    </el-dialog>

    <!-- B：待做清单（暂存近期想做的菜） -->
    <el-dialog v-model="todoVisible" title="待做清单" width="520px" align-center>
      <p v-if="!todo.count" class="cart-empty">
        还没有待做的菜。在菜谱卡片上点时钟图标，把下一顿/近期想做的菜先收进来。
      </p>
      <div v-else class="cart-list">
        <div v-for="it in todo.items" :key="it.id" class="cart-row">
          <span class="cart-title">{{ it.title }}</span>
          <el-button size="small" type="danger" plain circle @click="todo.remove(it.id)">
            <el-icon><Close /></el-icon>
          </el-button>
        </div>
      </div>
      <div class="cart-actions">
        <el-button @click="todo.clear()" :disabled="!todo.count">清空</el-button>
        <el-button type="primary" plain @click="router.push('/user/todo'); todoVisible = false">查看全部</el-button>
      </div>
    </el-dialog>

    <!-- AI 对话侧边栏（Drawer 形式） -->
    <AiChatDialog :visible="aiChatStore.visible" @update:visible="(v) => { if (!v) aiChatStore.close() }" />
  </div>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useUserStore } from '../stores/user'
import { useAiChatStore } from '../stores/aiChat'
import { useRecipeCartStore } from '../stores/recipeCart'
import { useTodoListStore } from '../stores/todoList'
import { ElMessage } from 'element-plus'
import AiChatDialog from '../components/AiChatDialog.vue'
import { User } from '@element-plus/icons-vue'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const aiChatStore = useAiChatStore()
const cart = useRecipeCartStore()
const todo = useTodoListStore()
const cartVisible = ref(false)
const todoVisible = ref(false)
const year = new Date().getFullYear()

// 一键生成套餐：跳转到套餐创建页预填（不立即清合集，成功提交套餐后再清）
function createPlanFromCart() {
  if (!cart.count) return
  const ids = cart.items.map((i) => i.id).join(',')
  cartVisible.value = false
  router.push(`/meal-plans/create?recipe_ids=${ids}`)
}

console.log('[MainLayout] loaded with :key fix, route.path =', route.path)

// 路由切换时清除残留的 ElMessage 通知
// 原因：MainLayout 的 :key="route.path" 会强制同级路由切换时重新渲染组件，
// 这会打断 ElMessage 的自动关闭计时器，导致 toast 跨页面残留
watch(
  () => route.path,
  () => {
    ElMessage.closeAll()
  }
)

// 导航栏高亮：根据当前路径匹配导航菜单项。
// 后台管理与个人中心不属于顶部四个主导航，返回空串以免误高亮「菜谱浏览/首页」
const activeMenu = computed(() => {
  const p = route.path
  if (p.startsWith('/admin')) return ''
  if (p.startsWith('/user')) return ''
  if (p.startsWith('/recipes')) return '/recipes'
  if (p.startsWith('/meal-plans')) return '/meal-plans'
  if (p.startsWith('/cooking-notes') || p.startsWith('/notes')) return '/cooking-notes'
  return '/'
})

// 面包屑：根据路径映射中文名称。
// 后台管理子页面返回两级（后台管理 → 具体管理），且「后台管理」可点击返回仪表盘。
// 其余路径保持单级，无跳转链接。
const breadcrumbs = computed(() => {
  const p = route.path
  if (p === '/' || p === '') return []
  const adminPages = {
    'admin/recipe-audit': '菜谱审核',
    'admin/meal-plan-audit': '套餐审核',
    'admin/ingredient-audit': '食材审核',
    'admin/users': '用户管理',
    'admin/tags': '标签管理',
    'admin/ingredients': '食材管理',
  }
  const key = p.slice(1)
  // 后台管理子页面：返回「后台管理 → 具体管理」两级
  if (adminPages[key]) {
    return [
      { name: '后台管理', path: '/admin' },
      { name: adminPages[key] },
    ]
  }
  // 个人中心子页面：返回「个人中心 → 具体页面」两级，个人中心可点击回资料页
  const userPages = {
    'user/profile': '个人主页',
    'user/todo': '待做清单',
    'user/favorites': '我的收藏',
    'user/history': '浏览历史',
    'user/conversations': 'AI对话记录',
    'user/preferences': '偏好设置',
    'user/my-recipes': '我的菜谱',
    'user/my-meal-plans': '我的套餐',
  }
  if (userPages[key]) {
    return [
      { name: '个人中心', path: '/user/profile' },
      { name: userPages[key] },
    ]
  }
  const map = {
    admin: { name: '后台管理' },
    'for-you': { name: '为你推荐' },
    'hot-recipes': { name: '热门菜谱' },
    recipes: { name: '菜谱浏览' },
    'recipes/create': { name: '创建菜谱' },
    'ingredients/create': { name: '创建食材' },
    'meal-plans': { name: '套餐广场' },
    'meal-plans/create': { name: '创建套餐' },
    'cooking-notes': { name: '烹饪心得' },
  }
  if (map[key]) return [map[key]]
  // 菜谱编辑页：/recipes/:id/edit → 编辑菜谱
  if (route.params.id && key.endsWith('/edit')) return [{ name: '菜谱浏览' }, { name: '编辑菜谱' }]
  // 套餐编辑页：复用 /meal-plans/create，通过 ?id= 进入编辑态
  if (key === 'meal-plans/create' && route.query.id) return [{ name: '套餐广场' }, { name: '编辑套餐' }]
  if (route.params.id && key.startsWith('recipes/')) return [{ name: '菜谱浏览' }, { name: '菜谱详情' }]
  if (route.params.id && key.startsWith('meal-plans/')) return [{ name: '套餐广场' }, { name: '套餐详情' }]
  return []
})

function handleMenu(index) {
  router.push(index)
}

/**
 * 下拉菜单命令处理
 * - 大部分选项路径为 /user/{cmd}（profile, favorites, history, conversations）
 * - admin 特殊处理：直接跳转 /admin
 * - logout 特殊处理：调用 store logout 后跳转首页
 */
function handleCommand(cmd) {
  if (cmd === 'logout') {
    userStore.logout()
    router.push('/')
  } else if (cmd === 'admin') {
    router.push('/admin')
  } else {
    router.push(`/user/${cmd}`)
  }
}
</script>

<style scoped>
.main-layout {
  min-height: 100vh;
  background: transparent;
}

.layout-header {
  height: 60px;
  background: linear-gradient(92deg, #1e3a8a 0%, #1e40af 52%, #2563eb 100%);
  display: flex;
  align-items: center;
  padding: 0 24px;
  box-shadow: 0 1px 0 rgba(255, 255, 255, 0.08) inset,
    0 6px 20px rgba(15, 23, 42, 0.12);
  position: sticky;
  top: 0;
  z-index: 100;
}

.header-left {
  cursor: pointer;
}

.logo {
  display: flex;
  align-items: center;
  gap: 10px;
}

.logo-text {
  font-size: 18px;
  font-weight: 700;
  color: #fff;
  letter-spacing: 0.5px;
  white-space: nowrap;
  text-shadow: 0 1px 2px rgba(15, 23, 42, 0.18);
}

.header-center {
  flex: 1;
  display: flex;
  justify-content: center;
}

.header-menu {
  border-bottom: none !important;
  height: 60px;
}

.header-menu :deep(.el-menu-item) {
  height: 60px;
  line-height: 60px;
  font-size: 15px;
  margin: 0 6px;
  padding: 0 16px;
  color: rgba(255, 255, 255, 0.86);
  border-radius: 8px 8px 0 0;
  transition: background-color 0.2s ease, color 0.2s ease;
}

.header-menu :deep(.el-menu-item:hover) {
  background: rgba(255, 255, 255, 0.1) !important;
  color: #ffffff;
}

.header-menu :deep(.el-menu-item.is-active) {
  background: rgba(255, 255, 255, 0.14) !important;
  color: #ffffff;
  font-weight: 600;
  border-bottom: 2px solid #bfdbfe !important;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.header-right :deep(.el-button) {
  border-color: rgba(255, 255, 255, 0.55);
  background: rgba(255, 255, 255, 0.08);
  color: #fff;
  border-radius: 8px;
  box-shadow: none;
}

.header-right :deep(.el-button:hover) {
  background: rgba(255, 255, 255, 0.18);
  color: #fff;
  border-color: rgba(255, 255, 255, 0.9);
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.16);
}

.header-right :deep(.el-button + .el-button) {
  margin-left: 8px;
}

.user-info {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #fff;
  cursor: pointer;
  padding: 5px 10px 5px 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.06);
  transition: background-color 0.2s ease;
}

.user-info:hover {
  background: rgba(255, 255, 255, 0.16);
}

.user-info :deep(.el-avatar) {
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.45);
}

.user-name {
  font-size: 14px;
  font-weight: 500;
}

.layout-body {
  min-height: calc(100vh - 60px - 64px);
}

.layout-main {
  max-width: 1400px;
  margin: 0 auto;
  padding: 22px 24px 48px;
}

/* 页脚：内容不足一屏时给页面一个收口，避免底部悬空 */
.layout-footer {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 20px 24px 26px;
  font-size: 12.5px;
  color: #94a3b8;
}

.footer-brand {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #64748b;
  font-weight: 500;
}

.footer-sep {
  color: #cbd5e1;
}

.breadcrumb-bar {
  /* 面包屑是导航辅助，不该和内容卡片抢同一层视觉权重：
     去掉白底与边框，回归裸文字行，让页面顶部少堆一层卡片 */
  padding: 0 4px;
  margin-bottom: 14px;
}

.breadcrumb-bar :deep(.el-breadcrumb) {
  font-size: 13px;
  line-height: 1.6;
}

.breadcrumb-bar :deep(.el-breadcrumb__inner) {
  color: #64748b;
  font-weight: 400;
}

.breadcrumb-bar :deep(.el-breadcrumb__inner.is-link) {
  color: #64748b;
  font-weight: 500;
}

.breadcrumb-bar :deep(.el-breadcrumb__inner.is-link:hover) {
  color: #2563eb;
}

.breadcrumb-bar :deep(.el-breadcrumb__item:last-child .el-breadcrumb__inner) {
  color: #334155;
  font-weight: 500;
}

.breadcrumb-bar :deep(.el-breadcrumb__separator) {
  color: #cbd5e1;
  margin: 0 8px;
}

.page-content {
  min-height: 500px;
}

.float-stack {
  position: fixed;
  right: 30px;
  bottom: 40px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  z-index: 50;
}

.cart-float {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.96);
  color: #2563eb;
  border: 1.5px solid #c7d9f5;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  position: relative;
  backdrop-filter: blur(8px);
  box-shadow: 0 6px 18px rgba(37, 99, 235, 0.14);
  transition: transform 0.25s ease, background-color 0.25s ease,
    box-shadow 0.25s ease, border-color 0.25s ease;
}
.cart-float:hover {
  transform: translateY(-2px);
  background: #eff6ff;
  border-color: #93c5fd;
  box-shadow: 0 10px 24px rgba(37, 99, 235, 0.22);
}
.todo-float {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.96);
  color: #d97706;
  border: 1.5px solid #fde7be;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  position: relative;
  backdrop-filter: blur(8px);
  box-shadow: 0 6px 18px rgba(245, 158, 11, 0.14);
  transition: transform 0.25s ease, background-color 0.25s ease,
    box-shadow 0.25s ease, border-color 0.25s ease;
}
.todo-float:hover {
  transform: translateY(-2px);
  background: #fffbeb;
  border-color: #fcd34d;
  box-shadow: 0 10px 24px rgba(245, 158, 11, 0.2);
}
.cart-badge {
  position: absolute;
  top: -5px;
  right: -5px;
  min-width: 18px;
  height: 18px;
  padding: 0 4px;
  border-radius: 9px;
  background: #ef4444;
  color: #fff;
  font-size: 11px;
  line-height: 18px;
  text-align: center;
}

.cart-empty {
  color: #94a3b8;
  text-align: center;
  margin: 0;
  padding: 12px 0;
  line-height: 1.7;
}
.cart-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 14px;
}
.cart-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 50vh;
  overflow-y: auto;
}
.cart-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid #e8eef7;
  border-radius: 8px;
  background: #fbfcfe;
}
.cart-title {
  font-weight: 500;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-float {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: linear-gradient(140deg, #3b82f6 0%, #2563eb 45%, #1d4ed8 100%);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  border: 1px solid rgba(255, 255, 255, 0.18);
  box-shadow: 0 8px 22px rgba(37, 99, 235, 0.34);
  transition: transform 0.25s ease, box-shadow 0.25s ease;
  z-index: 50;
}

.ai-float:hover {
  transform: translateY(-3px);
  box-shadow: 0 12px 30px rgba(37, 99, 235, 0.44);
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

/* ===== 响应式断点：≤900px 时启用移动端导航布局 ===== */
@media (max-width: 900px) {
  .layout-header {
    padding: 0 12px;
    flex-wrap: wrap;
    height: auto;
    min-height: 60px;
  }

  .logo-text {
    font-size: 15px;
  }

  /* 移动端导航：四个入口做成一行、超出左右滑动的横向标签栏 */
  .header-center {
    order: 3;
    width: 100%;
    max-height: none;
    overflow-x: auto;
    overflow-y: hidden;
    flex: none;
    display: flex;
    align-items: center;
    justify-content: flex-start;
    -webkit-overflow-scrolling: touch;
    scrollbar-width: none;
  }

  .header-center::-webkit-scrollbar {
    display: none;
  }

  .header-menu {
    height: auto;
    display: flex;
    flex-direction: row;
    flex-wrap: nowrap;
    width: max-content;
  }

  .header-menu :deep(.el-menu-item) {
    height: 48px;
    line-height: 48px;
    flex-shrink: 0;
    white-space: nowrap;
  }

  .header-right {
    margin-left: auto;
  }

  .user-name {
    display: none;
  }

  .layout-main {
    padding: 12px;
    padding-bottom: 28px;
  }

  .breadcrumb-bar {
    padding: 0 2px;
    margin-bottom: 10px;
  }

  .float-stack {
    right: 16px;
    bottom: 24px;
    gap: 10px;
  }
  .cart-float,
  .todo-float,
  .ai-float {
    width: 48px;
    height: 48px;
  }
}
</style>