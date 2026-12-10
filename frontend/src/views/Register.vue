<template>
  <div class="auth-page">
    <AuthBrandPanel class="auth-brand" />

    <main class="auth-main">
      <div class="auth-form">
        <header class="auth-head">
          <h2>创建账号</h2>
          <p>开启你的智能美食之旅</p>
        </header>

        <el-form :model="form" :rules="rules" ref="formRef" class="form" @submit.prevent>
          <el-form-item prop="username">
            <el-input
              v-model="form.username"
              placeholder="用户名"
              size="large"
              :prefix-icon="User"
              @keyup.enter="handleRegister"
            />
          </el-form-item>
          <el-form-item prop="nickname">
            <el-input
              v-model="form.nickname"
              placeholder="昵称（选填）"
              size="large"
              :prefix-icon="UserFilled"
              @keyup.enter="handleRegister"
            />
          </el-form-item>
          <el-form-item prop="email">
            <el-input
              v-model="form.email"
              placeholder="邮箱"
              size="large"
              :prefix-icon="Message"
              @keyup.enter="handleRegister"
            />
          </el-form-item>
          <el-form-item prop="password">
            <el-input
              v-model="form.password"
              type="password"
              placeholder="密码（至少8位，含字母和数字）"
              size="large"
              show-password
              :prefix-icon="Lock"
              @keyup.enter="handleRegister"
            />
          </el-form-item>
          <el-form-item>
            <el-button
              type="primary"
              size="large"
              class="submit-btn"
              :loading="loading"
              @click="handleRegister"
            >
              注 册
            </el-button>
          </el-form-item>
        </el-form>

        <div class="auth-foot">
          <span>已有账号？</span>
          <el-button link type="primary" @click="$router.push('/login')">立即登录</el-button>
        </div>
      </div>

      <p class="copyright">智能菜谱推荐系统 © {{ new Date().getFullYear() }}</p>
    </main>
  </div>
</template>

<script setup>
import { ref, reactive } from 'vue'
import { useRouter } from 'vue-router'
import { useUserStore } from '../stores/user'
import { User, UserFilled, Lock, Message } from '@element-plus/icons-vue'
import AuthBrandPanel from '../components/AuthBrandPanel.vue'

const router = useRouter()
const userStore = useUserStore()
const formRef = ref(null)
const loading = ref(false)
const form = reactive({ username: '', nickname: '', email: '', password: '' })
const validatePassword = (rule, value, callback) => {
  if (!value) {
    callback(new Error('请输入密码'))
  } else if (value.length < 8) {
    callback(new Error('密码长度至少 8 位'))
  } else if (!/[A-Za-z]/.test(value)) {
    callback(new Error('密码必须包含至少一个字母'))
  } else if (!/\d/.test(value)) {
    callback(new Error('密码必须包含至少一个数字'))
  } else {
    callback()
  }
}
const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  email: [
    { required: true, message: '请输入邮箱', trigger: 'blur' },
    { type: 'email', message: '邮箱格式不正确', trigger: 'blur' },
  ],
  password: [
    { required: true, validator: validatePassword, trigger: 'blur' },
  ],
}

async function handleRegister() {
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  loading.value = true
  try {
    await userStore.register(form)
    await userStore.login(form.username, form.password)
    router.push('/')
  } catch (err) {
    // 注册/登录失败：API 拦截器已显示 ElMessage.error，
    // 这里确保 loading 状态正确恢复
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.auth-page {
  min-height: 100vh;
  display: flex;
  background: #ffffff;
}

.auth-brand {
  flex: 0 0 46%;
}

.auth-main {
  flex: 1;
  min-width: 0;
  padding: 48px 40px 32px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
}

.auth-form {
  width: 100%;
  max-width: 380px;
}

.auth-head {
  margin-bottom: 28px;
}

.auth-head h2 {
  margin: 0 0 8px;
  font-size: 28px;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: 0.2px;
}

.auth-head p {
  margin: 0;
  font-size: 14px;
  color: #94a3b8;
  line-height: 1.6;
}

.form :deep(.el-form-item) {
  margin-bottom: 16px;
}

.form :deep(.el-input__wrapper) {
  padding: 6px 14px;
  border-radius: 12px;
  box-shadow: 0 0 0 1px #dfe7f2 inset;
}

.form :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px #b9cdf0 inset;
}

.form :deep(.el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.22) inset;
}

.submit-btn {
  width: 100%;
  height: 46px;
  font-size: 16px;
  border-radius: 12px;
  border: none;
  background: linear-gradient(135deg, #3b82f6 0%, #2563eb 100%);
  box-shadow: 0 8px 20px rgba(37, 99, 235, 0.28);
  transition: transform 0.2s ease, box-shadow 0.2s ease, filter 0.2s ease;
}

.submit-btn:hover {
  transform: translateY(-1px);
  box-shadow: 0 12px 26px rgba(37, 99, 235, 0.34);
  filter: brightness(1.04);
}

.auth-foot {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  font-size: 14px;
  color: #64748b;
}

.copyright {
  margin: 32px 0 0;
  font-size: 12px;
  color: #a8b3c4;
}

@media (max-width: 900px) {
  .auth-page {
    flex-direction: column;
  }
  .auth-brand {
    flex: none;
  }
  .auth-main {
    padding: 32px 24px 24px;
    justify-content: flex-start;
  }
  .auth-head h2 {
    font-size: 24px;
  }
  .copyright {
    margin-top: 24px;
  }
}
</style>
