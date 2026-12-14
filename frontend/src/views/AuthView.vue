<script setup>
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api } from "../api/client.js";
import { signIn } from "../stores/session.js";
import BrandMark from "../components/BrandMark.vue";

const props = defineProps({ register: Boolean });
const router = useRouter();
const username = ref("");
const password = ref("");
const error = ref("");
const busy = ref(false);
const title = computed(() => (props.register ? "创建账号" : "登录工作台"));
watch(
  () => props.register,
  () => {
    error.value = "";
    password.value = "";
  },
);

async function submit() {
  error.value = "";
  busy.value = true;
  const credentials = {
    username: username.value.trim(),
    password: password.value,
  };
  try {
    if (props.register) await api.register(credentials);
    signIn(await api.login(credentials));
    await router.replace({ name: "workbench" });
  } catch (failure) {
    error.value = failure.message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="auth-main">
    <BrandMark />
    <form class="auth-form" @submit.prevent="submit">
      <h1>{{ title }}</h1>
      <p>
        {{
          register
            ? "创建账号后开始分析图片和管理知识库。"
            : "访问你的图片、会话和知识库。"
        }}
      </p>
      <label for="username">用户名</label>
      <input
        id="username"
        v-model="username"
        autocomplete="username"
        required
        pattern="[A-Za-z][A-Za-z0-9_]{2,31}"
        maxlength="32"
        title="3–32 位字母、数字或下划线，以字母开头"
      />
      <label for="password">密码</label>
      <input
        id="password"
        v-model="password"
        type="password"
        required
        minlength="8"
        maxlength="72"
        :autocomplete="register ? 'new-password' : 'current-password'"
      />
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <el-button type="primary" native-type="submit" :loading="busy">{{
        title
      }}</el-button>
      <p class="auth-switch">
        {{ register ? "已有账号？" : "首次使用？" }}
        <router-link :to="{ name: register ? 'login' : 'register' }">
          {{ register ? "立即登录" : "创建账号" }}
        </router-link>
      </p>
    </form>
  </section>
</template>
