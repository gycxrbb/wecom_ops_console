# Codegraph 接入与仓库导览

核查日期：2026-11-04。本文是代码结构探索结果，不代表线上功能、外部接口或全业务验收通过。

## 接入状态

- 核查前：本机 Codegraph CLI / 当前 Codex 的 MCP 工具已安装，但本仓库未初始化（MCP 明确返回未初始化）。不能据此断言历史上从未使用。
- 本轮：使用 Codegraph 0.9.7 执行 `codegraph init -i`，调整排除范围后执行 `codegraph index --force --quiet`，已可经 MCP 查询。
- 完成时索引：549 文件、9,206 节点、21,379 条关系；Python / Vue / TypeScript / TSX 等均纳入。
- `.codegraph/` 是可重建的本机数据，已忽略；未安装第二套 MCP，未改全局 Codex 配置。
- `frontend/public/image-gen/assets/` 为已跟踪的打包产物，本轮加入根 .gitignore，Codegraph 因此排除这些噪声；不会删除文件，也不会取消既有 Git 跟踪。后续如确需新增该路径下构建文件，需显式 `git add -f`。
- `third_party/gpt_image_playground/src/` 源码仍保留在索引中。
- 当前 tests/ 被仓库原有 .gitignore 排除，图谱不能作为完整测试覆盖证明。跨文件调用解析也可能存在歧义。

## 使用方法（PowerShell，项目根目录）

```powershell
codegraph status
codegraph sync
codegraph context "stream_ai_coach_answer"
codegraph query "send_message"
codegraph callers "do_send_to_groups"
codegraph impact "WeComService.send"
```

首次检出新机器需安装 CLI / 接入 MCP，再运行 `codegraph init -i`。当前环境已有两者，无需重复安装。
MCP 查询请显式传本项目绝对路径作为 projectPath，避免查错其他仓库。
Codegraph context 用于理解业务区域，trace 用于端到端调用路径，explore/node 用于具体源码。修改代码前查询，修改后检查同步状态；无 watcher 时手动 sync。

## 项目在做什么

面向训练营和健康管理教练/运营团队的企业微信运营工作台，正在代码层整合群消息自动化、客户档案、AI 服务、知识与素材、运营复盘。

| 业务层 | 代码体现 | 关键入口 |
| --- | --- | --- |
| 看见客户与群 | 外部 CRM 接入、客户 360 档案、群绑定、积分和健康指标 | app/clients/crm_db.py、app/crm_profile/、app/services/bioage/ |
| 理解和辅助服务 | 客户上下文、场景 Prompt、附件理解、RAG、流式 AI 教练 | app/crm_profile/services/ai/、app/rag/、app/clients/ai_chat_client.py |
| 决策与执行 | 模板、素材、发送中心、审批、定时、运营计划、自动排名推送 | app/routers/api.py、app/services/scheduler_service.py、app/services/operation_plan_publish.py |
| 内容交付 | 本地/七牛存储、AI 回复导出、图片生成及第三方 playground 集成 | app/services/storage/、app/image_gen/、third_party/gpt_image_playground/ |
| 复盘与门禁 | 登录权限、发送记录、反馈审核、知识库管理、AI 调用审计 | app/security.py、app/crm_profile/services/invocation_audit/、frontend/src/views/AiAudit/ |

技术骨架：Vue 3 + TypeScript + Element Plus + Pinia + Vite；FastAPI + SQLAlchemy；APScheduler；另有 Celery/Redis 任务基础设施。数据库支持 SQLite/MySQL；RAG 使用 Qdrant，外部模型通过兼容接口调用。
前端路由及菜单元信息在 frontend/src/router/index.ts，后端入口和功能开关在 app/main.py。

## 已经沿代码追踪的链路

### 群消息

Codegraph trace 成功返回：
`send_message → do_send_to_groups → _throttled_send → _send_to_single_group → WeComService.send`。

