<template>
  <div class="skeleton-rows" aria-hidden="true">
    <div v-for="i in rows" :key="i" class="sk-row">
      <span class="sk-cell sk-block"></span>
      <span class="sk-cell sk-block"></span>
      <span class="sk-cell sk-block"></span>
      <span class="sk-cell sk-block"></span>
    </div>
  </div>
</template>

<script setup>
/**
 * 表格骨架屏
 * ==========
 * 放进 el-table 的 #empty 插槽：加载期间数据为空，插槽内容即呈现为占位行，
 * 表格高度与真实数据一致，翻页/筛选时不再出现高度塌陷。
 */
defineProps({
  rows: { type: Number, default: 5 },
})
</script>

<style scoped>
@keyframes sk-shimmer-rows {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}

.sk-block {
  background: linear-gradient(90deg, #eef2f8 25%, #e2e8f3 37%, #eef2f8 63%);
  background-size: 200% 100%;
  animation: sk-shimmer-rows 1.4s ease-in-out infinite;
}

.skeleton-rows {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 8px 4px;
}

.sk-row {
  display: flex;
  align-items: center;
  gap: 16px;
}

.sk-cell {
  height: 14px;
  border-radius: 4px;
}

.sk-cell:nth-child(1) { width: 8%; }
.sk-cell:nth-child(2) { width: 26%; }
.sk-cell:nth-child(3) { width: 18%; }
.sk-cell:nth-child(4) { width: 12%; }
</style>
