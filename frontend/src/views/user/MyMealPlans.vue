<template>
  <div class="my-meal-plans">
    <el-card class="head" shadow="never">
      <div class="head-row">
        <h2>我的套餐</h2>
        <el-button type="primary" @click="$router.push('/meal-plans/create')">
          <el-icon><Plus /></el-icon>新建套餐
        </el-button>
      </div>
      <div class="capsule-tabs">
        <span
          v-for="t in tabs" :key="t.value"
          class="capsule"
          :class="{ active: statusFilter === t.value }"
          @click="setFilter(t.value)"
        >{{ t.name }}</span>
      </div>
    </el-card>

    <div class="list">
      <template v-if="loading">
        <SkeletonCard v-for="i in 4" :key="i" variant="row" />
      </template>
      <template v-else>
      <div v-for="p in items" :key="p.id" class="row-card fade-rise" @click="$router.push(`/meal-plans/${p.id}`)">
        <div
          class="cover"
          :class="{ 'cover-default': !hasRealCover(p) }"
          :style="hasRealCover(p) ? undefined : coverPlaceholderStyle(p.title)"
        >
          <img v-if="hasRealCover(p)" :src="p.cover_image_url" :alt="p.title" @error="onCoverError(p)" />
          <span v-else class="cover-title">{{ p.title }}</span>
        </div>
        <div class="info">
          <div class="title-line">
            <span class="title">{{ p.title }}</span>
            <span class="status-pill" :class="'st-' + (p.status || '')">{{ statusMeta(p.status).label }}</span>
            <el-tag v-if="!p.is_public" size="small" type="info" effect="plain">仅自己</el-tag>
          </div>
          <p class="desc">{{ p.description || '暂无描述' }}</p>
          <p v-if="p.status === 'rejected' && p.review_comment" class="reject-reason">
            <el-icon><WarningFilled /></el-icon>驳回原因：{{ p.review_comment }}
          </p>
          <div class="meta">
            <span><el-icon><View /></el-icon>{{ p.view_count }}</span>
            <span><el-icon><Star /></el-icon>{{ p.favorite_count }}</span>
            <span><el-icon><Calendar /></el-icon>{{ formatDate(p.created_at) }}</span>
          </div>
        </div>
        <div class="actions" @click.stop>
          <el-button size="small" text type="primary" @click="$router.push(`/meal-plans/${p.id}`)">查看</el-button>
          <el-button size="small" text type="primary" @click="$router.push(`/meal-plans/create?id=${p.id}`)">继续编辑</el-button>
          <el-button size="small" text class="del-btn" @click="remove(p)">删除</el-button>
        </div>
      </div>
      <div v-if="!items.length" class="empty-box">
        <el-empty :description="emptyText" />
      </div>
      </template>
    </div>

    <div class="pagination" v-if="total > pageSize">
      <el-pagination background layout="prev, pager, next" :total="total" :page-size="pageSize"
        v-model:current-page="page" @current-change="load" />
    </div>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { mealPlans } from '../../api'
import { coverPlaceholderStyle, isDefaultCoverUrl } from '../../utils/coverPlaceholder'
import SkeletonCard from '../../components/SkeletonCard.vue'

const statusFilter = ref('')
const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 12
const loading = ref(false)

const emptyText = computed(() => {
  const map = { approved: '已上架', pending: '待审核', draft: '草稿', rejected: '已驳回' }
  return statusFilter.value ? `还没有${map[statusFilter.value] || ''}的套餐` : '还没有套餐'
})

const tabs = [
  { name: '全部', value: '' },
  { name: '已上架', value: 'approved' },
  { name: '待审核', value: 'pending' },
  { name: '草稿', value: 'draft' },
  { name: '已驳回', value: 'rejected' },
]
const statusMap = {
  approved: { label: '已上架' },
  pending: { label: '待审核' },
  draft: { label: '草稿' },
  rejected: { label: '已驳回' },
}
const failedCoverIds = ref(new Set())

function hasRealCover(p) {
  return !!p.cover_image_url
    && !isDefaultCoverUrl(p.cover_image_url)
    && !failedCoverIds.value.has(p.id)
}

function onCoverError(p) {
  failedCoverIds.value = new Set(failedCoverIds.value).add(p.id)
}

