<template>
  <router-view />
</template>

<script setup>
import { onMounted } from 'vue'
import { useUserStore } from './stores/user'

const userStore = useUserStore()

onMounted(() => {
  // 启动时校验登录态：token 过期/无效则静默清除，避免"自动登录成官方小厨但一操作就过期"
  userStore.validateSession()
})
</script>

<!--
  根组件（App.vue）
  ================
  作为 Vue 应用的根组件，仅包含 <router-view /> 用于渲染当前路由对应的页面组件。
  真正的布局由 MainLayout.vue（前台/个人中心/后台管理）或独立页面（登录/注册）提供。

  全局样式（不使用 scoped，作用域为全局）：
  - Reset 样式：移除浏览器默认边距，统一盒模型
  - Element Plus 主题定制：通过 CSS 变量覆盖默认主题色为蓝色系（#2563eb）
  - 公共工具类：.text-primary / .mt-8 等快捷类名
  - 滚动条美化、页面过渡动画等全局视觉优化
-->
<style>
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html,
body,
#app {
  height: 100%;
}

body {
  font-family: 'Helvetica Neue', Helvetica, 'PingFang SC', 'Hiragino Sans GB',
    'Microsoft YaHei', Arial, sans-serif;
  /* 背景比卡片明显深一档，让白色卡片靠明度差"浮"起来，而不是只靠 1px 边框撑着 */
  background-color: #eaeff7;
  background-image: linear-gradient(180deg, #e4ebf6 0, #eaeff7 360px);
  background-repeat: no-repeat;
  color: #1e293b;
  font-size: 14px;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}

a {
  text-decoration: none;
  color: inherit;
}

h1, h2, h3, h4, h5, h6 {
  font-weight: 600;
  color: #1e293b;
}

::selection {
  background: rgba(37, 99, 235, 0.18);
  color: #1e293b;
}

/* ====== Element Plus 全局主题定制 ====== */
:root {
  --el-color-primary: #2563eb;
  --el-color-primary-light-3: #3b82f6;
  --el-color-primary-light-5: #60a5fa;
  --el-color-primary-light-7: #93c5fd;
  --el-color-primary-light-8: #bfdbfe;
  --el-color-primary-light-9: #eff6ff;
  --el-color-primary-dark-2: #1d4ed8;

  --el-color-success: #22c55e;
  --el-color-warning: #f59e0b;
  --el-color-danger: #ef4444;
  --el-color-info: #64748b;

  --el-border-color: #e2e8f0;
  --el-border-color-light: #eef2f7;
  --el-border-color-lighter: #f4f7fb;
  --el-border-radius-base: 8px;
  --el-border-radius-small: 6px;

  --el-font-size-base: 14px;
  --el-text-color-primary: #1e293b;
  --el-text-color-regular: #475569;
  --el-text-color-secondary: #94a3b8;
  --el-text-color-placeholder: #b8c4d4;

  --el-fill-color-blank: #ffffff;
  --el-fill-color-light: #f6f9fd;
  --el-fill-color-lighter: #f9fbfe;

  --el-bg-color-page: #eaeff7;
  --el-box-shadow-light: 0 8px 24px rgba(15, 23, 42, 0.08);
  --el-box-shadow: 0 16px 40px rgba(15, 23, 42, 0.12);

  --el-input-border-color: #dfe7f2;
  --el-input-hover-border-color: #b9cdf0;
  --el-input-focus-border-color: #2563eb;
  --el-input-bg-color: #ffffff;

  /* ====== 设计令牌：阴影 / 圆角 / 边框 ======
     各页面自建卡片统一引用这些变量，避免每个文件各写一套阴影导致层次不一致。 */
  --shadow-xs: 0 1px 2px rgba(15, 23, 42, 0.03), 0 6px 18px rgba(15, 23, 42, 0.035);
  --shadow-sm: 0 2px 4px rgba(15, 23, 42, 0.04), 0 10px 24px rgba(15, 23, 42, 0.05);
  --shadow-md: 0 4px 10px rgba(15, 23, 42, 0.05), 0 16px 36px rgba(15, 23, 42, 0.08);
  --shadow-hover: 0 12px 32px rgba(37, 99, 235, 0.12);

  --radius-sm: 8px;
  --radius-md: 12px;
  --radius-lg: 16px;

  --border-subtle: #e6ecf5;
  --border-strong: #d7e2f3;
}

/* el-card 全局默认样式调整 */
.el-card {
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background-color: #ffffff;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}

/* 多数页面使用 shadow="never" 声明无阴影，这里统一补一层极轻的卡片浮起感 */
.el-card.is-never-shadow,
.el-card.is-always-shadow {
  box-shadow: var(--shadow-xs);
}

.el-card.is-hover-shadow:hover {
  box-shadow: var(--shadow-hover);
  border-color: var(--border-strong);
}

.el-card__header {
  padding: 16px 22px;
  border-bottom: 1px solid #eef2f8;
  font-weight: 600;
  color: #1e293b;
}

.el-card__body {
  padding: 22px;
}

/* el-button 优化 */
.el-button {
  border-radius: 8px;
  font-weight: 500;
  transition: color 0.2s ease, background-color 0.2s ease,
    border-color 0.2s ease, box-shadow 0.2s ease;
}

.el-button--primary {
  --el-button-hover-bg-color: #1d4ed8;
  --el-button-hover-border-color: #1d4ed8;
  --el-button-active-bg-color: #1e40af;
  --el-button-active-border-color: #1e40af;
}

.el-button--primary:not(.is-plain):not(.is-text):not(.is-link) {
  box-shadow: 0 2px 6px rgba(37, 99, 235, 0.18);
}

.el-button--primary:not(.is-plain):not(.is-text):not(.is-link):hover {
  box-shadow: 0 6px 16px rgba(37, 99, 235, 0.24);
}

.el-button.is-text,
.el-button.is-link {
  box-shadow: none;
}

/* el-table 优化 */
.el-table {
  --el-table-border-color: #edf2f8;
  --el-table-header-bg-color: #f8fafd;
  --el-table-header-text-color: #475569;
  --el-table-text-color: #334155;
  --el-table-row-hover-bg-color: #f5f9ff;
  border-radius: 10px;
  font-size: 14px;
}

.el-table th.el-table__cell {
  background-color: #f8fafd !important;
  color: #475569;
  font-weight: 600;
  height: 46px;
}

.el-table td.el-table__cell {
  padding: 11px 0;
}

.el-table__inner-wrapper::before {
  background-color: #edf2f8;
}

/* el-input 优化 */
.el-input__wrapper {
  border-radius: 8px;
  transition: box-shadow 0.2s ease, background-color 0.2s ease;
}

.el-textarea__inner {
  border-radius: 8px;
  line-height: 1.65;
}

.el-select__wrapper {
  border-radius: 8px;
  transition: box-shadow 0.2s ease;
}

.el-input-number {
  border-radius: 8px;
}

/* 表单标签：弱化于正文，强化层级 */
.el-form-item__label {
  color: #475569;
  font-weight: 500;
}

/* el-select 优化 */
.el-select-dropdown__item {
  border-radius: 6px;
  margin: 2px 6px;
  padding: 0 12px;
}

.el-select-dropdown__item.selected {
  color: #2563eb;
  font-weight: 600;
  background-color: #eff6ff;
}

/* el-tag 全局 */
.el-tag {
  border-radius: 6px;
  padding: 0 9px;
  font-weight: 500;
}

/* el-pagination 对齐 */
.el-pagination.is-background .el-pager li {
  border-radius: 8px;
  border: 1px solid #e6ecf5;
  background-color: #ffffff;
  color: #475569;
  font-weight: 500;
  transition: all 0.2s ease;
}

.el-pagination.is-background .el-pager li:not(.is-active):hover {
  color: #2563eb;
  border-color: #bfdbfe;
  background-color: #eff6ff;
}

.el-pagination.is-background .el-pager li.is-active {
  background-color: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.25);
}

.el-pagination.is-background .btn-prev,
.el-pagination.is-background .btn-next {
  border-radius: 8px;
  border: 1px solid #e6ecf5;
  background-color: #ffffff;
}

/* el-tabs 主题色同步 */
.el-tabs__item {
  color: #64748b;
  font-weight: 500;
  transition: color 0.2s ease;
}

.el-tabs__item.is-active {
  color: #2563eb;
  font-weight: 600;
}

.el-tabs__active-bar {
  background-color: #2563eb;
  border-radius: 2px;
}

.el-tabs__item:hover {
  color: #2563eb;
}

.el-tabs__nav-wrap::after {
  background-color: #eef2f7;
  height: 1px;
}

/* el-dialog 优化 */
.el-dialog {
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.18);
  overflow: hidden;
}

