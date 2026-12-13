<script setup lang="ts">
import { onMounted, ref } from "vue";

import SendMailForm from "./SendMailForm.vue";
import { fetchSendMailPayload, sendMailLoadErrorMessage, type SendMailBootstrap, type SendMailPayload } from "./types";

const props = defineProps<{
  bootstrap: SendMailBootstrap;
}>();

const payload = ref<SendMailPayload | null>(null);
const loadError = ref("");

onMounted(async () => {
  try {
    payload.value = await fetchSendMailPayload(props.bootstrap.detailUrl, window.location.search);
  } catch {
    loadError.value = "Unable to load the send mail form right now.";
  }
});
</script>

<template>
  <div data-send-mail-page-vue-root>
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }}</div>
    <div v-else-if="payload === null" class="text-muted">Loading send mail form...</div>
    <template v-else>
      <div v-for="error in payload.loadErrors" :key="error.code" class="alert alert-danger" role="alert">
        {{ sendMailLoadErrorMessage(error) }}
      </div>
      <SendMailForm :bootstrap="bootstrap" :payload="payload" />
    </template>
  </div>
</template>
