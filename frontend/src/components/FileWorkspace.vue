<script setup lang="ts">
import { ref, watch, computed, nextTick, onBeforeUnmount } from "vue";
import {
  FileText,
  Code2,
  X,
  Save,
  Eye,
  Search,
  FolderOpen,
  Copy,
  ChevronRight,
  ChevronDown,
  Folder,
} from "lucide-vue-next";
import { marked } from "marked";
import DOMPurify from "dompurify";
import katex from "katex";
import CodeEditor from "./CodeEditor.vue";
import { api, put, post } from "../api";
import type { FileEntry } from "../types";
import { readDraft, writeDraft, clearDraft } from "../drafts";
import ResizeHandle from "./ResizeHandle.vue";
import { panelSize } from "../panelSizes";
import { fileTree, flattenTree } from "../fileTree";
import { matchesFileScope } from "../fileScopes";
const fileListWidth = ref(panelSize("mas.files.width", 211, 150, 560));
const props = defineProps<{
  projectId: string;
  files: FileEntry[];
  openPath?: string;
  running?: boolean;
  parentVersion?: number;
  totalFiles?: number;
  truncated?: boolean;
  loadingHistory?: boolean;
  loadingMore?: boolean;
  searchCursor?: string;
}>();
const emit = defineEmits<{
  (e: "notice", message: string): void;
  (e: "changed"): void;
  (e: "dirty", value: boolean): void;
  (e: "open-parent"): void;
  (e: "load-more"): void;
}>();
const workingFileCount = computed(() => props.files.filter(({ path }) => path.startsWith("workspace/")).length);
const runFileCount = computed(() => props.files.filter(({ path }) => path.startsWith("runs/")).length);
const tabs = ref<any[]>([]),
  active = ref(""),
  filter = ref(""),
  preview = ref(true),
  panel = ref<HTMLElement>(),
  loading = ref(false);
const file = computed(() => tabs.value.find((t) => t.path === active.value));
const isImagePath = (path: string) => /\.(svg|png)$/i.test(path);
const svgZoom = ref(100);
const svgError = ref(false);
watch(active, (path) => {
  svgZoom.value = 100;
  svgError.value = false;
  if (isImagePath(path)) preview.value = true;
});
async function cleanupCache() {
  try {
    const result = await api<any>(`/projects/${props.projectId}/cleanup-preview`);
    if (!result.file_count) {
      emit("notice", result.skipped.length ? "无可清理缓存；部分目录含其他文件，已跳过。" : "没有可清理的字节码缓存。");
      return;
    }
    const examples = result.files.slice(0, 15).map((item: any) => item.path).join("\n");
    const remainder = result.file_count > 15 ? `\n……另有 ${result.file_count - 15} 个` : "";
    if (!confirm(`将清理 ${result.file_count} 个可重建字节码文件，约 ${result.bytes} 字节：\n${examples}${remainder}\n实验记录与交付文件不会清理。继续吗？`)) return;
    const receipt = await post<any>(`/projects/${props.projectId}/cleanup`, { token: result.token });
    emit("notice", `已清理 ${receipt.removed} 个缓存文件，释放 ${receipt.freed_bytes} 字节；失败 ${receipt.failures.length} 个。`);
    emit("changed");
  } catch (e: any) {
    emit("notice", e.message);
  }
}
async function cleanupTemporary() {
  try {
    const result = await api<any>(`/projects/${props.projectId}/temporary-cleanup-preview`);
    if (!result.directory_count) {
      emit("notice", result.skipped.length ? `没有可清理的遗留目录；${result.skipped.length} 项因引用或安全检查已跳过。` : "没有已登记的遗留临时目录。");
      return;
    }
    const paths = result.candidates.map((item: any) => item.path).join("\n");
    if (!confirm(`以下 ${result.directory_count} 个运行遗留临时目录已核对归属、引用和进程状态，共 ${result.file_count} 个文件、${result.bytes} 字节：\n${paths}\n确认清理？`)) return;
    const receipt = await post<any>(`/projects/${props.projectId}/temporary-cleanup`, { token: result.token });
    emit("notice", `已清理 ${receipt.removed_directories} 个遗留临时目录，释放 ${receipt.freed_bytes} 字节；失败 ${receipt.failures.length} 项。`);
    emit("changed");
  } catch (e: any) {
    emit("notice", e.message);
  }
}
watch(
  () =>
    tabs.value.map((t) => ({
      path: t.path,
      hash: t.hash,
      content: t.content,
      saved: t.saved,
      editable: t.editable,
    })),
  (values) => {
    for (const t of values) {
      const key = "file." + props.projectId + "." + t.path;
      if (t.content === t.saved) {
        if (readDraft(key)?.hash === t.hash) clearDraft(key);
      } else if (
        t.editable &&
        !writeDraft(key, { hash: t.hash, content: t.content })
      )
        emit("notice", "浏览器草稿空间不足，请及时保存文件。");
    }
  },
  { deep: true },
);
watch(
  () => tabs.value.some((t) => t.content !== t.saved),
  (value) => emit("dirty", value),
);
const category = ref(""),
  physical = ref(false),
  collapsed = ref(new Set<string>());