.el-dialog__header {
  padding: 20px 24px 16px;
  border-bottom: 1px solid #eef2f8;
  margin-right: 0;
}

.el-dialog__title {
  font-size: 17px;
  font-weight: 600;
  color: #1e293b;
}

.el-dialog__body {
  padding: 22px 24px;
  color: #334155;
}

.el-dialog__footer {
  padding: 14px 24px 18px;
  border-top: 1px solid #eef2f8;
  background-color: #fbfcfe;
  text-align: right;
}

.el-dialog__headerbtn {
  top: 14px;
  right: 14px;
}

/* el-drawer 优化 */
.el-drawer__header {
  padding: 16px 20px;
  border-bottom: 1px solid #eef2f8;
  margin-bottom: 0;
  color: #1e293b;
  font-weight: 600;
}

.el-drawer__body {
  padding: 0;
}

/* 下拉菜单 / 浮层 */
.el-dropdown-menu {
  padding: 6px;
  border-radius: 10px;
}

.el-dropdown-menu__item {
  border-radius: 6px;
  padding: 8px 14px;
  color: #475569;
  transition: background-color 0.2s ease, color 0.2s ease;
}

.el-dropdown-menu__item:not(.is-disabled):focus,
.el-dropdown-menu__item:not(.is-disabled):hover {
  background-color: #eff6ff;
  color: #2563eb;
}

