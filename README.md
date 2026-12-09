# agentd

通过飞书长连接远程指挥的个人 Agent。跑在 2C4G 的 k3s 单节点上，零入站端口。

## 当前状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| M0 | 骨架：Channel 抽象 / Mock 通道 / 健康检查 / pytest | ✅ 完成 |
| M1 | 飞书长连接 echo | ✅ 完成（2026-11-17 真机闭环） |
| M2 | 接 LLM、多轮上下文、长回复分片 | ✅ 完成（2026-11-17 真机验证） |
| M2.5 | GitHub 任务 worker（git 当队列） | ✅ 完成（2026-12-09），待真机实测 |
| M3 | 上 k3s | 待开始 |
| M4 | CI/CD（Actions → ACR → Argo CD） | 待开始 |

## 运行时契约（容器化按这个来）

| 项 | 约定 |
|---|---|
| Python | 3.12（uv 管理，`uv sync --frozen`） |
| 入口 | `agentd`（console script，装在 `/usr/local/bin/agentd`） |
| 启动命令 | `agentd serve`（聊天入口）/ `agentd worker`（GitHub 任务执行器） |
| 迁移命令 | `agentd migrate`（幂等，适合 initContainer） |
| 版本命令 | `agentd version` |
| 监听端口 | `8080/tcp`，**仅用于 kubelet 探针** |
| 用户 | 非 root，uid **1000** |
| 文件系统 | 只读即可，不写盘（日志走 stdout） |
| 优雅退出 | SIGTERM → 10 秒内退出，退出码 0 |
| 时区 | 容器内 UTC，不做本地时区转换 |

### 探针

- `GET /healthz` → 进程活着即 `200`
- `GET /readyz` → 长连接已建立且存储可用才 `200`，否则 `503` + JSON 原因

### 环境变量

全部走 `AGENTD_` 前缀，支持 `_FILE` 变体（k8s Secret 挂文件时用）。

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENTD_ENV` | `dev` | `dev` / `prod`；prod 下白名单为空 = 全部拒绝 |
| `AGENTD_LOG_LEVEL` | `INFO` | |
| `AGENTD_HTTP_HOST` | `0.0.0.0` | |
| `AGENTD_HTTP_PORT` | `8080` | |
| `AGENTD_FEISHU_APP_ID` | — | 飞书自建应用 |
| `AGENTD_FEISHU_APP_SECRET` | — | 或用 `AGENTD_FEISHU_APP_SECRET_FILE` |
| `AGENTD_ALLOWED_SENDERS` | 空 | 逗号分隔的 open_id 白名单 |
| `AGENTD_DB_PATH` | `data/agentd.db` | 容器里要指到可写挂载点，如 `/data/agentd.db` |
| `AGENTD_LLM_BASE_URL` | `https://api.deepseek.com/v1` | 任何 OpenAI 兼容端点 |
| `AGENTD_LLM_API_KEY` | 空 | 或用 `AGENTD_LLM_API_KEY_FILE` |
| `AGENTD_LLM_MODEL` | `deepseek-chat` | |
| `AGENTD_LLM_TIMEOUT` | `60` | 秒 |
| `AGENTD_LLM_MAX_TOKENS` | `1024` | |
| `AGENTD_LLM_HISTORY_TURNS` | `8` | 带多少轮历史进上下文 |
| `AGENTD_LLM_SYSTEM_PROMPT` | 见 `config.py` | |
| `AGENTD_WORKER_REPO` | 空 | worker 专用的 git 克隆本地路径；不配则不能跑 `agentd worker` |
| `AGENTD_WORKER_BASE_BRANCH` | `main` | 任务从哪个分支读 |
| `AGENTD_WORKER_TASKS_DIR` | `tasks` | 任务目录 |
| `AGENTD_WORKER_BRANCH_PREFIX` | `agent/` | 结果分支前缀，最终分支名 = 前缀 + 任务 id |
| `AGENTD_WORKER_TEST_CMD` | `uv run pytest -q` | 自测命令，失败会带错误重试一次 |
| `AGENTD_WORKER_POLL_SECONDS` | `60` | `run_forever` 的轮询间隔 |
| `AGENTD_WORKER_GIT_TIMEOUT` | `120` | 单条 git 命令超时 |
| `AGENTD_WORKER_STATE_FILE` | `<DB 同目录>/worker-state.json` | 记录哪些任务已处理 |
| `AGENTD_WORKER_GIT_NAME` / `_EMAIL` | `agentd-bot` / `agentd@localhost` | 提交身份（不依赖全局 git 配置） |
| `AGENTD_WORKER_LLM_MAX_TOKENS` | `2048` | 写代码比聊天需要更多输出 |

## 设计决定（附理由）

- **不开业务入站端口**：飞书长连接是出站 WebSocket，不需要公网 IP、域名、Ingress。8080 只给 kubelet，别配 Service/SLB，否则等于白白暴露一个面。
- **单镜像多角色**：同一个镜像，M3 之后靠子命令拆 `serve` / `worker`，不新建仓库、不加流水线。
- **状态外置**：进程不存状态，会话与去重记录落库。开发期允许 SQLite，集群里必须是 Postgres —— SQLite on PVC 遇到 RWO + RollingUpdate 会卡住。
- **先 ACK 后处理**：飞书要求 3 秒内响应，超时会重推。所以 `收到 → 去重 → 入队 → 立刻返回`，重活交给 worker。这也是 `event_id` 去重必须在 M1 就做的原因。
- **白名单在代码里，不靠平台配置**：飞书可用范围设"仅自己"只是第一道；代码层仍校验 open_id，非白名单直接丢弃、不回 DENY（避免被当成探活）。
- **用 git 当任务队列，而不是 GitHub Issue API**：这台机器到 `github.com:443` 不通，只有 22 端口的 SSH 可达。既然发布任务和回收结果都得走 git，就别再引入第二个传输通道——`tasks/*.md` 是队列，`agent/<id>` 分支是回执，任务和产出都有版本历史可审计，零入站端口。
- **任务文件不能指定命令**：任务里只能写"要什么"，执行什么由 `AGENTD_WORKER_TEST_CMD` 决定；模型只能写仓库内的相对路径，`.git` / `.env` / `key.txt` / `*.pem` / `id_rsa` / `.ssh` 一律拒绝。否则 prompt = 任意执行门票。
- **自测通过才推分支**：生成即验证，失败带报错重试一次，仍失败就标记并停手（不自动重试，重跑要人删状态记录）。

## 演示

`docs/DEMO_VIDEO.md`：3 分钟演示"在 GitHub 派活 → 服务器 Agent 干完 → 推分支回来"的分镜、台词、录前准备与翻车预案。

## 本地开发

```bash
uv sync
uv run agentd serve          # mock 通道，不需要飞书凭证
uv run pytest
uv run ruff check .

# GitHub 任务 worker（需要 AGENTD_WORKER_REPO 指向一个干净克隆）
uv run agentd worker --once --dry-run   # 只生成、不提交，跑完还原工作区
uv run agentd worker --once             # 真跑：生成 → 自测 → 推 agent/<id> 分支
```
