# 模型列表与思考强度

在“设置 → 模型服务”选择供应商，点击“获取模型列表”或模型搜索框右侧刷新按钮。列表来自该供应商的真实接口，保存在本机配置中；支持搜索、下拉选择，接口不提供列表时也可手动填写模型 ID。

选择默认模型和默认思考强度后点击“保存配置”。在“需求与资料”和单个节点详情中也可以设置：

**节点单独设置 → 项目设置 → 供应商默认。**

项目已经明确指定模型时，修改供应商默认不会替换这个项目的模型；想跟随默认，在项目模型选择框选择“跟随供应商默认模型”，保存需求并重新确认拓扑即可。节点选择其他供应商时，空模型/强度跟随该供应商，避免把一个服务的模型 ID 发给另一个服务。

“跟随上级”与“服务默认”含义不同：前者使用上级选项；后者显式不发送思考参数，由服务决定。可选档位按模型家族提供，已知不支持的组合会在保存/执行前被拒绝。未知兼容网关会明确标为待验证，不会为了让调用成功而静默删掉用户选择的参数。

参数映射参考官方接口：[OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning)、[Gemini thinking](https://ai.google.dev/gemini-api/docs/thinking)。Responses 使用 `reasoning.effort`，Chat 使用 `reasoning_effort`，原生 Gemini 使用 `generationConfig.thinkingConfig`；Gemini 2.5 的预设档位映射为 thinkingBudget。API 模型列表通常不声明这些能力，兼容网关是否接受仍以实际连接测试为准。

运行开始时会冻结各节点最终的模型与强度。之后修改默认配置不会改变该运行的选择；新建运行时才重新解析默认值。调用记录与上下文窗口会展示所请求的强度和已发送的参数，隐藏推理仍不展示。

2026-11-26 实测：SharesAI 返回 18 个模型；`gpt-6.2-sol + low`、`gpt-6.1-sol + medium` 均完成真实请求。浏览器验证了搜索、切换、保存与刷新后保留；测试结束恢复原来的默认模型。记录位于 `data/qa/model-catalog.json`、`model-switch-probes.json`、`model-settings-ui.json`。Gemini 的协议映射由本地测试服务验证，尚无真实 Gemini 凭据联调记录。
