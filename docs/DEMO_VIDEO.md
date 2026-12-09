# 演示视频脚本：在 GitHub 派活，服务器上的 Agent 自己干完并回传

> 目标时长 **3 分钟**（可压到 1:40）。载体：`agentd worker`。
> 叙事一句话：**我不在服务器上，我只在 GitHub 提交一个任务文件，服务器上的 Agent 自己写完、自测、推分支回来。**

---

## 0. 先讲清这条链路（你录之前自己要能 30 秒说清）

```
   你（浏览器/手机）                       服务器 101.132.88.179（2C4G, k3s）
   ─────────────────                       ─────────────────────────────────
   在 tasks/ 新建一个 .md         git push        agentd worker 每 60s 轮询
        │                                              │ git fetch
        ▼                                              ▼
   GitHub 仓库 main ──── git clone/fetch ────►  读到 tasks/*.md
                                                       │ 调 LLM 生成文件
                                                       │ pytest 自测（失败重试一次）
                                                       ▼
   GitHub 上多一条 agent/<任务id> 分支 ◄── git push ──  commit
```

**关键设计（视频里讲一句就够）**：不用 GitHub Issue API、不用 Webhook，因为这台服务器到
`github.com:443` 是不通的，只有 22 端口的 SSH 可达。**git 本身就是传输层**，发布任务和回收
结果走同一条已验证的通路，还免费得到版本历史。

---

## 1. 录制前 20 分钟：环境准备（服务器上执行）

> **2026-12-09 已完成并实测**：`/root/agentd-worker` 已克隆并 `uv sync`；`/root/demo-reset.sh`
> 可一键清场（删任务文件、删 `agent/*` 分支、清 worker 状态）。开录前只跑这一条：
>
> ```bash
> /root/demo-reset.sh
> ```
>
> 下面是小节保留的完整步骤，换机器或怀疑环境坏了再看。

```bash
# ① 拉最新代码（worker 子命令是这次新加的）
cd /root/projects/agentd
git pull --ff-only
uv sync
uv run pytest -q          # 应全绿

# ② 准备 worker 专用克隆 —— 不要用你平时改代码的那个目录
cd /root
git clone git@github.com:ComputerplayerN95/Agent-for-feishu.git agentd-worker
cd /root/agentd-worker
uv sync

# ③ 自检：显式指定工作副本，不依赖 .env 里写死路径
cd /root/projects/agentd
uv run agentd worker --once --dry-run --repo /root/agentd-worker
```

> **别把带 key 的 `.env` 复制到 `/root/agentd-worker`。** `agentd` 只读**当前工作目录**的 `.env`，
> 所以固定从 `/root/projects/agentd` 启动（那里才有完整的配置），用 `--repo` 指到工作副本。
> 这样密钥只有一份，工作副本永远是干净的克隆。

预期输出里有 `任务 0 个，待处理 0 个`（仓库里还没有任务文件）。

**录前清理（很重要，否则视频里会冒出两个任务）：**

```bash
rm -f /root/agentd-data/worker-state.json          # 清掉旧的处理记录
cd /root/agentd-worker && git fetch --prune
git branch -r | grep 'origin/agent/' && echo "↑ 有旧结果分支，先去 GitHub 删掉再录"
```

---

## 2. 分镜表

| 时间 | 画面 | 你要做的动作 | 备注 |
|---|---|---|---|
| 0:00–0:20 | 终端 + GitHub 仓库页 | 一句话开场 | 先说结论：能在 GitHub 派活 |
| 0:20–0:45 | 架构图（一张静态图或画在白板） | 讲"git 当队列、零入站" | 这张图最加分 |
| 0:45–1:20 | GitHub 网页 | `Add file → Create new file`，路径 `tasks/002-split-text-guard.md`，粘贴任务内容 → Commit | **这是"派活"那一刻** |
| 1:20–2:20 | 服务器终端 | `cd /root/agentd-worker && uv run agentd worker --once` | 全程不剪辑，让它跑 |
| 2:20–2:45 | GitHub 网页 | 切到 `agent/002-split-text-guard` 分支，看 diff 和 commit | 展示"它自己写的代码" |
| 2:45–3:00 | 终端 | 讲一条还没做的限制 | 诚实收尾，比吹牛可信 |

**任务文件内容（复制粘贴进 GitHub 网页）：**

