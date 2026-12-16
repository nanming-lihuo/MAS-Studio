<script setup lang="ts">
type TodoItem = {
  content: string;
  status: "pending" | "in_progress" | "completed";
};

defineProps<{ items: TodoItem[] }>();
</script>

<template>
  <ol class="run-todo-list">
    <li
      v-for="item in items"
      :key="item.content"
      :class="'todo-' + item.status"
    >
      <span class="todo-mark" aria-hidden="true"></span>
      <span>{{ item.content }}</span>
    </li>
  </ol>
</template>
