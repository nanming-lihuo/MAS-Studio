<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import { api, post } from "../api";
import { defaultObservationText, historicalResultNotice, observationEvidenceText } from "../knowledgeObservation";

const props = defineProps<{ projectId: string; documents: any[] }>();
const observations = ref<any[]>([]);
const observationCursor = ref<string | null>(null);
const observationLoading = ref(false);
const observationLoaded = ref(false);
const observationTruncated = ref(false);
let observationRequestId = 0;
const error = ref("");
const notice = ref("");
const busy = ref(false);
const historyItems = ref<any[]>([]);
const historyVisible = ref(false);
const historyCursor = ref<string | null>(null);
let historyRequestId = 0;
const candidates = ref<any[]>([]);
const candidateCursor = ref<string | null>(null);
const candidatesLoaded = ref(false);
const candidateLoading = ref(false);
const candidateSearchInput = ref("");
const candidateQuery = ref("");
const candidateSearchTruncated = ref(false);
const drafts = ref<Record<string, string>>({});
const editing = ref<Record<string, string>>({});
const reviews = ref<Record<string, { items: any[]; cursor: string | null; loading: boolean; loaded: boolean }>>({});
const reviewForms = ref<Record<string, { evidence: string; scope: string; note: string }>>({});
const reviewDocuments = ref<any[]>([]);
let reviewRequestId: Record<string, number> = {};
let documentRequestId = 0;
let candidateRequestId = 0;
let projectEpoch = 0;
onBeforeUnmount(() => { observationRequestId++; historyRequestId++; candidateRequestId++; documentRequestId++; projectEpoch++; });

async function loadReviewDocuments() {
  const epoch = projectEpoch, request = ++documentRequestId, project = props.projectId;
  try {
    const detail = await api(`/projects/${project}`);
    if (epoch !== projectEpoch || request !== documentRequestId) return;
    reviewDocuments.value = detail.documents.filter((doc: any) => doc.project_id === project && doc.data?.source_path == null && typeof doc.data?.text === 'string' && typeof doc.data?.hash === 'string' && Number.isInteger(doc.data?.revision));
  } catch (e: any) {
    if (epoch === projectEpoch && request === documentRequestId) { reviewDocuments.value = []; error.value = e.message; }
  }
}

async function loadReviews(item: any, append = false) {
  const epoch = projectEpoch, project = props.projectId;
  const request = (reviewRequestId[item.id] || 0) + 1;
  reviewRequestId[item.id] = request;
  if (!reviews.value[item.id]) reviews.value[item.id] = { items: [], cursor: null, loading: false, loaded: false };
  const state = reviews.value[item.id];
  state.loading = true;
  try {
    const cursor = append && state.cursor ? `&cursor=${encodeURIComponent(state.cursor)}` : '';
    const result = await api(`/projects/${project}/knowledge/observation-candidates/${item.id}/reviews?limit=10${cursor}`);
    if (epoch !== projectEpoch || reviewRequestId[item.id] !== request) return;
    state.items = append ? [...state.items, ...result.items] : result.items;
    state.cursor = result.next_cursor;
    state.loaded = true;
  } catch (e: any) {
    if (epoch === projectEpoch && reviewRequestId[item.id] === request) error.value = e.message;
  } finally {
    if (epoch === projectEpoch && reviewRequestId[item.id] === request) state.loading = false;
  }
}

function openReviews(item: any) {
  if (!reviewForms.value[item.id]) reviewForms.value[item.id] = { evidence: '', scope: '', note: '' };
  void loadReviewDocuments();
  void loadReviews(item);
}