发送接口检查用户和发送权限，筛选启用群/测试群；批量发送以信号量限制并发；单群独立数据库 session，执行模板变量渲染、素材解析、出站校验、消息落库、失败重试；企微服务负责按群限流、文件/语音上传及超长 markdown 拆分。
入口：app/routers/api.py:1134、535、433；app/services/wecom.py:250。

### 运营计划

`publish_plan → publish_plan_to_groups → _publish_dayflow_plan / _publish_campaign_plan`。
Plan / Day / Node 编排转换为 Schedule：日流程按天偏移生成，积分活动按触发规则生成。调度器从库恢复任务，并考虑审批状态、周末和跳过日期。
入口：app/routers/api_operation_plans.py:768；app/services/operation_plan_publish.py:29；app/services/scheduler_service.py:16。
注意：后端保留计划发布能力，但本次读取的当前前端路由没有独立运营计划菜单，不能把后端能力直接说成当前 UI 已完整开放。

### AI 教练

客户级路由先鉴权、检查 crm_profile 权限和客户可见性，再调用 AI 服务。流式回答包含附件解析、引用内容、客户上下文与缓存准备、Prompt/RAG、模型流式返回及会话/上下文/来源审计写入。代码有资料事实快捷回答分支及可选视觉决策。
入口：app/crm_profile/routers/ai_coach.py:36、67；app/crm_profile/services/ai/__init__.py:263。

### 生图与素材

app/image_gen 提供供应商、提示词、历史、图片资产、playground 云端持久化及 OpenAI 兼容接口。长任务接口返回 202/task_id，由轮询取结果。前端集成 third_party/gpt_image_playground，发布产物位于 frontend/public/image-gen。
app/ai_visual 是另一个由功能开关控制的视觉能力模块，不能与 image_gen 混为一条实现。

## 当前阶段与缺口

- 阶段判断：代码已经进入多业务集成和持续运营增强阶段，具备完整后台骨架。本轮并非新功能开发。
- 已确认能做：代码导航、入口与调用链查询；本地隔离条件下启动；前端类型检查与构建。
- 部分确认：上述业务流程存在代码实现，但未实测 CRM、LLM、Qdrant、七牛、企微发送与审批闭环。
- 不能据本轮确认：生产功能开关、部署版本、数据质量、真实发送成功率、长期稳定性和全业务权限隔离。
- Blocker：Codegraph 无阻塞；外部系统端到端验收尚未开展。另有空库且关闭生图的启动缺陷，见 bug.md 本轮记录。
- 蓝图判断：静态功能与 README 主方向一致；README 未完整覆盖生图、审计等当前模块。未逐项验收正式蓝图，无法认定蓝图已全部完成。
- 推荐后续：先修复空库/功能开关启动矩阵，再核验“客户资料 → AI 建议 → 人工确认/发送 → 审计复盘”闭环；随后审查 owner/customer 权限贯穿情况与后台长任务恢复。

## 本轮验证

- `codegraph index --force --quiet` 退出 0；MCP status/context/explore/trace 查询成功。
- 前端 `npm run build` 退出 0，vue-tsc 与 Vite 成功；存在 >500 kB chunk 提示。
- 前端 `npm run dev -- --host 127.0.0.1 --port 15174 --strictPort` 启动成功，首页及 /src/main.ts 返回 200。
- 后端 .venv Python 实际运行 uvicorn，监听 127.0.0.1:18047；独立 SQLite 测试库，Settings 不读取项目 .env，CRM/生图启用，RAG/AI 教练关闭，外部模型预热指向本机无服务端口。
- 数据库初始化、Prompt seed、调度器启动完成；无启用发送任务，/docs 返回 200，/api/v1/health 返回 status=ok, db=true。
- 先前关闭生图且空库启动失败：迁移无条件 UPDATE 未创建的 image_gen_providers。该分支仍未修复；启用模块后的启动成功不覆盖此缺陷。
- 前端 dev 代理仍指向原有 8000。本轮是独立启动烟测，未声称 15174→18047 完成前后端联调。
- 无业务代码修改、无真实企微发送、无外部 CRM/模型/云存储验收。验证脚本及日志保留于 .tasks/codegraph-onboarding-20261104/。
