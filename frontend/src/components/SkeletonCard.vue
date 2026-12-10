<template>
  <div class="skeleton-card" :class="'is-' + variant" aria-hidden="true">
    <div v-if="variant === 'recipe'" class="sk-cover sk-block"></div>
    <div v-if="variant === 'row'" class="sk-thumb sk-block"></div>

    <div class="sk-body">
      <div class="sk-line sk-title sk-block"></div>
      <div class="sk-line sk-desc sk-block"></div>
      <div v-if="variant === 'text'" class="sk-line sk-desc sk-desc-short sk-block"></div>

      <div v-if="variant === 'recipe'" class="sk-tags">
        <span class="sk-chip sk-block"></span>
        <span class="sk-chip sk-block"></span>
        <span class="sk-chip sk-block"></span>
      </div>

      <div class="sk-meta">
        <span class="sk-dot sk-block"></span>
        <span class="sk-dot sk-block"></span>
        <span class="sk-dot sk-block"></span>
      </div>
    </div>

    <div v-if="variant === 'row'" class="sk-actions">
      <span class="sk-btn sk-block"></span>
      <span class="sk-btn sk-block"></span>
    </div>
  </div>
</template>

<script setup>
/**
 * 骨架屏占位卡片
 * ==============
 * 数据加载期间按真实卡片尺寸占位，避免"先空白 → 数据到达 → 布局跳动"。
 * 作为各页面网格/列表容器的直接子元素使用，列宽与间距自动跟随宿主网格。
 *
 * variant：
 *   recipe —— 竖版菜谱卡（封面 + 标题 + 简介 + 标签 + 元信息）
 *   row    —— 横版条目（缩略图 + 文本 + 右侧操作）
 *   text   —— 纯文本卡（标题 + 段落 + 元信息），用于心得、对话记录
 */
defineProps({
  variant: { type: String, default: 'recipe' },
})
</script>

<style scoped>
@keyframes sk-shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}

.sk-block {
  background: linear-gradient(90deg, #eef2f8 25%, #e2e8f3 37%, #eef2f8 63%);
  background-size: 200% 100%;
  animation: sk-shimmer 1.4s ease-in-out infinite;
}

.skeleton-card {
  background: #ffffff;
  border: 1px solid #e6ecf5;
  border-radius: 12px;
  overflow: hidden;
}

.is-row {
  display: flex;
  align-items: center;
  gap: 18px;
  border-radius: 14px;
  padding: 14px 18px;
}

.is-text {
  border-radius: 14px;
  padding: 18px;
}

.sk-cover {
  height: 180px;
  border-radius: 0;
}

.sk-thumb {
  width: 132px;
  height: 88px;
  border-radius: 10px;
  flex-shrink: 0;
}

.sk-body {
  flex: 1;
  min-width: 0;
  padding: 18px 18px 16px;
}

.is-row .sk-body {
  padding: 0;
}

.is-text .sk-body {
  padding: 0;
}

.sk-line {
  border-radius: 6px;
}

.sk-title {
  height: 18px;
  width: 68%;
}

.sk-desc {
  height: 13px;
  width: 92%;
  margin-top: 12px;
}

.sk-desc-short {
  width: 56%;
}

.sk-tags {
  display: flex;
  gap: 6px;
  margin-top: 14px;
}

.sk-chip {
  height: 22px;
  border-radius: 4px;
}

.sk-chip:nth-child(1) { width: 48px; }
.sk-chip:nth-child(2) { width: 60px; }
.sk-chip:nth-child(3) { width: 40px; }

.sk-meta {
  display: flex;
  gap: 12px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px dashed #eef2f7;
}

.is-row .sk-meta,
.is-text .sk-meta {
  margin-top: 14px;
  padding-top: 0;
  border-top: none;
}

.sk-dot {
  height: 12px;
  border-radius: 4px;
}

.sk-dot:nth-child(1) { width: 52px; }
.sk-dot:nth-child(2) { width: 44px; }
.sk-dot:nth-child(3) { width: 36px; }

.sk-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex-shrink: 0;
}

.sk-btn {
  width: 64px;
  height: 26px;
  border-radius: 6px;
}
</style>
