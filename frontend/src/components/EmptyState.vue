<template>
  <div class="empty-state">
    <div class="empty-icon">
      <el-icon :size="26"><component :is="icon" /></el-icon>
    </div>
    <p class="empty-text">{{ text }}</p>
    <div v-if="$slots.default" class="empty-action">
      <slot />
    </div>
  </div>
</template>

<script setup>
/**
 * 统一空状态
 * ==========
 * 各列表页此前各自写一套图标尺寸、配色与文案，视觉不统一。
 * 统一到这里：浅蓝图标块 + 一句话说明，可选操作区。
 */
defineProps({
  icon: { type: [Object, Function], required: true },
  text: { type: String, required: true },
})
</script>

<style scoped>
.empty-state {
  /* 放进网格容器时占满整行，避免被挤进某一列 */
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 56px 20px;
  background: #ffffff;
  border: 1px solid var(--border-subtle);
  border-radius: 14px;
}

.empty-icon {
  width: 56px;
  height: 56px;
  border-radius: 16px;
  background: #eff6ff;
  color: #2563eb;
  display: flex;
  align-items: center;
  justify-content: center;
}

.empty-text {
  margin: 16px 0 0;
  font-size: 14px;
  color: #64748b;
  line-height: 1.6;
}

.empty-action {
  margin-top: 18px;
}
</style>