function statusMeta(s) { return statusMap[s] || { label: s || '未知' } }
function formatDate(d) { return d ? new Date(d).toLocaleDateString('zh-CN') : '' }

async function load() {
  loading.value = true
  try {
    const params = { mine: 1, page: page.value, page_size: pageSize }
    if (statusFilter.value) params.status = statusFilter.value
    const res = await mealPlans.list(params)
    items.value = res.items || []
    total.value = res.total || 0
  } catch (e) { console.error(e) }
  finally { loading.value = false }
}

function setFilter(v) {
  if (statusFilter.value === v) return
  statusFilter.value = v
  page.value = 1
  load()
}

async function remove(p) {
  const ok = await ElMessageBox.confirm(`确定删除套餐「${p.title}」吗？`, '提示', { type: 'warning' }).catch(() => false)
  if (!ok) return
  await mealPlans.remove(p.id)
  ElMessage.success('已删除')
  load()
}

load()
</script>

<style scoped>
.my-meal-plans { max-width: 1050px; margin: 0 auto; }
.head { border-radius: 14px; border: 1px solid #e6ecf5; margin-bottom: 24px; }
.head-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 14px; }
.head h2 { margin: 0; font-size: 24px; font-weight: 700; color: #1e293b; letter-spacing: 0.2px; }

.capsule-tabs { display: flex; flex-wrap: wrap; gap: 8px; }
.capsule {
  padding: 5px 18px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-size: 13px;
  cursor: pointer;
  transition: background-color 0.2s ease, color 0.2s ease, box-shadow 0.2s ease;
  user-select: none;
}
.capsule:hover { background: #eff6ff; color: #2563eb; }
.capsule.active {
  background: #2563eb;
  color: #fff;
  box-shadow: 0 2px 8px rgba(37, 99, 235, 0.24);
}

.list { display: flex; flex-direction: column; gap: 14px; }
.row-card {
  display: flex;
  gap: 18px;
  align-items: center;
  background: #fff;
  border: 1px solid #e6ecf5;
  border-radius: 14px;
  padding: 14px 18px;
  cursor: pointer;
  transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
  box-shadow: var(--shadow-xs);
}
.row-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 12px 28px rgba(37, 99, 235, 0.1);
  border-color: #c7d9f5;
}
.cover {
  width: 132px;
  height: 88px;
  border-radius: 10px;
  flex-shrink: 0;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #eef2f8;
}
.cover img { width: 100%; height: 100%; object-fit: cover; display: block; }
.cover-default { padding: 0 10px; box-sizing: border-box; }
.cover-title {
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.35;
  text-align: center;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.18);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.info { flex: 1; min-width: 0; }
.title-line { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.title { font-size: 16px; font-weight: 600; color: #1e293b; }

.status-pill { font-size: 12px; padding: 1px 10px; border-radius: 999px; line-height: 20px; }
.st-approved { background: #ecfdf5; color: #059669; }
.st-pending { background: #fef3c7; color: #d97706; }
.st-draft { background: #eff6ff; color: #2563eb; }
.st-rejected { background: #fee2e2; color: #dc2626; }

.desc {
  color: #64748b;
  font-size: 13px;
  margin: 6px 0 8px;
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 驳回原因（已驳回的套餐展示） */
.reject-reason {
  color: #dc2626;
  font-size: 12px;
  margin: 0 0 6px;
  display: flex;
  align-items: center;
  gap: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meta { display: flex; gap: 16px; color: #94a3b8; font-size: 12px; align-items: center; }
.meta .el-icon { margin-right: 2px; vertical-align: -2px; }

.actions { flex-shrink: 0; display: flex; align-items: center; gap: 2px; }
.actions .el-button { margin-left: 0; }
.del-btn { color: #c0c4cc; }
.del-btn:hover { color: #dc2626; background: #fef2f2; }

.pagination { display: flex; justify-content: center; padding: 16px 0; }
.empty-box { background: #fff; border: 1px solid #e6ecf5; border-radius: 14px; padding: 40px 20px; }

@media (max-width: 767px) {
  .head-row { flex-direction: column; align-items: stretch; gap: 10px; }
  .head-row .el-button { width: 100%; margin-left: 0; }
  .row-card { flex-wrap: wrap; gap: 12px; }
  .actions { flex-basis: 100%; justify-content: flex-end; flex-wrap: wrap; }
}
</style>