const remoteActive = computed(() => Boolean(
  props.truncated && props.searchCursor && category.value !== "workspace" && filter.value.trim().length >= 2,
));
const remoteKey = computed(() => [props.projectId, props.searchCursor, category.value, filter.value.trim()].join("\u0000"));
const remoteRows = ref<FileEntry[]>([]),
  remoteTotal = ref(0),
  remoteTruncated = ref(false),
  remoteLoading = ref(false),
  remoteError = ref(""),
  searchedKey = ref("");
let searchGeneration = 0;
let searchTimer: ReturnType<typeof setTimeout> | undefined;
watch([remoteActive, remoteKey], () => {
  searchGeneration++;
  if (searchTimer) clearTimeout(searchTimer);
  searchedKey.value = "";
  remoteError.value = "";
  remoteLoading.value = remoteActive.value;
  if (!remoteActive.value) return;
  const generation = searchGeneration;
  const key = remoteKey.value;
  searchTimer = setTimeout(async () => {
    try {
      const result = await api<{ items: FileEntry[]; total: number; truncated: boolean }>(
        "/projects/" + props.projectId + "/files/search?cursor=" + encodeURIComponent(props.searchCursor || "")
        + "&q=" + encodeURIComponent(filter.value.trim()) + "&category=" + encodeURIComponent(category.value),
      );
      if (generation !== searchGeneration || key !== remoteKey.value) return;
      remoteRows.value = result.items;
      remoteTotal.value = result.total;
      remoteTruncated.value = result.truncated;
      searchedKey.value = key;
    } catch (e: any) {
      if (generation !== searchGeneration) return;
      remoteError.value = e.message;
      if (String(e.message).includes("游标") || String(e.message).includes("快照已过期")) emit("changed");
    } finally {
      if (generation === searchGeneration) remoteLoading.value = false;
    }
  }, 250);
}, { immediate: true });
onBeforeUnmount(() => { emit("dirty", false); searchGeneration++; if (searchTimer) clearTimeout(searchTimer); });
const visible = computed(() =>
  remoteActive.value && searchedKey.value === remoteKey.value ? remoteRows.value : props.files.filter(
    (f) =>
      (f.path + " " + (f.display_path || ""))
        .toLowerCase()
        .includes(filter.value.toLowerCase()) &&
      matchesFileScope(f, category.value),
  ),
);
let initialScopeSelected = false;
watch(() => props.files, (items) => {
  if (!initialScopeSelected && items.length) {
    category.value = items.some((item) => item.path.startsWith("workspace/")) ? "workspace" : "";
    initialScopeSelected = true;
  }
}, { immediate: true });
const tree = computed(() => fileTree(visible.value, physical.value));
const rows = computed(() =>
  flattenTree(tree.value, collapsed.value, !!filter.value),
);
function collapseAll() {
  const all = new Set<string>();
  const walk = (nodes: any[]) =>
    nodes.forEach((n) => {
      if (!n.file) {
        all.add(n.id);
        walk(n.children);
      }
    });
  walk(tree.value);
  collapsed.value = all;
}
function toggle(id: string) {
  const next = new Set(collapsed.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  collapsed.value = next;
}
const knownFolders = new Set<string>();
watch(
  tree,
  (nodes) => {
    const next = new Set(collapsed.value);
    const walk = (items: any[], depth = 0) =>
      items.forEach((n) => {
        if (!n.file) {
          if (!knownFolders.has(n.id) && depth > 0) next.add(n.id);
          knownFolders.add(n.id);
          walk(n.children, depth + 1);
        }
      });
    walk(nodes);
    collapsed.value = next;
  },
  { immediate: true },
);
const overall = computed(
  () =>
    props.files.find((f) => f.report_type === "index") ||
    props.files.filter((f) => f.report_type === "overall").at(-1),
);
function tabName(path: string) {
  const f = visible.value.find((entry) => entry.path === path) || props.files.find((entry) => entry.path === path);
  if (f?.report_type === "stage") {
    const parts = f.display_path!.split("/");
    return parts.at(-2) + " · " + parts.at(-1);
  }
  if (f?.report_type === "overall")
    return f.display_path!.split("/").slice(-2).join(" · ");
  return path.split("/").at(-1);
}
const menu = ref<{ x: number; y: number; path: string } | null>(null);
function context(e: MouseEvent, path: string) {
  e.preventDefault();
  menu.value = {
    x: Math.min(e.clientX, window.innerWidth - 230),
    y: Math.min(e.clientY, window.innerHeight - 280),
    path,
  };
}
function dismissMenu() {
  menu.value = null;
}
window.addEventListener("click", dismissMenu);
window.addEventListener("blur", dismissMenu);
onBeforeUnmount(() => {
  window.removeEventListener("click", dismissMenu);
  window.removeEventListener("blur", dismissMenu);
});
function closeMany(others = false) {
  const targets = tabs.value.filter(
    (t) => !others || t.path !== menu.value?.path,
  );
  const dirty = targets.filter((t) => t.content !== t.saved);
  if (
    dirty.length &&
    !confirm(
      "以下文件有未保存修改，关闭后仍保留本机草稿：\n" +
        dirty.map((t) => t.path).join("\n") +
        "\n确认关闭？",
    )
  )
    return;
  const paths = new Set(targets.map((t) => t.path));
  tabs.value = tabs.value.filter((t) => !paths.has(t.path));
  if (paths.has(active.value)) active.value = tabs.value.at(-1)?.path || "";
  menu.value = null;
}
async function reveal(path: string) {
  try {
    await post("/projects/" + props.projectId + "/reveal", { path });
  } catch (e: any) {
    emit("notice", e.message);
  }
  menu.value = null;
}
async function copyPath(path: string, absolute = false) {
  try {
    let value = path;
    if (absolute) {
      const r = await api(
        "/projects/" +
          props.projectId +
          "/file-location?path=" +
          encodeURIComponent(path),
      );
      value = r.absolute_path;
    }
    await navigator.clipboard.writeText(value);
    emit("notice", "路径已复制");
  } catch (e: any) {
    emit("notice", e.message);
  }
  menu.value = null;
}
async function open(path: string) {
  const entry = visible.value.find((item) => item.path === path) || props.files.find((item) => item.path === path);
  if (entry && !matchesFileScope(entry, category.value)) category.value = entry.category || "";
  if (/\.png$/i.test(path) || (entry?.download && path.toLowerCase().endsWith(".svg"))) {
    if (!tabs.value.some((tab) => tab.path === path))
      tabs.value.push({ path, content: "", saved: "", editable: false,
        archive: !!entry?.download, raster: /\.png$/i.test(path) });
    active.value = path;
    preview.value = true;
    return;
  }
  if (entry?.download) {
    window.location.assign(`/api/projects/${props.projectId}/delivery-file?path=${encodeURIComponent(path)}`);
    return;
  }
  try {
    const old = tabs.value.find((t) => t.path === path);
    if (old) {
      active.value = path;
      return;
    }
    loading.value = true;
    const data = await api(
      `/projects/${props.projectId}/file?path=${encodeURIComponent(path)}`,
    );
    const cached = readDraft("file." + props.projectId + "." + path),
      saved = data.content;
    if (cached && cached.hash === data.hash && data.editable) {
      data.content = cached.content;
      emit("notice", "已恢复文件的本机未保存草稿。");
    } else if (cached && cached.hash !== data.hash)
      emit("notice", "存在旧文件草稿，但磁盘版本已变化，未自动覆盖。");
    tabs.value.push({
      ...data,
      saved,
      conflictDraft: cached && cached.hash !== data.hash ? cached : null,
    });
    active.value = path;
    preview.value = path.endsWith(".md") || path.toLowerCase().endsWith(".svg");
  } catch (e: any) {
    emit("notice", e.message);
  } finally {
    loading.value = false;
  }
}
watch(
  () => props.openPath,
  (p) => {
    if (p) open(p);
  },
  { immediate: true },
);
watch(
  () => props.projectId,
  () => {
    tabs.value = [];
    active.value = "";
  },
);
async function save() {
  try {
    const f = file.value;
    const result = await put(`/projects/${props.projectId}/file`, {
      path: f.path,
      content: f.content,
      hash: f.hash,
    });
    clearDraft("file." + props.projectId + "." + f.path);
    f.hash = result.hash;
    f.saved = f.content;
    emit(
      "notice",
      "已保存工作副本；旧验收仍绑定原快照，下次执行前需要重新确认。",
    );
    emit("changed");
  } catch (e: any) {
    emit("notice", e.message);
  }
}
function close(tab: any) {
  if (tab.content !== tab.saved && !confirm("该文件有未保存修改，关闭标签页？"))
    return;
  tabs.value = tabs.value.filter((t) => t !== tab);
  if (active.value === tab.path) active.value = tabs.value.at(-1)?.path || "";
}
function discardFile() {
  if (file.value && confirm("丢弃当前文件的未保存修改和本机草稿？")) {
    file.value.content = file.value.saved;
    clearDraft("file." + props.projectId + "." + file.value.path);
  }
}
function showOldDraft() {
  const f = file.value;
  if (!f?.conflictDraft) return;
  const path = f.path + "（本机旧草稿）";
  if (!tabs.value.find((t) => t.path === path))
    tabs.value.push({
      path,
      content: f.conflictDraft.content,
      saved: f.conflictDraft.content,
      editable: false,
    });
  active.value = path;
  preview.value = false;
}
async function asDocument() {
  if (!file.value) return;
  const name = prompt(
    "保存为项目规范的资料名称",
    file.value.path.split("/").at(-1),
  );
  if (!name) return;
  try {
    await post(`/projects/${props.projectId}/documents/text`, {
      name,
      text: file.value.content,
    });
    emit("notice", "已保存为新资料版本，原始产物保持只读。");
    emit("changed");
  } catch (e: any) {
    emit("notice", e.message);
  }
}
async function render() {
  if (!panel.value || !file.value || !preview.value) return;
  panel.value.dataset.ready = "false";
  let text = file.value.content;
  const maths: string[] = [];
  text = text
    .split(/(```[\s\S]*?```)/g)
    .map((part: string) =>
      part.startsWith("```")
        ? part
        : part.replace(
            /\$\$([\s\S]+?)\$\$|\$([^\n$]+?)\$/g,
            (_: string, block: string, inline: string) => {
              const id = maths.length;
              maths.push(
                katex.renderToString(block || inline, {
                  displayMode: Boolean(block),
                  throwOnError: false,
                  trust: false,
                }),
              );
              return `MASMATHPLACEHOLDER${id}END`;
            },
          ),
    )
    .join("");
  let html = String(marked.parse(text));
  html = html.replace(
    /MASMATHPLACEHOLDER(\d+)END/g,
    (_: string, id: string) => maths[Number(id)] || "",
  );
  panel.value.innerHTML = DOMPurify.sanitize(html);
  panel.value
    .querySelectorAll("pre code.language-mermaid")
    .forEach((code, i) => {
      const div = document.createElement("div");
      div.className = "mermaid";
      div.textContent = code.textContent;
      code.parentElement?.replaceWith(div);
    });
  if (panel.value.querySelector(".mermaid")) {
    try {
      const { default: mermaid } = await import("mermaid");
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        theme: "neutral",
      });
      await mermaid.run({
        nodes: Array.from(panel.value.querySelectorAll(".mermaid")),
      });
    } catch {
      emit("notice", "部分 Mermaid 图语法无效，可切换源码检查。");
    }
  }
  panel.value.querySelectorAll("a").forEach(
    (a) =>
      (a.onclick = (e) => {
        const href = a.getAttribute("href") || "";
        if (/^[a-z]+:|^\/\//i.test(href)) return;
        e.preventDefault();
        const parent = file.value.path.split("/").slice(0, -1).join("/");
        open(new URL(href, "http://project/" + parent + "/").pathname.slice(1));
      }),
  );
  panel.value.querySelectorAll("img").forEach((img) => {
    const src = img.getAttribute("src") || "";
    if (/^[a-z]+:|^\/\//i.test(src)) return;
    const parent = file.value.path.split("/").slice(0, -1).join("/");
    const path = new URL(src, "http://project/" + parent + "/").pathname.slice(
      1,
    );
    img.src = `/api/projects/${props.projectId}/asset?path=${encodeURIComponent(path)}`;
  });
  panel.value.dataset.ready = "true";
}
watch(
  () => [active.value, preview.value, file.value?.content],
  async () => {
    await nextTick();
    render();
  },
);
defineExpose({ open });
</script>
<template>
  <div
    class="files-workspace"
    :style="{ '--files-width': fileListWidth + 'px' }"
  >
    <aside class="files-list">
      <div class="search-field">
        <Search :size="15" /><input
          v-model="filter"
          placeholder="搜索项目文件"
        />
      </div>
      <div class="file-navigation-tools">
        <select v-model="category" aria-label="文件分类">
          <option value="workspace">当前工作区</option>
          <option value="">全部（含运行记录）</option>
          <option value="reports">报告中心</option>
          <option value="code">交付代码</option>
          <option value="documents">设计与文档</option>
          <option value="tests">测试与证据</option>
          <option value="history">执行历史</option></select
        ><label><input type="checkbox" v-model="physical" />原始目录</label>
      </div>
      <div class="file-navigation-tools">
        <button class="quiet small" v-if="overall" @click="open(overall.path)">
          打开总体报告</button
        ><button class="quiet small" @click="collapsed = new Set()">展开</button
        ><button class="quiet small" @click="collapseAll">折叠</button>
        <button class="quiet small" :disabled="running" @click="cleanupCache">清理缓存</button>
        <button class="quiet small" :disabled="running" @click="cleanupTemporary">检查遗留临时目录</button>
      </div>
      <div class="files-count">
        当前显示 {{ visible.length }} 项 · 已载入 {{ files.length }} / {{ totalFiles ?? files.length }} 项<br />
        工作区文件 {{ workingFileCount }} · 已载入运行记录 {{ runFileCount }}
        <small v-if="loadingHistory">首批运行记录正在后台载入，当前工作区可先使用。</small>
        <small v-if="truncated && !remoteActive">还有未载入的文件；输入至少两个字符可搜索完整目录。</small>
        <small v-if="remoteLoading">正在搜索完整目录…</small>
        <small v-else-if="remoteActive && searchedKey === remoteKey">
          全目录匹配 {{ remoteTotal }} 项{{ remoteTruncated ? '，仅显示前 200 项，请缩小关键词' : '' }}。
        </small>
        <small v-if="remoteError" role="alert">全目录搜索失败：{{ remoteError }}</small>
        <button v-if="truncated" class="quiet small" :disabled="loadingHistory || loadingMore" @click="emit('load-more')">
          {{ loadingMore ? '正在载入…' : '加载更多文件' }}
        </button>
      </div>
      <div v-if="parentVersion !== undefined" class="files-count">
        上一基线版本的过程文档和报告保存在 v{{ parentVersion }}。
        <button class="quiet small" @click="emit('open-parent')">查看 v{{ parentVersion }} 的文件</button>
      </div>
      <div role="tree" aria-label="项目文件目录">
        <button
          v-for="row in rows"
          :key="row.id"
          class="file-item tree-row"
          :class="{ active: active === row.file?.path }"
          :style="{ paddingLeft: 8 + row.depth * 13 + 'px' }"
          :title="row.file?.path || row.name"
          role="treeitem"
          :aria-level="row.depth + 1"
          :aria-expanded="row.file ? undefined : !collapsed.has(row.id)"
          @click="row.file ? open(row.file.path) : toggle(row.id)"
          @contextmenu="row.file && context($event, row.file.path)"
        >
          <template v-if="!row.file"
            ><ChevronRight
              v-if="collapsed.has(row.id)"
              :size="12" /><ChevronDown v-else :size="12" /><Folder
              :size="14" /></template
          ><FileText v-else-if="row.name.endsWith('.md')" :size="14" /><Code2
            v-else
            :size="14"
          />
          <span
            ><strong>{{ row.name }}</strong
            ><small v-if="!row.file">{{ row.count }} 个文件</small></span
          >
        </button>
      </div>
      <p v-if="!visible.length" class="empty-small">
        文档和代码会随实际执行出现在这里。
      </p>
    </aside>
    <ResizeHandle
      v-model="fileListWidth"
      :min="150"
      :max="560"
      label="调整文件列表宽度"
      storage-key="mas.files.width"
    />
    <section class="document-area">
      <div v-if="tabs.length" class="document-tabs">
        <button
          v-for="tab in tabs"
          :key="tab.path"
          :class="{ active: active === tab.path }"
          :title="tab.path"
          @contextmenu="context($event, tab.path)"
          @click="active = tab.path"
        >
          <FileText :size="14" /><span class="document-tab-label">{{
            tabName(tab.path)
          }}</span
          ><i v-if="tab.content !== tab.saved" class="unsaved-dot"></i
          ><X :size="13" @click.stop="close(tab)" />
        </button>
      </div>
      <template v-if="file"
        ><div class="document-toolbar">
          <span
            >{{ file.editable ? "工作副本" : "版本化只读产物"
            }}<small>{{ file.path }}</small></span
          >
          <div class="button-row">
            <button
              v-if="file.editable && file.content !== file.saved"
              class="quiet small"
              @click="discardFile"
            >
              丢弃修改
            </button>
            <button
              v-if="file.conflictDraft"
              class="quiet small"
              @click="showOldDraft"
            >
              查看旧稿
            </button>
            <a
              v-if="file.archive || file.raster"
              class="quiet small"
              :href="file.archive
                ? `/api/projects/${projectId}/delivery-file?path=${encodeURIComponent(file.path)}`
                : `/api/projects/${projectId}/asset?path=${encodeURIComponent(file.path)}`"
              :download="file.path.split('/').at(-1)"
            >下载原文件</a>
            <button v-if="!file.archive && !file.raster" class="quiet small" @click="preview = !preview">
              <Eye :size="14" />{{ preview ? "源码" : "预览" }}</button
            ><button
              class="quiet small"
              :disabled="running || file.raster || file.archive"
              @click="asDocument"
            >
              <Copy :size="14" />存为资料</button
            ><button
              class="primary small"
              :disabled="
                running || !file.editable || file.content === file.saved
              "
              @click="save"
            >
              <Save :size="14" />保存
            </button>
          </div>
        </div>
        <div v-if="preview && isImagePath(file.path)" class="svg-preview">
          <div class="svg-controls">
            <button class="quiet small" :disabled="svgZoom <= 25" @click="svgZoom = Math.max(25, svgZoom - 25)">缩小</button>
            <span>{{ svgZoom }}%</span>
            <button class="quiet small" :disabled="svgZoom >= 300" @click="svgZoom = Math.min(300, svgZoom + 25)">放大</button>
            <button class="quiet small" :disabled="svgZoom === 100" @click="svgZoom = 100">适应宽度</button>
          </div>
          <p v-if="svgError" role="alert">图片加载失败。请检查文件是否仍存在，或下载原文件查看。</p>
          <div v-else class="svg-canvas" :style="{ width: `${svgZoom}%` }">
          <img
            :key="file.path"
            :src="file.archive
              ? `/api/projects/${projectId}/delivery-file?path=${encodeURIComponent(file.path)}&preview=true`
              : `/api/projects/${projectId}/asset?path=${encodeURIComponent(file.path)}`"
            :alt="`${file.raster ? 'PNG' : 'SVG'} 预览：${file.path}`"
            @load="svgError = false"
            @error="svgError = true"
          />
          </div>
        </div>
        <article
          v-else-if="preview && file.path.endsWith('.md')"
          ref="panel"
          class="markdown-body"
        ></article>
        <CodeEditor
          v-else
          v-model="file.content"
          :path="file.path"
          :readonly="running || !file.editable"
        />
      </template>
      <div v-else class="document-empty">
        <div class="empty-illustration"><FolderOpen :size="40" /></div>
        <h3>{{ loading ? "正在读取文件" : "每一份产物，都有来处" }}</h3>
        <p>从左侧选择文档或代码，查看内容、编辑工作副本，追溯每次执行。</p>
      </div>
    </section>
    <Teleport to="body"
      ><div
        v-if="menu"
        class="file-context-menu"
        role="menu"
        :style="{ left: menu.x + 'px', top: menu.y + 'px' }"
        @click.stop
        @keydown.esc="menu = null"
      >
        <button
          role="menuitem"
          @click="
            open(menu.path);
            menu = null;
          "
        >
          打开文件
        </button>
        <button role="menuitem" @click="reveal(menu.path)">
          打开文件所在位置
        </button>
        <button role="menuitem" @click="copyPath(menu.path)">
          复制项目相对路径
        </button>
        <button role="menuitem" @click="copyPath(menu.path, true)">
          复制本地完整路径
        </button>
        <hr />
        <button
          role="menuitem"
          :disabled="!tabs.some((t) => t.path === menu?.path)"
          @click="
            close(tabs.find((t) => t.path === menu?.path));
            menu = null;
          "
        >
          关闭当前选项卡
        </button>
        <button
          role="menuitem"
          :disabled="!tabs.some((t) => t.path === menu?.path)"
          @click="closeMany(true)"
        >
          关闭其他选项卡
        </button>
        <button
          role="menuitem"
          :disabled="!tabs.length"
          @click="closeMany(false)"
        >
          关闭所有选项卡
        </button>
      </div></Teleport
    >
  </div>
</template>

<style scoped>
.svg-preview {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 20px;
  background: white;
}
.svg-controls { display: flex; align-items: center; justify-content: center; gap: 8px; margin-bottom: 16px; }
.svg-canvas { min-width: 0; margin: 0 auto; }
.svg-preview img {
  display: block;
  width: 100%;
  height: auto;
}
</style>
