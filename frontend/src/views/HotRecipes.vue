<template>
  <div class="hot-recipes-page">
    <div class="page-head">
      <h2>热门菜谱</h2>
      <p>按浏览量排序的最受欢迎菜谱</p>
    </div>
    <div class="recipe-grid">
      <template v-if="loading">
        <SkeletonCard v-for="i in 8" :key="i" />
      </template>
      <template v-else>
        <RecipeCard v-for="item in items" :key="item.id" :recipe="item" />
        <EmptyState v-if="items.length === 0" :icon="DocumentDelete" text="暂无菜谱" />
      </template>
    </div>
  </div>
</template>

<script setup>
import { DocumentDelete } from '@element-plus/icons-vue'
import EmptyState from '../components/EmptyState.vue'
import { ref, onMounted } from 'vue'
import { recipes } from '../api'
import RecipeCard from '../components/RecipeCard.vue'
import SkeletonCard from '../components/SkeletonCard.vue'

const loading = ref(false)
const items = ref([])

async function load() {
  loading.value = true
  try {
    const res = await recipes.hot({ page_size: 24 })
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
.hot-recipes-page {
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