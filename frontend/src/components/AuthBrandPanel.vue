<template>
  <aside class="brand-panel">
    <div class="brand-top">
      <div class="logo-mark">
        <el-icon :size="28"><DishDot /></el-icon>
      </div>
      <h1>智能菜谱推荐系统</h1>
      <p class="tagline">基于 AI 大模型的个性化美食推荐平台</p>
    </div>

    <ul class="feature-list">
      <li v-for="f in features" :key="f.title">
        <div class="f-icon">
          <el-icon :size="20"><component :is="f.icon" /></el-icon>
        </div>
        <div class="f-text">
          <strong>{{ f.title }}</strong>
          <span>{{ f.desc }}</span>
        </div>
      </li>
    </ul>

    <p class="brand-foot">让每一餐都有据可依</p>
  </aside>
</template>

<script setup>
/**
 * 登录/注册页左侧品牌栏
 * ======================
 * 两页共用同一套品牌区，避免样式各写一份导致改一处漏一处。
 */
import { Search, MagicStick, User, Collection } from '@element-plus/icons-vue'

const features = [
  { icon: Search, title: '智能菜谱搜索', desc: '按口味、预算、难度多维筛选' },
  { icon: MagicStick, title: 'AI 对话推荐', desc: '用自然语言描述想吃什么' },
  { icon: User, title: '个性化套餐搭配', desc: '依据浏览与收藏偏好生成' },
  { icon: Collection, title: '菜谱合集管理', desc: '收集想做的菜，一键生成套餐' },
]
</script>

<style scoped>
.brand-panel {
  position: relative;
  overflow: hidden;
  background: linear-gradient(155deg, #0b1f4b 0%, #1e3a8a 48%, #2563eb 100%);
  color: #ffffff;
  padding: 56px 48px 40px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 32px;
}

/* 两处柔光 + 极淡网格：给纯色渐变加一点纵深，不参与交互 */
.brand-panel::before {
  content: '';
  position: absolute;
  inset: 0;
  background:
    radial-gradient(circle at 12% 6%, rgba(255, 255, 255, 0.18) 0%, rgba(255, 255, 255, 0) 36%),
    radial-gradient(circle at 92% 96%, rgba(96, 165, 250, 0.32) 0%, rgba(96, 165, 250, 0) 48%);
  pointer-events: none;
}

.brand-panel::after {
  content: '';
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(rgba(255, 255, 255, 0.05) 1px, transparent 1px),
    linear-gradient(90deg, rgba(255, 255, 255, 0.05) 1px, transparent 1px);
  background-size: 44px 44px;
  mask-image: radial-gradient(circle at 30% 40%, rgba(0, 0, 0, 0.9), transparent 78%);
  pointer-events: none;
}

.brand-top,
.feature-list,
.brand-foot {
  position: relative;
  z-index: 1;
}

.logo-mark {
  width: 56px;
  height: 56px;
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.14);
  border: 1px solid rgba(255, 255, 255, 0.22);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 22px;
}

.brand-top h1 {
  margin: 0 0 10px;
  font-size: 30px;
  font-weight: 700;
  letter-spacing: 0.5px;
  line-height: 1.3;
}

.tagline {
  margin: 0;
  font-size: 15px;
  color: rgba(255, 255, 255, 0.78);
  line-height: 1.6;
}

.feature-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.feature-list li {
  display: flex;
  align-items: center;
  gap: 14px;
}

.f-icon {
  width: 40px;
  height: 40px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.12);
  border: 1px solid rgba(255, 255, 255, 0.16);
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.f-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.f-text strong {
  font-size: 15px;
  font-weight: 600;
}

.f-text span {
  font-size: 13px;
  color: rgba(255, 255, 255, 0.66);
}

.brand-foot {
  margin: 0;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.55);
}

@media (max-width: 900px) {
  .brand-panel {
    padding: 36px 24px 28px;
    gap: 24px;
  }
  .brand-top h1 {
    font-size: 24px;
  }
  .tagline {
    font-size: 14px;
  }
  .feature-list,
  .brand-foot {
    display: none;
  }
  .logo-mark {
    width: 48px;
    height: 48px;
    margin-bottom: 16px;
  }
}
</style>