async function submitReview(item: any) {
  const epoch = projectEpoch, project = props.projectId, form = reviewForms.value[item.id];
  const evidence = reviewDocuments.value.find(doc => doc.id === form.evidence);
  if (!evidence || !item.source_valid || item.data.status === 'withdrawn' || !form.scope.trim() || !form.note.trim()) return;
  busy.value = true; error.value = ''; notice.value = '';
  try {
    await post(`/projects/${project}/knowledge/observation-candidates/${item.id}/reviews`, {
      candidate_version: item.version, evidence_id: evidence.id, evidence_version: evidence.version,
      scope: form.scope, note: form.note,
    });
    if (epoch !== projectEpoch) return;
    form.scope = ''; form.note = '';
    notice.value = '核验记录已保存；绑定当前不代表事实独立或内容正确，也不能自动复用。';
    await loadReviews(item);
  } catch (e: any) {
    if (epoch !== projectEpoch) return;
    const message = e.message;
    await Promise.all([loadCandidates(), loadReviewDocuments(), loadReviews(item)]);
    if (epoch === projectEpoch) error.value = `${message}；请检查刷新后的候选和依据，再重试。`;
  } finally { if (epoch === projectEpoch) busy.value = false; }
}

function observationKey(item: any) { return item.node_id || item.run_id; }

async function loadCandidates(append = false) {
  const current = ++candidateRequestId;
  candidateLoading.value = true;
  error.value = '';
  try {
    const cursor = append && candidateCursor.value && !candidateQuery.value ? `&cursor=${encodeURIComponent(candidateCursor.value)}` : '';
    const query = candidateQuery.value ? `&q=${encodeURIComponent(candidateQuery.value)}` : '';
    const result = await api(`/projects/${props.projectId}/knowledge/observation-candidates?limit=10${cursor}${query}`);
    if (current !== candidateRequestId) return;
    candidates.value = append ? [...candidates.value, ...result.items] : result.items;
    candidateCursor.value = result.next_cursor;
    candidateSearchTruncated.value = !!(result.scan_truncated || result.source_checks_truncated);
    candidatesLoaded.value = true;
  } catch (e: any) {
    if (current === candidateRequestId) error.value = e.message;
  } finally {
    if (current === candidateRequestId) candidateLoading.value = false;
  }
}

function searchCandidates() {
  candidateQuery.value = candidateSearchInput.value.trim();
  void loadCandidates();
}

async function saveObservation(item: any) {
  const epoch = projectEpoch;
  const project = props.projectId;
  busy.value = true; error.value = ''; notice.value = '';
  try {
    await post(`/projects/${project}/knowledge/observation-candidates`, {
      run_id: item.run_id, node_id: item.node_id, run_version: item.run_version,
      node_version: item.node_version, text: drafts.value[observationKey(item)] ?? defaultObservationText(item),
    });
    if (epoch !== projectEpoch) return;
    notice.value = '观察已保存为未核验候选。';
    await loadCandidates();
  } catch (e: any) {
    if (epoch === projectEpoch) error.value = e.message;
  } finally { if (epoch === projectEpoch) busy.value = false; }
}

async function changeCandidate(item: any, action: 'correct' | 'withdraw') {
  if (action === 'withdraw' && !window.confirm('确定撤回此候选？修订历史仍会保留。')) return;
  const epoch = projectEpoch;
  const project = props.projectId;
  busy.value = true; error.value = ''; notice.value = '';
  try {
    const body = action === 'correct' ? { version: item.version, text: editing.value[item.id] } : { version: item.version };
    const updated = await post(`/projects/${project}/knowledge/observation-candidates/${item.id}/${action}`, body);
    if (epoch !== projectEpoch) return;
    candidates.value = candidates.value.map(candidate => candidate.id === item.id ? updated : candidate);
    delete editing.value[item.id];
    notice.value = action === 'correct' ? '候选已纠正。' : '候选已撤回，历史保留。';
    if (reviews.value[item.id]?.loaded) await loadReviews(updated);
  } catch (e: any) {
    if (epoch === projectEpoch) error.value = `${e.message}；请刷新候选后重试。`;
  } finally { if (epoch === projectEpoch) busy.value = false; }
}

async function loadObservations(append = false) {
  const current = ++observationRequestId;
  observationLoading.value = true;
  error.value = "";
  try {
    const cursor = append && observationCursor.value ? `&cursor=${encodeURIComponent(observationCursor.value)}` : "";
    const result = await api(`/projects/${props.projectId}/knowledge/observations?limit=20${cursor}`);
    if (current !== observationRequestId) return;
    observations.value = append ? [...observations.value, ...result.items] : result.items;
    observationCursor.value = result.next_cursor;
    observationTruncated.value = result.scan_truncated;
    observationLoaded.value = true;
  } catch (e: any) {
    if (current === observationRequestId) error.value = e.message;
  } finally {
    if (current === observationRequestId) observationLoading.value = false;
  }
}