```markdown
# 给 split_text 加空输入防护测试

参考文件：agentd/textutil.py

目标文件：新建 tests/test_split_text_guard.py

要求：
- 只写这一个文件，pytest 普通函数风格，不要 async / fixture / 参数化
- 覆盖三种输入：
  1. "" → []
  2. "0123456789" 且 limit=10 → ["0123456789"]
  3. "\n\n\n" → []
- 再加一条不变量用例："a" * 25 且 limit=10 时，每段长度 ≤ 10 且 "".join(parts) == "a" * 25
- 不要 import 用不到的东西，不要写解释性注释
```

---

## 2.5 你要敲的 git 命令（完整清单，录的时候照着回车）

分两个 tmux 窗口，左右分屏：**A 窗口 = 派活和验收**，**B 窗口 = worker 执行**。

```bash
tmux new -s demo          # 进去后 Ctrl-b % 左右分屏，两边各自 cd
```

### 开录前（不录，清场）

```bash
rm -f /root/agentd-data/worker-state.json                 # 清掉处理记录，否则任务会被当成已完成
cd /root/agentd-worker && git fetch --prune && git status --short   # 必须无输出（工作区干净）
cd /root/projects/agentd && git pull --ff-only
```

### 第 1 步：用 git 把任务传上去（A 窗口）

```bash
cd /root/projects/agentd
cat > tasks/002-split-text-guard.md <<'EOF'
# 给 split_text 加空输入防护测试

参考文件：agentd/textutil.py

目标文件：新建 tests/test_split_text_guard.py

要求：
- 只写这一个文件，pytest 普通函数风格，不要 async / fixture / 参数化
- 覆盖三种输入：
  1. "" → []
  2. "0123456789" 且 limit=10 → ["0123456789"]
  3. "\n\n\n" → []
- 再加一条不变量用例："a" * 25 且 limit=10 时，每段长度 ≤ 10 且 "".join(parts) == "a" * 25
- 不要 import 用不到的东西，不要写解释性注释
EOF

git add tasks/002-split-text-guard.md
git commit -m "task: 给 split_text 加空输入防护测试"
git push origin main
```

> 台词点：**我只 push 了一个 markdown 文件，没碰服务器**。

### 第 2 步：服务器把任务接下去（B 窗口）

```bash
cd /root/projects/agentd
uv run agentd worker --once --repo /root/agentd-worker
```

输出里会依次出现：`发现新任务 …` → `生成文件 tests/test_split_text_guard.py` → `自测通过` → `推分支 agent/002-split-text-guard`。

### 第 3 步：验收它交的活（A 窗口）

```bash
cd /root/projects/agentd
git fetch origin
git log --oneline -1 origin/agent/002-split-text-guard
git diff --stat origin/main origin/agent/002-split-text-guard
git show origin/agent/002-split-text-guard --stat
git diff origin/main origin/agent/002-split-text-guard    # 看它到底写了什么
```

### 第 4 步：合进主干，再自测一遍（最加分的一步）

```bash
git merge --no-ff origin/agent/002-split-text-guard -m "merge: agent/002 空输入防护测试"
uv run pytest -q
git push origin main
```

> 台词点：**它交的是分支不是主干，合不合由我决定**——这就是没有审批环时最便宜的"人工闸门"。

### 第 5 步（可选）：收尾

```bash
git push origin --delete agent/002-split-text-guard
```

### 从你自己的笔记本派活（想拍"远程"感的替换版）

Windows 上另开一个窗口，第 1 步换成：

```powershell
cd C:\Code\Agent
$env:GIT_SSH_COMMAND="C:/Windows/System32/OpenSSH/ssh.exe"
git pull --ff-only
# 新建 tasks/002-split-text-guard.md（内容同上）
git add tasks/002-split-text-guard.md
git commit -m "task: 给 split_text 加空输入防护测试"
git push origin main
```

然后回到服务器拍第 2 步。这样画面上是"本机 push → 服务器自己动起来"，比全程在服务器上敲更有说服力。

---

## 3. 台词（可以直接念）

**0:00 开场**

> 这个项目是一个跑在 2C4G 云服务器上的个人 Agent，没有公网端口。
> 接下来演示它怎么**在 GitHub 上派活、自己干完、把结果推回来**。

**0:20 架构**

