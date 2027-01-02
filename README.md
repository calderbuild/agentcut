# AgentCut

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-green.svg)](https://python.org)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED.svg)](Dockerfile)
[![GitHub stars](https://img.shields.io/github/stars/calderbuild/agentcut?style=social)](https://github.com/calderbuild/agentcut)

Turn a text prompt into a finished video. Six AI agents (director, scriptwriter, visual, voice, music, editor) work through a fixed production pipeline and hand back one MP4 with narration, subtitles, and background music.

<p align="center">
  <img src="docs/images/landing.png" width="80%" alt="AgentCut Landing Page" />
</p>

## Demo

There is no hosted demo. AgentCut runs locally with your own MiniMax API key (see [Quick Start](#quick-start)).

- Sample output: [`docs/demo/final.mp4`](docs/demo/final.mp4), a video produced end to end by the pipeline
- Screenshots: the landing page above and the running pipeline below

## How It Works

```
User Prompt
    |
    v
[Director Agent] -- Analyzes creative vision, plans shots
    |
    v
[Script Agent] -- Writes production script with video prompts, narration, subtitles
    |
    +------------------+------------------+
    |                  |                  |
    v                  v                  v
[Visual Agent]    [Voice Agent]     [Music Agent]
 Hailuo Video      Speech TTS        Music Gen
    |                  |                  |
    +------------------+------------------+
    |
    v
[Editor Agent] -- ffmpeg: concat, mix audio, burn subtitles
    |
    v
Final MP4
```

Visual, Voice, and Music agents run **in parallel** after the Script is ready. The Editor waits for all three, then composites the final video.

<p align="center">
  <img src="docs/images/pipeline.png" width="80%" alt="Pipeline Running" />
</p>

## Features

- **Multi-agent SOP** -- 6 specialized agents, each with a single responsibility, orchestrated in a production pipeline
- **Parallel execution** -- Video, voice, and music generation run concurrently to minimize total wait time
- **Real-time progress** -- SSE streaming shows every agent's status with completed/active/pending card states and elapsed timer
- **One prompt, full video** -- From text description to a complete MP4 with narration, subtitles, and background music
- **Style presets** -- 5 one-click preset templates (Tech Product, Travel Vlog, Social Media Ad, Explainer, Brand Story)
- **Script preview** -- Collapsible preview of the production script after the Script agent completes
- **Production summary** -- Total time, shot count, agent count, and a rough API cost estimate displayed after video completion
- **Job isolation** -- Each job gets a separate output directory, enabling safe concurrent production
- **Auto-cleanup** -- Jobs older than 1 hour are automatically cleaned up (memory + disk)
- **Graceful error handling** -- Per-stage error propagation with structured logging and frontend error display

## Tech Stack

| Component | Technology |
|-----------|-----------|
| LLM | MiniMax M1 (Director + Script agents) |
| Video | MiniMax Hailuo 2.3 (1080P, 6s clips) |
| Voice | MiniMax Speech-2.6-HD (TTS with emotion) |
| Music | MiniMax Music-2.0 (instrumental BGM) |
| Composition | ffmpeg (concat, audio mix, subtitles) |
| Backend | Python FastAPI + SSE streaming |
| Frontend | HTML + Tailwind CSS |

## Quick Start

### Prerequisites

- Python 3.10+
- ffmpeg (`brew install ffmpeg` or `apt install ffmpeg`)
- [MiniMax API key](https://www.minimax.io)

### Setup

```bash
git clone https://github.com/calderbuild/agentcut.git
cd agentcut

pip install -r backend/requirements.txt

cp .env.example .env
# Edit .env and add your MiniMax API key
```

### Run

```bash
python -m backend.main
```

Open http://localhost:8000

### Docker

```bash
cp .env.example .env
# Edit .env and add your MiniMax API key

docker compose up
```

## Usage

1. Enter a video description (e.g. "A sunset over Tokyo, cinematic aerial view")
2. Choose duration and shot count
3. Click **Start Production**
4. Watch the 6 agents work in real-time
5. Download the final MP4

## API

| Endpoint | Method | Description |
|---|---|---|
| `/api/create` | POST | Start a production job |
| `/api/stream/{job_id}` | GET | SSE event stream for progress |
| `/api/status/{job_id}` | GET | Poll job status |
| `/api/download/{job_id}` | GET | Download final video |
| `/api/health` | GET | Health check |

### Create a video

```bash
curl -X POST http://localhost:8000/api/create \
  -H "Content-Type: application/json" \
  -d '{"prompt": "A sunset over Tokyo", "duration": 18, "num_shots": 3}'
```

## Cost

Every run spends MiniMax API credits on four kinds of calls: the LLM (Director + Script), one Hailuo video clip per shot, TTS narration, and one music track. Video clips are by far the largest share, so cost grows roughly linearly with the shot count.

The summary card in the UI shows a rough estimate of `0.1 + 3 x shots + 0.2 + 1` CNY (about 10 CNY for a 3-shot video). Treat it as a ballpark only and check [MiniMax pricing](https://www.minimax.io) for current rates. Turning off music skips the music call.

## Troubleshooting

**ffmpeg subtitle filter not available**: If subtitles are not burned into the video, your ffmpeg build lacks `libass`. Install with `brew install ffmpeg` (macOS, usually includes it) or `apt install ffmpeg libass-dev` (Linux). AgentCut will still produce videos without subtitles if the filter is missing.

**API key errors**: Make sure `.env` contains a valid `MINIMAX_API_KEY`. The server will refuse to start if the key is missing.

**Video generation timeout**: Hailuo video generation can take 2-5 minutes per shot. The pipeline polls every 10 seconds with a 5-minute timeout per shot.

**Music generation fails**: Music generation is non-blocking. If it fails, the pipeline continues and the Music card shows an amber "Skipped" state. The final video is produced without background music.

**LLM returns invalid JSON**: Director and Script agents automatically retry once with an explicit "return valid JSON" instruction if the first response fails to parse.

**Concurrent jobs**: Each job writes to its own `backend/output/job_{id}/` directory. Multiple simultaneous productions will not conflict.

## Development

The [architecture map](docs/architecture/README.md) identifies the owner of each module, state transition and production artifact. The [decision record](docs/architecture/decisions.md) explains the boundaries and compatibility choices.

Run the offline contract suite with the Python dependencies, Node.js and ffmpeg installed:

```bash
python -m unittest discover -s tests
node --test tests/frontend.test.cjs
```

The HTTP tests start a loopback server, exercise all six agents with a simulated MiniMax transport, and verify the downloaded MP4 using ffprobe. For a live TTS and video connectivity check with a configured MiniMax account, run `python backend/test_minimax.py`. That command consumes provider credits.

## Contributing

Bug reports and pull requests are welcome through [GitHub Issues](https://github.com/calderbuild/agentcut/issues). For larger changes, open an issue first so we can agree on the approach.

## Author & Citation

Built by **Calder (Lin Luo)**, an AI Agent & Evaluation Engineer.

- Website: [https://calderbuild.github.io/](https://calderbuild.github.io/)
- GitHub: [@calderbuild](https://github.com/calderbuild)
- X: [@CalderBuild](https://x.com/CalderBuild)
- LinkedIn: [Lin Luo](https://www.linkedin.com/in/lin-luo-2bb268454/)
- Email: johnrobertdestiny@gmail.com

To cite AgentCut, use GitHub's "Cite this repository" widget (`CITATION.cff`) or:

```bibtex
@software{luo_agentcut_2026,
  author = {Luo, Lin},
  title  = {AgentCut: Six-Agent AI Video Production Pipeline},
  year   = {2026},
  url    = {https://github.com/calderbuild/agentcut}
}
```

## Related Work by Calder

- [MeetSpot](https://github.com/calderbuild/MeetSpot): Multi-person fair meeting point agent combining geometric center optimization with LLM constraint parsing.
- [VibeDoc](https://github.com/calderbuild/VibeDoc): AI product manager and architecture agent turning a product idea into PRDs, system diagrams, and coding prompts.
- [WeFinance](https://github.com/calderbuild/WeFinance): Vision LLM personal finance agent for bill extraction and budget tracking.
- [MD_Audit](https://github.com/calderbuild/MD_Audit): Markdown SEO diagnostic agent pairing deterministic rules with LLM semantic review.
- [QualityAgent (IEEE IRAI 2026)](https://calderbuild.github.io/about/#research) and [Empirical AI Evaluation Writing](https://calderbuild.github.io/blog/): Research and production failure analyses on multi-agent systems.

## License

[MIT](LICENSE)


<!-- COMPLIANCE:SCOPE-AND-DISCLAIMER:START -->
## Scope, Safety Risks & Disclaimer

### Intended Scope
This project is provided free of charge as an open-source research, development, and developer-productivity tool. It is intended for controlled local, sandboxed, or human-supervised environments. It is **not** a turnkey production service and does **not** constitute legal, financial, medical, or security advice.

### Safety Risks & Known Limitations
- **Non-Deterministic AI Outputs**: Outputs generated by LLMs and agent workflows may contain hallucinations, factual errors, incomplete reasoning, or unsafe suggestions. Always verify outputs before relying on them.
- **Autonomous Execution & Prompt Injection**: Agent, MCP, CLI, and browser-automation actions may read files, invoke tools, or trigger external requests. Untrusted inputs can cause prompt injection or unintended side effects. Run in isolated sandboxes with least-privilege credentials and mandatory human-in-the-loop approval for destructive, financial, or external write actions.
- **Credentials & API Costs**: Users are solely responsible for securing their own API keys/tokens, enforcing rate limits, and monitoring third-party model/API billing.

### Open-Source Liability Disclaimer
This software is provided **"AS IS"** under its open-source license without warranty of any kind, express or implied. Any individual or organization deploying, modifying, integrating, or operating this project in commercial, public-facing, or production environments bears sole and independent responsibility for security audits, content moderation, data privacy, regulatory compliance, and operational risks. Unlawful, abusive, or unauthorized use is strictly prohibited.

---

## 功能边界、安全风险与免责声明

### 功能与适用边界
本项目为免费提供的开源研发与效率工具，适用于受控的本地测试、沙箱验证或人工监督场景。本项目**并非**开箱即用的生产级托管服务，输出内容亦不构成法律、金融、医疗或安全合规意见。

### 安全风险与已知局限
- **大模型幻觉与非确定性**：AI 模型及 Agent 工作流的输出可能包含事实错误、逻辑偏差或不可靠建议，使用前须由人工核验，切勿直接用于高风险决策。
- **自主执行与提示词注入风险**：涉及工具调用、MCP 接口、命令行或浏览器自动化的能力，可能受不可信输入诱导（Prompt Injection）产生非预期读写操作。请在隔离沙箱中以最小权限运行，并对删除、发布、支付及外部写入操作配置人工确认闸门。
- **密钥与调用费用自担**：用户须自行保管 API Key 与凭据、设置用量上限，并独立承担第三方模型及云服务的调用费用与泄露风险。

### 开源免责声明
本项目依据开源协议按**现状（AS IS）**免费提供，不附带任何明示或默示担保。任何个人或机构将本项目用于商业化、对外服务或生产部署时，须独立承担安全审计、内容合规、数据隐私、监管备案及运行风险；严禁将本项目用于任何违法违规或未经授权的用途。
<!-- COMPLIANCE:SCOPE-AND-DISCLAIMER:END -->