watch(() => props.projectId, () => {
  projectEpoch++;
  historyRequestId++;
  candidateRequestId++;
  candidateLoading.value = false;
  candidates.value = [];
  candidateCursor.value = null;
  candidatesLoaded.value = false;
  candidateSearchInput.value = '';
  candidateQuery.value = '';
  candidateSearchTruncated.value = false;
  drafts.value = {};
  editing.value = {};
  reviews.value = {};
  reviewForms.value = {};
  reviewDocuments.value = [];
  reviewRequestId = {};
  documentRequestId++;
  busy.value = false;
  error.value = '';
  historyItems.value = [];
  historyCursor.value = null;
  historyVisible.value = false;
  observations.value = [];
  observationCursor.value = null;
  observationLoaded.value = false;
  notice.value = "";
  void loadObservations();
  void loadCandidates();
}, { immediate: true });

async function loadHistory(append = false) {
  const current = ++historyRequestId;
  error.value = "";
  try {
    const cursor = append && historyCursor.value ? `&cursor=${encodeURIComponent(historyCursor.value)}` : "";
    const result = await api(`/projects/${props.projectId}/knowledge?limit=20${cursor}`);
    if (current !== historyRequestId) return;
    historyItems.value = append ? [...historyItems.value, ...result.items] : result.items;
    historyCursor.value = result.next_cursor;
    historyVisible.value = true;
  } catch (e: any) {
    if (current === historyRequestId) error.value = e.message;
  }
}

async function withdraw(item: any) {
  if (!window.confirm("撤回后此记录将不再出现在搜索结果中，历史记录仍会保留。确定撤回吗？")) return;
  const epoch = projectEpoch;
  const project = props.projectId;
  busy.value = true;
  error.value = "";
  try {
    await post(`/projects/${project}/knowledge/${item.id}/withdraw`);
    if (epoch !== projectEpoch) return;
    notice.value = "记录已撤回，历史保留。";
    if (historyVisible.value) await loadHistory();
  } catch (e: any) {
    if (epoch === projectEpoch) error.value = e.message;
  } finally {
    if (epoch === projectEpoch) busy.value = false;
  }
}
</script>

