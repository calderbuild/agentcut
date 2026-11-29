# AgentCut 架构治理交接 · 2026 年 11 月 29 日

本轮目标是在保留现有视频制作能力和对外契约的前提下，明确各模块的所有权，并为后续并行开发建立回归门禁。六个治理批次均已集成并通过本地验收。交付分支是 `codex/architecture-convergence`，代码与验收记录固定在 `0f503c8`，相对基线 `516324f` 共 27 个提交。本交接作为后续独立文档提交。

## 接手入口

第一步进入已验收的 worktree，核对分支和差异。原 checkout 的 `main` 仍在基线，含用户未提交的 `CLAUDE.md` 修改。后续若要合并，需先保留这份修改并核对两个版本的项目说明。

```sh
cd /Users/calder/agentcut-worktrees/architecture
git status --short --branch
git log -1 --oneline
git diff --stat 516324f..0f503c8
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

交接时用 Python 3.14.5、Node.js 25.6.0 和 Pyright 1.1.410 复跑：32 项 Python 测试、9 项前端测试通过，两次类型检查均为零错误。端到端用例从 HTTP 创建任务，经过六个 Agent，读到 SSE 完成事件后下载成片，并用 ffprobe 核实 H.264 视频轨与 AAC 音轨。旧任务目录碰撞、下载中清理和浏览器断线回放均有回归用例。

## 待办与交付边界

- **发布验证**：分支仅在本地交付。远端 CI 尚未运行；其 Ubuntu、Python 3.10／3.11、Node.js 22 和指定依赖版本的组合仍待验证。[CI 工作流](../../.github/workflows/contracts.yml)
- **供应商验证**：真实 MiniMax 连通性尚未实测。交付分支保留了会消耗额度的手动命令 `python backend/test_minimax.py`，需要真实服务验证时再安排。
- **产品决策**：待确认目标时长是否硬性保证、重启恢复与产物保留期、匿名访问与配额、案例素材与估价口径。每项的当前行为和决策影响见[任务池](../architecture/progress.md#需要产品或部署决策的事项)。

当前没有未完成的本地迁移。若收到新的产品决定，先在任务池记录验收条件，再按架构地图定位负责模块；代码变更交付前用 `check` 对照相应契约复审。
