<template>
  <div class="todo-page">
    <div class="todo-head">
      <div>
        <h2>待做清单</h2>
        <p>暂存下一顿 / 近期打算做的菜，收藏是长久想吃，这里是近期要做</p>
      </div>
      <el-button v-if="todo.count" type="danger" plain @click="todo.clear()">清空</el-button>
    </div>

    <div v-if="!todo.count" class="todo-empty">
      <el-icon :size="64"><Timer /></el-icon>
      <p>还没有待做的菜，去菜谱卡片上点时钟图标，把近期想做的先收进来</p>
    </div>

    <div v-else class="todo-grid">
      <div v-for="it in todo.items" :key="it.id" class="todo-card" @click="$router.push('/recipes/' + it.id)">
        <div
          class="todo-cover"
          :class="{ 'cover-default': !hasRealCover(it) }"
          :style="hasRealCover(it) ? undefined : coverPlaceholderStyle(it.title)"
        >
          <img v-if="hasRealCover(it)" :src="it.cover_image_url" :alt="it.title" @error="onCoverError(it)" />
          <span v-else class="cover-title">{{ it.title }}</span>
        </div>
        <div class="todo-info">
          <h3>{{ it.title }}</h3>
        </div>
        <el-button
          size="small"
          type="danger"
          plain
          circle
          class="remove-btn"
          @click.stop="todo.remove(it.id)"
        >
          <el-icon><Close /></el-icon>
        </el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useTodoListStore } from '../../stores/todoList'
import { coverPlaceholderStyle, isDefaultCoverUrl } from '../../utils/coverPlaceholder'

const todo = useTodoListStore()

// 旧默认封面图/加载失败时，统一用渐变 + 菜名占位
const failedCoverIds = ref(new Set())

function hasRealCover(it) {
  return !!it.cover_image_url
    && !isDefaultCoverUrl(it.cover_image_url)
    && !failedCoverIds.value.has(it.id)
}

function onCoverError(it) {
  failedCoverIds.value = new Set(failedCoverIds.value).add(it.id)
}
</script>

<style scoped>
.todo-page {
  max-width: 1100px;
  margin: 0 auto;
}
.todo-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 16px;
}
.todo-head h2 {
  margin: 0;
  font-size: 22px;
  color: #1e293b;
  font-weight: 700;
  letter-spacing: 0.2px;
}
.todo-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: #64748b;
}
.todo-empty {
  text-align: center;
  padding: 60px 20px;
  color: #94a3b8;
}
.todo-empty p {
  margin-top: 12px;
}
.todo-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 16px;
}
.todo-card {
  position: relative;
  background: #fff;
  border-radius: 14px;
  border: 1px solid #e6ecf5;
  overflow: hidden;
  cursor: pointer;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03), 0 6px 18px rgba(15, 23, 42, 0.04);
  transition: transform 0.22s ease, box-shadow 0.22s ease, border-color 0.22s ease;
}
.todo-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 14px 32px rgba(37, 99, 235, 0.12);
  border-color: #c7d9f5;
}
.todo-cover {
  width: 100%;
  height: 130px;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #eef2f8;
}
.todo-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.cover-default {
  padding: 0 14px;
  box-sizing: border-box;
}
.cover-title {
  color: #fff;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
  text-align: center;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.18);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.todo-info {
  padding: 12px 14px;
}
.todo-info h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #1e293b;
}
.remove-btn {
  position: absolute;
  top: 8px;
  right: 8px;
}
</style>