<template>
  <section class="content-card knowledge-panel">
    <h2>项目知识</h2>
    <p>运行观察来自本项目已有运行与节点的当前状态，未独立核验，不会自动复用或注入模型。可选择保存为候选。</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <section aria-label="运行观察">
      <div class="observation-heading">
        <h3>运行观察</h3>
        <button type="button" :disabled="observationLoading" @click="loadObservations()">刷新观察</button>
      </div>
      <p v-if="observationLoading">正在加载运行观察…</p>
      <p v-if="observationLoaded && !observations.length && !observationLoading">
        {{ observationCursor ? '当前扫描范围内暂无观察，可继续加载。' : '暂无运行观察。运行或节点产生状态后会显示在这里。' }}
      </p>
      <p v-if="observationTruncated">本次扫描范围有限，较早观察可继续加载。</p>
      <article v-for="item in observations" :key="item.kind + item.run_id + (item.node_id || '')" class="knowledge-item">
        <h4>{{ item.kind === 'node' ? '节点观察' : '运行观察' }} <span>当前状态：{{ item.status || '未知' }}</span></h4>
        <p class="trust-note">未独立核验，不自动复用</p>
        <p>运行 ID：{{ item.run_id }} <span>（版本 {{ item.run_version ?? '未知' }}）</span></p>
        <p v-if="item.node_id">节点 ID：{{ item.node_id }} <span>（版本 {{ item.node_version ?? '未知' }}；当前尝试 {{ item.attempt ?? '未知' }}）</span></p>
        <p>{{ observationEvidenceText(item) }}</p>
        <small>更新时间：{{ item.updated_at || '未知' }}</small>
        <details>
          <summary>保存为候选</summary>
          <label>候选文本
            <textarea :value="drafts[observationKey(item)] ?? defaultObservationText(item)" maxlength="2000" @input="drafts[observationKey(item)] = ($event.target as HTMLTextAreaElement).value"></textarea>
          </label>
          <button type="button" :disabled="busy || !(drafts[observationKey(item)] ?? defaultObservationText(item)).trim() || !item.run_version || (item.node_id && !item.node_version)" @click="saveObservation(item)">保存候选</button>
        </details>
      </article>
      <button v-if="observationCursor" type="button" :disabled="observationLoading" @click="loadObservations(true)">加载更多观察</button>
    </section>
    <section aria-label="观察候选">
      <div class="observation-heading"><h3>观察候选</h3><button type="button" :disabled="candidateLoading" @click="loadCandidates()">刷新候选</button></div>
      <p>未独立核验，不自动复用或注入模型。来源有效仅表示观察版本未变化，并非内容已验证。</p>
      <div class="observation-heading">
        <input v-model="candidateSearchInput" aria-label="搜索观察候选" maxlength="100" placeholder="搜索候选关键词（最多 5 个）" @keyup.enter="searchCandidates" />
        <button type="button" :disabled="candidateLoading" @click="searchCandidates">搜索</button>
        <button v-if="candidateQuery" type="button" :disabled="candidateLoading" @click="candidateSearchInput = ''; searchCandidates()">查看全部</button>
      </div>
      <p v-if="candidateQuery">仅显示本项目来源有效、未撤回的匹配候选；搜索结果仍待核验。</p>
      <p v-if="candidateQuery && candidateSearchTruncated">只检索了最近的有界记录，请缩小关键词或查看全部候选。</p>
      <p v-if="candidateLoading">正在加载候选…</p>
      <p v-if="candidatesLoaded && !candidates.length && !candidateLoading">暂无观察候选。</p>
      <article v-for="item in candidates" :key="item.id" class="knowledge-item">
        <p>{{ item.data.revisions[item.data.revisions.length - 1].text }}</p>
        <p v-if="historicalResultNotice(item.data.source)" class="trust-note">{{ historicalResultNotice(item.data.source) }}</p>
        <p>{{ item.data.status === 'withdrawn' ? '已撤回' : '未核验候选' }} · 不自动复用 · {{ item.source_valid ? '来源版本有效' : '来源已变化或不可核查' }} · 版本 {{ item.version }}</p>
        <small>运行 ID：{{ item.data.source.run_id }}<template v-if="item.data.source.node_id"> · 节点 ID：{{ item.data.source.node_id }}</template></small>
        <details><summary>修订历史</summary>
          <p v-if="historicalResultNotice(item.data.source)" class="trust-note">{{ historicalResultNotice(item.data.source) }}</p>
          <ol><li v-for="revision in item.data.revisions" :key="revision.version">版本 {{ revision.version }} · {{ revision.action === 'save' ? '保存' : revision.action === 'correct' ? '纠正' : '撤回' }} · {{ revision.at }}<p>{{ revision.text }}</p></li></ol>
        </details>
        <details @toggle="($event.target as HTMLDetailsElement).open && openReviews(item)">
          <summary>核验记录</summary>
          <p>系统只检查候选、来源和资料的绑定，不证实事实独立或内容正确；记录不能自动复用或注入模型。仅支持本项目当前纯文本资料，上传文件暂不支持。</p>
          <template v-if="reviewForms[item.id]">
            <p v-if="!item.source_valid || item.data.status === 'withdrawn'">来源失效或候选已撤回，不能提交核验记录。</p>
            <label>依据资料
              <select v-model="reviewForms[item.id].evidence">
                <option value="">请选择纯文本资料</option>
                <option v-for="doc in reviewDocuments" :key="doc.id" :value="doc.id">{{ doc.data.name }}（修订 {{ doc.data.revision }}）</option>
              </select>
            </label>
            <button type="button" :disabled="busy" @click="loadReviewDocuments()">刷新依据</button>
            <label>适用范围<textarea v-model="reviewForms[item.id].scope" maxlength="2000"></textarea></label>
            <label>核验说明<textarea v-model="reviewForms[item.id].note" maxlength="2000"></textarea></label>
            <button type="button" :disabled="busy || !item.source_valid || item.data.status === 'withdrawn' || !reviewDocuments.some(doc => doc.id === reviewForms[item.id].evidence) || !reviewForms[item.id].scope.trim() || !reviewForms[item.id].note.trim()" @click="submitReview(item)">保存核验记录</button>
          </template>
          <h4>核验历史</h4>
          <button type="button" :disabled="reviews[item.id]?.loading" @click="loadReviews(item)">刷新核验历史</button>
          <p v-if="reviews[item.id]?.loading">正在加载核验历史…</p>
          <p v-if="reviews[item.id]?.loaded && !reviews[item.id].items.length">暂无核验记录。</p>
          <ol><li v-for="review in reviews[item.id]?.items || []" :key="review.id">
            <p>{{ review.bindings_current ? '绑定当前' : '绑定失效' }} · 不自动复用 · {{ review.created_at }}</p>
            <p>候选版本 {{ review.data.candidate_version }}：{{ review.data.candidate_text }}</p>
            <p>依据：{{ review.data.evidence.name }}（修订 {{ review.data.evidence.revision }}，版本 {{ review.data.evidence.version }}）</p>
            <p>适用范围：{{ review.data.scope }}</p><p>说明：{{ review.data.note }}</p>
          </li></ol>
          <button v-if="reviews[item.id]?.cursor" type="button" :disabled="reviews[item.id].loading" @click="loadReviews(item, true)">加载更多核验记录</button>
        </details>
        <template v-if="item.data.status !== 'withdrawn'">
          <template v-if="editing[item.id] !== undefined">
            <label>纠正文本<textarea v-model="editing[item.id]" maxlength="2000"></textarea></label>
            <button type="button" :disabled="busy || !editing[item.id].trim()" @click="changeCandidate(item, 'correct')">提交纠正</button>
            <button type="button" :disabled="busy" @click="delete editing[item.id]">取消纠正</button>
          </template>
          <button v-else type="button" :disabled="busy" @click="editing[item.id] = item.data.revisions[item.data.revisions.length - 1].text">纠正</button>
          <button type="button" :disabled="busy" @click="changeCandidate(item, 'withdraw')">撤回候选</button>
        </template>
      </article>
      <button v-if="candidateCursor" type="button" :disabled="candidateLoading" @click="loadCandidates(true)">加载更多候选</button>
    </section>
    <section class="knowledge-history">
      <h3>手工记录历史</h3>
      <p>保留以往的手工记录，可查看或撤回；新观察无需重复录入。</p>
      <button type="button" @click="loadHistory()">查看历史</button>
      <p v-if="historyVisible && !historyItems.length">暂无知识记录。</p>
      <article v-for="item in historyItems" :key="item.id" class="knowledge-item">
        <p>{{ item.data.text }}</p>
        <small>{{ item.data.status === 'withdrawn' ? '已撤回' : '候选 · 未独立验证' }} · {{ item.source_valid ? '来源版本有效' : '来源已变化或不可核查' }} · {{ item.data.source.name }}（版本 {{ item.data.source.revision }}）</small>
        <button v-if="item.data.status !== 'withdrawn'" type="button" :disabled="busy" @click="withdraw(item)">撤回</button>
      </article>
      <button v-if="historyCursor" type="button" @click="loadHistory(true)">加载更多历史</button>
    </section>
  </section>
</template>

<style scoped>
.knowledge-panel { display: grid; gap: 1rem; }
.observation-heading { display: flex; align-items: center; justify-content: space-between; gap: .75rem; }
.knowledge-item h4 { margin: 0 0 .5rem; }
.knowledge-item h4 span { font-weight: normal; }
.trust-note { color: #855600; }
.knowledge-item { border-top: 1px solid #ddd; padding-top: .75rem; }
.knowledge-item p { white-space: pre-wrap; overflow-wrap: anywhere; }
.knowledge-item button { margin-left: .75rem; }
</style>
