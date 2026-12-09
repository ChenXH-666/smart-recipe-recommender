<template>
  <div class="meal-plan-list">
    <el-card class="header-card" shadow="never">
      <div class="page-header">
        <div class="header-info">
          <h1>套餐广场</h1>
          <p class="subtitle">精选用户分享的套餐方案，为你提供一餐/一日的完美搭配</p>
        </div>
        <el-button v-if="userStore.isLoggedIn" plain size="large" @click="$router.push('/user/my-meal-plans')">
          <el-icon><Calendar /></el-icon>
          我的套餐
        </el-button>
        <el-button v-if="userStore.isLoggedIn" type="primary" size="large" @click="$router.push('/meal-plans/create')">
          <el-icon><Plus /></el-icon>
          创建套餐
        </el-button>
      </div>
    </el-card>

    <div class="results-info" v-if="!loading">
      共 <strong>{{ total }}</strong> 个套餐方案
    </div>

    <div class="plan-grid" v-loading="loading" element-loading-text="加载中...">
      <el-card
        v-for="plan in items"
        :key="plan.id"
        shadow="never"
        class="plan-card"
        @click="$router.push(`/meal-plans/${plan.id}`)"
      >
        <!-- 有真实封面时渲染图片；默认生成封面/无图/加载失败统一按菜名生成渐变占位 -->
        <div
          class="card-cover"
          :class="{ 'default-cover': !hasRealCover(plan) }"
          :style="hasRealCover(plan) ? undefined : coverPlaceholderStyle(plan.title)"
        >
          <img
            v-if="hasRealCover(plan)"
            :src="plan.cover_image_url"
            :alt="plan.title"
            loading="lazy"
            @error="onCoverError(plan)"
          />
          <span v-else class="card-cover-title">{{ plan.title }}</span>
        </div>
        <div class="card-body">
          <h3 class="card-title">{{ plan.title }}</h3>
          <p class="card-desc" v-if="plan.description">{{ plan.description }}</p>
          <p class="card-desc card-desc-placeholder" v-else>暂无描述</p>
          <div class="card-meta">
            <span class="meta-item">
              <el-avatar :size="20" :src="plan.author_avatar_url || undefined" :icon="User" style="background:#2563eb" />
              {{ plan.author_nickname || '未知作者' }}
            </span>
            <span class="meta-item">
              <el-icon><View /></el-icon>
              {{ plan.view_count || 0 }}
            </span>
          </div>
        </div>
      </el-card>
      <div v-if="items.length === 0 && !loading" class="empty-state">
        <el-icon :size="64"><DocumentDelete /></el-icon>
        <p>暂无套餐方案</p>
      </div>
    </div>

    <div class="pagination" v-if="total > pageSize">
      <el-pagination
        background
        layout="total, prev, pager, next"
        :total="total"
        :page-size="pageSize"
        v-model:current-page="page"
        @current-change="load"
      />
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { User } from '@element-plus/icons-vue'
import { useUserStore } from '../stores/user'
import { mealPlans } from '../api'
import { coverPlaceholderStyle, isDefaultCoverUrl } from '../utils/coverPlaceholder'

const userStore = useUserStore()

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 12
const loading = ref(false)
const failedCoverIds = ref(new Set())

function hasRealCover(plan) {
  return !!plan.cover_image_url
    && !isDefaultCoverUrl(plan.cover_image_url)
    && !failedCoverIds.value.has(plan.id)
}

function onCoverError(plan) {
  failedCoverIds.value = new Set(failedCoverIds.value).add(plan.id)
}

async function load() {
  loading.value = true
  try {
    const res = await mealPlans.list({ page: page.value, page_size: pageSize })
    items.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    // 错误已由全局拦截器提示，保持 items 为空数组显示空状态
  } finally {
    loading.value = false
  }
}
onMounted(load)
</script>

<style scoped>
.meal-plan-list {
  max-width: 1400px;
}

.header-card {
  margin-bottom: 24px;
  border-radius: 14px;
  border: 1px solid #e6ecf5;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.header-info h1 {
  margin: 0 0 4px;
  font-size: 24px;
  color: #1e293b;
  font-weight: 700;
  letter-spacing: 0.2px;
}

.header-info .subtitle {
  margin: 0;
  color: #64748b;
  font-size: 13px;
}

.results-info {
  margin-bottom: 12px;
  font-size: 13px;
  color: #64748b;
}

.results-info strong {
  color: #2563eb;
  font-size: 16px;
  font-weight: 700;
}

.plan-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 18px;
  margin-bottom: 24px;
}

.plan-card {
  cursor: pointer;
  transition: transform 0.22s ease, box-shadow 0.22s ease, border-color 0.22s ease;
  border-radius: 14px;
  border: 1px solid #e6ecf5;
  overflow: hidden;
}

.plan-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 14px 32px rgba(37, 99, 235, 0.12);
  border-color: #c7d9f5;
}

.card-cover {
  width: 100%;
  height: 150px;
  overflow: hidden;
  background: #eef2f8;
  display: flex;
  align-items: center;
  justify-content: center;
}

.card-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  transition: transform 0.3s;
}

.card-cover.default-cover {
  padding: 0 24px;
  box-sizing: border-box;
}

.card-cover-title {
  color: #fff;
  font-size: 18px;
  font-weight: 600;
  line-height: 1.4;
  text-align: center;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.18);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.plan-card:hover .card-cover img {
  transform: scale(1.05);
}

.card-body {
  padding: 16px 18px 14px;
}

.card-title {
  font-size: 16px;
  font-weight: 600;
  color: #1e293b;
  margin: 0 0 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card-desc {
  font-size: 13px;
  color: #64748b;
  margin: 0 0 12px;
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 40px;
}

.card-desc-placeholder {
  color: #b6c2d4;
}

.card-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: #64748b;
  padding-top: 10px;
  border-top: 1px dashed #eef2f7;
}

.meta-item {
  display: flex;
  align-items: center;
  gap: 4px;
}

.empty-state {
  grid-column: 1 / -1;
  text-align: center;
  padding: 60px 20px;
  color: #94a3b8;
  background: #ffffff;
  border: 1px solid #e6ecf5;
  border-radius: 14px;
}

.empty-state p {
  margin-top: 12px;
  font-size: 14px;
}

.pagination {
  display: flex;
  justify-content: center;
  padding: 20px 0 8px;
}

@media (max-width: 767px) {
  .page-header {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
  }
  .page-header .el-button {
    width: 100%;
    margin-left: 0;
  }
}
</style>