.el-popper.is-light {
  border-radius: 10px;
  border-color: #e6ecf5;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.12);
}

/* 全局提示与确认框 */
.el-message {
  border-radius: 10px;
  border-color: #e6ecf5;
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.12);
}

.el-message-box {
  border-radius: 14px;
  border: 1px solid #e6ecf5;
  padding: 22px 24px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.18);
}

.el-message-box__title {
  font-size: 17px;
  font-weight: 600;
  color: #1e293b;
}

.el-notification {
  border-radius: 12px;
  border-color: #e6ecf5;
  box-shadow: 0 16px 40px rgba(15, 23, 42, 0.14);
}

/* 提示条与空状态 */
.el-alert {
  border-radius: 10px;
}

.el-empty__description p {
  color: #94a3b8;
}

.el-checkbox__inner {
  border-radius: 4px;
}

/* 加载遮罩 */
.el-loading-mask {
  background-color: rgba(248, 250, 253, 0.78);
  border-radius: inherit;
}

.el-loading-spinner .path {
  stroke: #2563eb;
}

.el-loading-spinner .el-loading-text {
  color: #475569;
}

/* 滚动条美化 */
::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

::-webkit-scrollbar-track {
  background: transparent;
  border-radius: 4px;
}

::-webkit-scrollbar-thumb {
  background: #cbd5e1;
  border-radius: 8px;
  border: 2px solid transparent;
  background-clip: padding-box;
}

::-webkit-scrollbar-thumb:hover {
  background: #94a3b8;
  background-clip: padding-box;
}

/* 页面过渡 */
.page-fade-enter-active,
.page-fade-leave-active {
  transition: opacity 0.2s ease;
}

.page-fade-enter-from,
.page-fade-leave-to {
  opacity: 0;
}

/* ====== 封面占位图统一光感 ======
   无真实封面时，页面用 coverPlaceholderStyle() 生成纯色渐变。纯色块显得平，
   这里统一叠一层左上高光 + 底部压暗。三种占位标记类名分别来自卡片组件、
   详情页与个人中心列表，全局统一覆盖，避免逐个文件重复。 */
