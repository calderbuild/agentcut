# AgentCut 架构地图

一次制作从一个提示词开始，以可下载的 MP4 结束。FastAPI 管请求，事件循环管任务，流水线工作线程管制作。三者通过任务 ID、生产数据和进度事件协作。

```mermaid
flowchart LR
    Page["静态首页"] --> Browser["jobs.js"]
    Browser -->|创建 / SSE / 状态回退| HTTP["main.py"]
    Page -->|下载| HTTP
    HTTP -->|提交制作函数| Jobs["jobs.py"]
    Jobs -->|工作线程| Pipe["pipeline.py"]
    Pipe --> Director --> Script
    Script --> Visual
    Script --> Voice
    Script --> Music
    Visual --> Editor
    Voice --> Editor
    Music -->|可跳过| Editor
    Director & Script & Visual & Voice & Music --> Provider["minimax.py"]
    Editor --> FF["ffmpeg / ffprobe"]
    Pipe -->|PipelineEvent| Jobs
    Jobs -->|快照与事件历史| HTTP
```

图中的箭头表示运行时调用和数据流。代码的导入方向单独由架构测试检查。例如，任务模块接收 HTTP 层传入的制作函数，与任何具体 Agent 均无导入依赖。

## 变更从哪里开始

| 要改的概念 | 权威位置与接口 | 直接验证 |
| --- | --- | --- |
| 分镜、剧本、素材、事件、制作默认值 | `backend/production.py` 定义跨阶段数据。导演产出 Outline，编剧补齐 ProductionScript；媒体阶段只要求 ShotList。额外 JSON 字段随原字典传递 | Pyright、`test_minimax.py`、`test_pipeline.py` |
| HTTP、SSE 与服务生命周期 | `backend/main.py` 的 CreateVideoRequest 校验并裁剪空白输入。路由负责状态码（含并发上限 429 与缺失文件 404）、事件驱动 SSE 帧/心跳和下载响应，静态资源最后挂载 | `test_jobs_http.py` |
| 任务 ID、状态、事件、下载与到期 | `backend/jobs.py` 的 JobRegistry 在事件循环内写入 Job，并通过事件通知唤醒 SSE、按需限制并发任务数。工作线程投递事件，读取方取快照或保存订阅时的 Job 引用 | `test_jobs_lifecycle.py` |
| 任务目录、产物归属 | `backend/artifacts.py` 提供默认输出位置和原子目录预留。注册表记录实际取得的目录，剪辑器和下载接口传递最终路径 | HTTP 的旧目录碰撞、预留失败测试；生命周期回收测试 |
| 制作顺序、进度、失败归属 | `backend/pipeline.py` 的 run_pipeline 顺序运行导演和编剧并校验非空镜头，并行启动视觉、配音、配乐（必选阶段先失败先上报），最后等待素材进入剪辑 | `test_pipeline.py` |
| 模型能力与请求参数 | 六个文件各有一个生产入口 `backend/agents/<stage>.py:run`。视觉最多并行处理三个镜头，按已完成数汇报进度并按剧本顺序返回。配音逐镜头生成并拦截空旁白 | `test_minimax.py`、HTTP 成片回归 |
| MiniMax 协议、配置和重试 | `backend/config.py` 读取项目根目录的环境配置与可选运维参数，提供线程隔离的 `get_api_session()`。`backend/minimax.py` 检查 HTTP、JSON 对象形状和业务状态，原子写入音频与流式下载的视频。视觉 Agent 掌握任务轮询节奏 | `test_minimax.py` |
| 时间线、字幕与编码 | `backend/agents/editor.py:run` 用 ffprobe 实测时长，生成无毫秒溢出的 SRT，通过循环 BGM 与 `amix duration=longest:normalize=0` 避免旁白结束后音乐截断，输出 `yuv420p` + `faststart` 的 H.264/AAC | `test_editor.py` 使用真实二进制、像素与前后段音频样本 |
| 页面、阶段卡片和样式 | `frontend/index.html` 包含响应式表单、预设/示例提示词、预览、结果和 2/3/6 列自适应卡片；卡片 ID 关联服务端阶段，日志按后端时间戳展示，估价统一为 USD | `tests/frontend.test.cjs`、`test_architecture.py` |
| 浏览器传输 | `frontend/jobs.js` 提供 `checkHealth`、`createJob` 与可取消的 `watchJob`。终态或重启制作立即关闭旧流与定时器，断流后从状态接口回放未消费事件 | `tests/frontend.test.cjs` |
| 开发与部署 | Python 依赖在 `backend/requirements.txt`，镜像使用 Python 3.11、ffmpeg、`.dockerignore` 与 `HEALTHCHECK`，可选 Compose 卷映射成片目录。页面直接作为静态资源提供 | `.github/workflows/contracts.yml`、`tests/` |

## 状态与持久化

| 状态 | 谁写入 | 谁读取、何时释放 |
| --- | --- | --- |
| pending、running、completed、failed，事件历史、产物路径和错误 | JobRegistry。完成状态和输出路径在同一事件循环步骤内发布 | status 返回含 created_at 的快照；SSE 先发历史再发一次 done；下载从已完成任务取路径 |
| 当次分镜、剧本和素材索引 | 各 Agent 的 run 返回自己的结果，编排器持有引用 | 下游按镜头顺序消费，编排结束后释放；HTTP 保存事件预览与最终路径 |
| 媒体文件、SRT、拼接清单、final.mp4 | 每个 HTTP 任务独占一个目录；Visual、Voice、Music 写各自文件，Editor 写成片 | 默认每十分钟清理一次按创建时间超过一小时的终态任务；进行中的下载占用目录，清理失败留待下次 |
| 浏览器卡片、进度条、日志和计时器 | 页面根据事件更新。每次 watchJob 单独记录已消费事件数，页面保留已展示的最高进度 | 新制作时重置；完成或失败后恢复表单，并清除计时器 |

当前没有数据库、共享任务缓存或账户表。任务元数据随服务进程结束。外部访问沿用原有 CORS 与匿名 API 契约，MiniMax 凭据在服务端使用。任务生命周期日志含任务 ID，必选阶段异常保留原因链；配乐失败或关闭会发送带 skipped 标记的事件。

## 并行开发与验证

单个 Agent 的模型参数和提示词可以独立修改。改跨阶段字段时，先在 production.py 明确形状，用 Pyright 找出受影响的生产者和消费者。改任务状态时从 jobs.py 入手，涉及公开字段时同步运行 HTTP 与浏览器用例。新增阶段需在编排器明确输入、顺序和错误策略，并在首页提供同名卡片。

在已安装 Python 依赖、Node.js 和 ffmpeg 的环境中，从仓库根目录运行：

```sh
python -m unittest discover -s tests
node --test tests/frontend.test.cjs
pyright --pythonversion 3.10 backend
```

Python 用例在临时目录生成媒体并通过本机 HTTP 创建任务，同时替换供应商的外部传输。CI 工作流配置了 Python 3.10 和 3.11 两个环境。需要真实供应商额度时，单独运行 README 中的手动连通性命令。

[架构决策](decisions.md) · [进度与待确认事项](progress.md)
