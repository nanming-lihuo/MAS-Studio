<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import { EditorState } from "@codemirror/state";
import {
  EditorView,
  lineNumbers,
  highlightActiveLine,
  drawSelection,
  keymap,
} from "@codemirror/view";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { oneDark } from "@codemirror/theme-one-dark";
const props = defineProps<{
  modelValue: string;
  path?: string;
  readonly?: boolean;
}>();
const emit = defineEmits<{ (e: "update:modelValue", value: string): void }>();
const root = ref<HTMLElement>();
let editor: EditorView | undefined;
function mount() {
  editor?.destroy();
  if (!root.value) return;
  editor = new EditorView({
    parent: root.value,
    state: EditorState.create({
      doc: props.modelValue,
      extensions: [
        lineNumbers(),
        highlightActiveLine(),
        drawSelection(),
        oneDark,
        EditorView.lineWrapping,
        props.path?.endsWith(".py")
          ? python()
          : javascript({ typescript: true }),
        EditorState.readOnly.of(Boolean(props.readonly)),
        EditorView.updateListener.of((update) => {
          if (update.docChanged)
            emit("update:modelValue", update.state.doc.toString());
        }),
        EditorView.theme({
          "&": { height: "100%" },
          ".cm-scroller": {
            overflow: "auto",
            fontFamily: "Consolas, monospace",
            fontSize: "13px",
          },
        }),
      ],
    }),
  });
}
onMounted(mount);
onBeforeUnmount(() => editor?.destroy());
watch(() => [props.path, props.readonly], mount);
watch(
  () => props.modelValue,
  (value) => {
    if (editor && editor.state.doc.toString() !== value)
      editor.dispatch({
        changes: { from: 0, to: editor.state.doc.length, insert: value },
      });
  },
);
</script>
<template><div ref="root" class="code-editor"></div></template>
