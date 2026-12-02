import type { Graph, FeedbackLoop } from "./types";

export function loopDeclarations(graph: Graph): FeedbackLoop[] {
  if (!Array.isArray(graph.loops)) return [];
  return graph.loops.filter((loop) => loop && typeof loop.id === "string" && typeof loop.driver === "string"
    && Array.isArray(loop.reviewers) && loop.reviewers.every((item) => typeof item === "string")
    && Number.isInteger(loop.max_rounds));
}

export function eligibleLoops(graph: Graph) {
  const used = new Set(loopDeclarations(graph).flatMap((loop) => [loop.driver, ...loop.reviewers]));
  return graph.nodes.filter((node) => ["document", "report"].includes(node.kind) && !used.has(node.id)).map((driver) => ({
    driver,
    reviewers: graph.nodes.filter((node) => node.kind === "artifact_review" && !used.has(node.id)
      && node.review_of?.length === 1 && node.review_of[0] === driver.id && node.agent_id !== driver.agent_id),
  })).filter((item) => item.reviewers.length > 0);
}

export function addFeedbackLoop(graph: Graph, driver: string): Graph {
  if (graph.loops != null && (!Array.isArray(graph.loops) || loopDeclarations(graph).length !== graph.loops.length)) {
    throw new Error("循环配置格式有误，请先检查拓扑 JSON");
  }
  const pair = eligibleLoops(graph).find((item) => item.driver.id === driver);
  if (!pair) throw new Error("请选择已有独立产物审阅者的文档节点");
  let number = 1;
  while ((graph.loops || []).some((loop) => loop.id === `document_feedback_${number}`)) number++;
  return { ...graph, loops: [...(graph.loops || []), {
    id: `document_feedback_${number}`, driver, reviewers: pair.reviewers.map((node) => node.id), max_rounds: 3,
    exit_condition: "all_reviewers_pass", carry: ["issues", "decisions"], on_nonconvergence: "needs_input",
  }] };
}
