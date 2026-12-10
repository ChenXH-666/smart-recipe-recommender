<template>
  <div class="for-you-page">
    <div class="page-head">
      <h2>为你推荐</h2>
      <p>基于您的浏览历史和收藏偏好，为你精选的菜谱</p>
    </div>
    <div class="recipe-grid">
      <template v-if="loading">
        <SkeletonCard v-for="i in 8" :key="i" />
      </template>
      <template v-else>
        <RecipeCard v-for="item in items" :key="item.id" :recipe="item" />
        <EmptyState
          v-if="items.length === 0"
          :icon="DocumentDelete"
          text="暂无推荐，先去多浏览、收藏一些喜欢的菜谱吧～"
        />
      </template>
    </div>
  </div>
</template>

<script setup>
import { DocumentDelete } from '@element-plus/icons-vue'
import EmptyState from '../components/EmptyState.vue'
import { ref, onMounted } from 'vue'
import { recommendations } from '../api'
import RecipeCard from '../components/RecipeCard.vue'
import SkeletonCard from '../components/SkeletonCard.vue'

const loading = ref(false)
const items = ref([])

async function load() {
  loading.value = true
  try {
    const res = await recommendations.personalized({ limit: 20 })
    items.value = res.items || []
  } catch (e) {
    items.value = []
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.for-you-page {
  max-width: 1400px;
}
.page-head {
  margin-bottom: 24px;
}
.page-head h2 {
  margin: 0;
  font-size: 24px;
  color: #1e293b;
  font-weight: 700;
  letter-spacing: 0.2px;
}
.page-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: #64748b;
}
.recipe-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 18px;
  min-height: 300px;
}
</style>