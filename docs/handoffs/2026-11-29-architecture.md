# AgentCut 架构治理交接 · 2026 年 11 月 29 日

本轮目标是在保留现有视频制作能力和对外契约的前提下，明确各模块的所有权，并为后续并行开发建立回归门禁。六个治理批次及二次深度审查与全面加固均已集成并通过本地验收。交付分支是 `codex/architecture-convergence`（相对基线 `516324f`）。

## 接手入口

第一步进入已验收的 worktree，核对分支和差异。原 checkout 的 `main` 仍在基线 `516324f`，含用户未提交的 `CLAUDE.md` 修改（其中仍在生效的接口与约定已合并进本分支的 `CLAUDE.md`）。后续若要合并进 `main`，需先确认是否保留或丢弃主目录旧改动。

```sh
cd /Users/calder/agentcut-worktrees/architecture
git status --short --branch
git log -1 --oneline
git diff --stat 516324f..HEAD
```

| 接手时要回答的问题 | 权威记录 |
| --- | --- |
| 改一个字段、一个阶段或一种任务状态，应该从哪个文件开始？ | [架构地图与状态所有权](../architecture/README.md) |
| 为什么由事件循环写任务状态、按任务预留目录，并保留可扩展的 JSON 字典？ | [架构决策](../architecture/decisions.md) |
| 每批改了什么，复审发现了什么，还有哪些事项需要决定？ | [进度与任务池](../architecture/progress.md) |

## 复验

在交付 worktree 中运行以下命令。Python 环境需有后端依赖，PATH 中需有 Node.js、Pyright、ffmpeg 和 ffprobe，本机需允许绑定环回端口。离线测试自备素材和供应商响应。

```sh
python3 -m unittest discover -s tests
node --test tests/frontend.test.cjs
pyright --pythonversion 3.10 backend
pyright --pythonversion 3.11 backend
```

最新复跑结果：44 项 Python 测试、12 项前端测试全部通过，Python 3.10 与 3.11 两次 Pyright 类型检查均为零错误。端到端用例从 HTTP 创建任务，经过六个 Agent，事件驱动 SSE 实时推送完成事件后下载成片，并用 ffprobe 与频谱采样核实 H.264（`yuv420p`）视频轨、AAC 音轨及旁白结束后持续播放的 BGM；同时已用本机 Google Chrome 完成 1280px 桌面端与 390px 移动端实测验收（零控制台报错、零 404、零横向溢出）。

## 待办与交付边界

- **分支合入与远端 CI**：分支仅在本地交付，尚未合并进 `main` 或推送触发远端 CI（Ubuntu + Python 3.10/3.11 + Node.js 22 + 锁定版本依赖）。[CI 工作流](../../.github/workflows/contracts.yml)
- **供应商验证**：真实 MiniMax 连通性尚未实测。交付分支保留了会消耗额度的手动命令 `python backend/test_minimax.py`，需要真实服务验证时再安排。
- **产品决策**：待确认目标时长是否硬性保证、重启恢复与多 worker / 数据持久化方案、是否接入鉴权与配额（已提供 `AGENTCUT_CORS_ORIGINS` 与 `AGENTCUT_MAX_CONCURRENT_JOBS` 环境变量开关），以及后续是否需要接入有授权的真实案例视频（原 404 占位死链已移除并替换为可交互示例提示词，估价口径已统一为 USD）。每项详情见[任务池](../architecture/progress.md#需要产品或部署决策的事项)。

当前没有未完成的本地迁移。若收到新的产品决定，先在任务池记录验收条件，再按架构地图定位负责模块；代码变更交付前用 `check` 对照相应契约复审。