> 链路只有三步：我在 GitHub 的 `tasks/` 目录新建一个任务文件；服务器上的 worker 每 60 秒
> `git fetch` 一次，读到新任务；它调大模型生成文件，跑一遍 pytest，通过了就推到
> `agent/<任务id>` 分支。
> 为什么不用 Issue API 或者 Webhook？因为这台机器到 GitHub 的 443 不通，只有 SSH 22 可达。
> 那就干脆让 **git 自己当队列**——发布和回收走同一条通路，还顺带有了版本历史。

**0:45 派活**

> 我现在在网页上新建一个任务文件，就写清楚要什么：给 `split_text` 补三个边界测试。
> 注意我只写了要求，**没有写任何命令**——任务文件里不能指定要执行什么，那等于一张任意执行门票。

**1:20 执行**

> 回到服务器。`agentd worker --once` 跑一轮。
> 日志里能看到：fetch 到新任务 → 调模型生成文件 → 写盘 → 跑 pytest。
> 如果测试没过，它会带上报错重试一次；还不成就把任务标记失败，不会无限烧 token。

**2:20 看结果**

> 分支已经推上去了。这是它自己写的测试文件，commit 信息里带任务 id。
> 我没有手动改过任何一行代码。

**2:45 收尾**

> 三个已知限制，说清楚比藏着好：第一，它现在没有真正的沙箱，模型生成的代码直接在这个仓库里
> 跑 pytest；第二，没有人工审批环节；第三，单实例，两个 worker 同时跑会重复处理。
> 下一步是把它挪进容器、源码只读、结果走 PR 而不是直接推分支。

---

## 4. 录制技巧

- **1080p、终端字号 ≥ 16**，深色主题；关掉所有通知（Windows 专注助手）。
- **别边想边敲**：把命令写在 `demo.sh` 里，录制时逐条回车；`clear` 分隔段落。
- 终端窗口拉宽到 120 列以上，日志一行看不完会显得很乱。
- **失败也是素材**：第一次自测没过、重试通过的那一段留着，比一路顺利可信。
- 用 OBS 或 `Win + G` 录屏；剪映去掉鼠标抖动、加字幕，1.5 倍速处理等待段。
- **先完整彩排一遍**再开录：彩排会把状态文件写成"已处理"，录前务必 `rm -f` 状态文件并删掉旧分支。

---

## 5. 五个翻车点与预案

| 翻车 | 原因 | 预案 |
|---|---|---|
| 模型写的测试跑不过 | 任务描述不够具体 | 任务文件里把"参考文件"写全；已经加了"自测失败带错误重试一次" |
| `工作区有未提交改动，拒绝运行` | 你在 `agentd-worker` 里手动改过东西 | 它是对的：`git status` 看一眼，`git checkout -- .` 还原 |
| 推分支被拒 / 冲突 | 两个 worker 同时在跑 | 只留一个；`ps aux \| grep agentd` 确认 |
| GitHub 网页打不开 | 网络抖动 | 提前打开页面；实在不行改用本地 `git` 提交任务文件，同样是"在 GitHub 发布" |
| 时间超了 | 讲太多架构 | 砍掉架构段，只留 GitHub → 终端 → GitHub 三段 |

---

## 6. 这条链路写进简历怎么说

> **Git-as-queue 的远程 Agent Worker**：在 GitHub 提交任务文件触发服务器侧 Agent 执行，
> 自动生成代码、自测、推送结果分支；全链路零入站端口（仅出站 SSH），
> 任务与结果都有 git 版本历史可审计。

面试官会追问的三个问题，正好对应三个设计决策：

1. **为什么不用 Webhook / Issue API？** → 出网限制；以及 webhook 需要入站端口或长连接，而 git 拉取天然是出站、幂等、可重放。
2. **为什么让 Agent 自己跑测试？** → 生成即验证，否则"写完就算完"会把错误推给人；失败带错误重试一次是成本与成功率的折中。
3. **怎么防止它干坏事？** → 任务文件不能指定命令、路径白名单拒绝 `.git`/`.env`/私钥、worker 用独立克隆且要求工作区干净。

---

## 7. 还没做的（诚实清单）

- **没有真沙箱**：模型生成的代码直接在有仓库写权限的进程里跑 pytest。下一步：容器内执行 + 源码只读挂载。
- **没有人工审批**：任务文件等于一段 prompt，靠 git 权限兜底。下一步：结果走 PR，合并才生效。
- **单实例**：约定 `replicas: 1`，两个实例会重复处理同一个任务。