.image-placeholder,
.default-cover,
.cover-default {
  position: relative;
}

.image-placeholder::before,
.default-cover::before,
.cover-default::before {
  content: '';
  position: absolute;
  inset: 0;
  background:
    radial-gradient(120% 90% at 18% 0%, rgba(255, 255, 255, 0.3) 0%, rgba(255, 255, 255, 0) 62%),
    linear-gradient(180deg, rgba(15, 23, 42, 0) 52%, rgba(15, 23, 42, 0.2) 100%);
}

.image-placeholder > *,
.default-cover > *,
.cover-default > * {
  position: relative;
}

/* ====== 入场动画 ======
   列表/网格卡片挂载时轻微上浮淡入，避免数据到达瞬间"整屏硬切"。
   fill-mode 用 backwards 而非 both：动画结束后元素回到正常样式，
   否则关键帧的 transform 会一直压住 :hover 的上浮效果。 */
@keyframes fade-rise {
  from {
    opacity: 0;
    transform: translateY(14px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.fade-rise {
  animation: fade-rise 0.42s cubic-bezier(0.22, 1, 0.36, 1) backwards;
}

@media (prefers-reduced-motion: reduce) {
  .fade-rise {
    animation: none;
  }
}

/* 工具类 */
.text-primary { color: #2563eb; }
.text-success { color: #22c55e; }
.text-warning { color: #f59e0b; }
.text-danger { color: #ef4444; }
.text-muted { color: #94a3b8; }

.m-0 { margin: 0; }
.mt-8 { margin-top: 8px; }
.mt-16 { margin-top: 16px; }
.mb-8 { margin-bottom: 8px; }
.mb-16 { margin-bottom: 16px; }

/* ===================== 移动端适配（全局，级联覆盖 Element Plus 组件） ===================== */
@media (max-width: 767px) {
  html, body {
    /* 避免横向滚动条撑破窄屏布局 */
    overflow-x: hidden;
  }

  /* 弹窗：窄屏下改为近全屏，并让内容区可滚动，避免超出可视区 */
  .el-dialog {
    width: calc(100vw - 24px) !important;
    margin-top: 3vh !important;
    max-height: 94vh;
    display: flex;
    flex-direction: column;
    border-radius: 14px;
  }
  .el-dialog__body {
    overflow-y: auto;
    padding: 14px 16px;
  }
  .el-dialog__header {
    padding: 14px 16px 12px;
  }
  .el-dialog__footer {
    padding: 12px 16px 14px;
  }
  .el-dialog--center .el-dialog__footer {
    padding: 12px 16px 14px;
  }

  /* 确认弹窗（el-message-box）：窄屏下避免固定在 420px 导致右侧超出 */
  .el-message-box {
    width: calc(100vw - 32px) !important;
    max-width: 100%;
  }

  /* 抽屉：窄屏下全宽 */
  .el-drawer {
    width: 100% !important;
  }

  /* 表格：窄屏下允许横向滚动，防止撑破布局 */
  .el-table__body-wrapper {
    overflow-x: auto;
  }

  /* 内联表单：窄屏下每个表单项占满整行，自然换行 */
  .el-form--inline .el-form-item {
    margin-right: 0;
    width: 100%;
    display: block;
  }
  .el-form--inline .el-form-item__content {
    width: 100%;
  }

  /* 分页、底部操作区：窄屏下居中并允许换行 */
  .el-pagination {
    flex-wrap: wrap;
    justify-content: center;
    gap: 4px;
  }

  /* 创建/编辑页有吸底操作栏时，悬浮按钮组上移，避免遮挡发布/保存等主操作 */
  .main-layout:has(.footer-bar) .float-stack {
    bottom: 190px;
  }

  /* 输入控件字号 ≥16px：避免 iOS 聚焦时自动放大页面（影响体验） */
  input,
  textarea,
  select {
    font-size: 16px !important;
  }
}
</style>