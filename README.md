# InsightC OJ CLI <img src="pics\logo.png" height="40" style="vertical-align: middle;">   



## 写在前面

「知微-Insight-C」（版权所有 © 2007–2026 虔铭财）

这款在线判题器的命令行对接工具。

写正事之前先夹带点私货：我爱 ymc，我爱 lzy~ 也由衷佩服 y 老师的前端水准，尤其是那个调试演示器，丝滑程度绝对排得进我编程生涯用过的最佳工具前列。

所以这个 CLI 版本，是希望即便身处纯命令行环境（比如折腾云服务器、配置交换机的间隙），大家也能随时随地践行写程序的伟大使命——毕竟，强者从不抱怨 Vim 没有代码高亮，对吧~

不过，additionaly. 我们特意为它封装了完整的 JSON 输出模式，这意味着它既可以方便人眼直读，也随时准备好被其他“擅长理解长上下文的伙伴”直接消费。至于能用这个特性整出什么新活，语文老师说过要给读者留白，剩下的就交给各位自由发挥了。

折腾归折腾，不过嘛：希望大家把它用在正道上。编程路上没有哪款工具能替代你自己的探索与思考，真正沉淀下来的知识才是谁也拿不走的财富。

加油各位！学长衷心祝愿咱们 CS 专业的所有人学业有成，早日成为一名优秀的程序员。

## 效果展示

<div style="display: flex; justify-content: center; gap: 12px; text-align: center;">
  <figure style="width: 45%; margin: 0;">
    <img title="complete" src="pics\result1.png">
    <figcaption style="color: #666; font-size: 14px;">AI纠错提交</figcaption>
  </figure>
  <figure style="width: 45%; margin: 0;">
    <img title="due_time" src="pics\result2.png">
    <figcaption style="color: #666; font-size: 14px;">拉取截止日期</figcaption>
  </figure>
  
</div>
<div style="display: flex; justify-content: center; gap: 12px; text-align: center;">
  <figure style="width: 45%; margin: 0;">
    <img title="complete" src="pics\problem.png">
    <figcaption style="color: #666; font-size: 14px;">命令行拉取题目</figcaption>
  </figure>
  <figure style="width: 45%; margin: 0;">
    <img title="due_time" src="pics\tasks.png">
    <figcaption style="color: #666; font-size: 14px;">命令行拉取截止日期</figcaption>
  </figure>
  
</div>

## 正式功能说明
面向温州大学「知微 · InsightC」OJ 系统的无头命令行工具，基于 Python 3 标准库实现（**零第三方依赖**），封装了**查课程、查题集、拉取题面、提交代码、轮询评测结果**以及**机器可读的 `--json` 输出**。

---

### 核心特性

- **零依赖**：仅使用 Python 3 标准库，跨平台运行 `python oj_cli.py`（Unix 下也可直接 `./oj_cli.py`）。
- **双传输模式**：
  - `bsk` 模式（推荐校外/WebVPN 场景）：通过本地 `bsk`（`browser-skill`）在已登录浏览器上下文中发起同源请求，自动继承 WebVPN `HttpOnly` Cookie 与 `localStorage` JWT，无需手动抓 Cookie，会话空闲超时自动重开；当连接了多个浏览器（如同时打开 Chrome 与 Edge）且未指定 `--bsk-browser` 时，会提示调用方先选择目标浏览器。
  - `direct` 模式（推荐校内直连或无浏览器环境）：纯 HTTP 直连，自动携带 `Authorization: Bearer <accessToken>`，遇到 `401` 自动调用 `/api/users/token/refresh/` 刷新并重试。
- **自动处理提交细节**：
  - 自动生成 32 位十六进制 `Idempotency-Key` 防重复提交。
  - 课程题自动获取、缓存并轮转 `submit_token`。
  - 默认提交后自动轮询 `GET /api/submissions/{id}/` 直到评测结束（也支持 `--no-wait` 异步返回）。
- **AI 友好**：所有命令均支持全局 `--json` 标志，成功返回 `{"ok": true, "data": ...}`，失败返回 `{"ok": false, "error": {...}}` 并以非零退出码退出。

---

## 环境要求

- Python 3.8+
- 若使用 `bsk` 传输模式：
  - 已安装 `bsk` 且浏览器插件已连接并登录 WebVPN + OJ。
  - 需要确保 `bsk` 守护进程已启动（可通过 `bsk status --json` 和 `bsk browsers --json` 检查）。
  - **Agent 沙盒 / Windows 受限环境说明**：在独立宿主机终端中可直接运行 `bsk daemon start` 且无目录隔离；但在 Agent 客户端中默认存在两层限制——① 文件/IPC 沙盒会拦截工作区外的 `~/.bsk/daemon.json` 与本地命名管道（报 `Access is denied`，需放行 `~/.bsk` 或在沙盒外运行）；② Windows Job Object 禁止子进程脱离后台常驻（报 `does not allow breakaway`，需由 Agent 以持久后台任务运行 `bsk daemon start --foreground`，或提前在宿主机独立终端启动 `bsk daemon start`）。

---

## 快速开始

### 方式一：通过 `bsk` 使用（校外 WebVPN 最省事）

只需将默认传输模式设为 `bsk`（持久化到与 `oj_cli.py` 同目录下的 `session.json`）：

```bash
python oj_cli.py auth config --set-transport bsk --set-bsk-scope oj
# 若同时连接了多个浏览器（如 Chrome 和 Edge），可指定默认浏览器：
# python oj_cli.py auth config --set-bsk-browser chrome
python oj_cli.py auth whoami
```

之后所有命令默认走 `bsk`，无需每次传 `--transport bsk`。

### 方式二：纯 HTTP 直连（校内网或手动携带 Cookie）

**校内直连内网地址（无需 WebVPN Cookie）：**

```bash
python oj_cli.py auth config --set-transport direct --set-base-url http://10.14.10.45
python oj_cli.py auth login --username <学号>
```

**校外直连 WebVPN（需手动提供浏览器中的 WebVPN Cookie）：**

```bash
python oj_cli.py auth config \
  --set-transport direct \
  --set-base-url https://10-14-10-45.webvpn.wzu.edu.cn \
  --set-cookie "wengine_vpn_ticketwebvpn_wzu_edu_cn=..."
python oj_cli.py auth login --username <学号>
```

也可以把 `bsk` 浏览器里当前的 JWT 同步到本地 `session.json`（仅同步 `localStorage` 中的 `accessToken`/`refreshToken` 与 `origin`，**不包含** `HttpOnly` WebVPN Cookie；因此校外环境使用 `direct` 仍需搭配 `--cookie`）：

```bash
python oj_cli.py auth sync-bsk
```

---

## 常用命令参考

### 1. 认证与状态

```bash
# 查看本地配置、Token 剩余有效期和 submit_token 缓存数
python oj_cli.py auth status

# 查看当前登录用户信息
python oj_cli.py auth whoami

# 手动刷新 accessToken（direct 模式）
python oj_cli.py auth refresh

# 查看系统支持的编程语言 slug
python oj_cli.py languages
```

### 2. 查课程、题集与题目

```bash
# 列出已选课程（默认 --scope selected --page 1 --page-size 50，按 -start_at 排序）
python oj_cli.py courses

# 列出课程下的题集（单页分页返回；若有下一页可通过 data.next 与 --page 获取）
python oj_cli.py problem-sets --course 138
python oj_cli.py problem-sets --course 138 --category assignment

# 列出题集中的题目（注意：后续均使用 problem_id）
python oj_cli.py problems --course 138 --problem-set 4742

# 查看单个题集的双截止时间（stats_deadline / end_at）、折算方式与提交策略
python oj_cli.py problem-set --course 138 --problem-set 4742

# 批量查看某课程所有可见题集的双截止时间（自动翻页拉全量，加 --with-scheme 同时拉取折算方式与及格线）
python oj_cli.py deadlines --course 138
python oj_cli.py deadlines --course 138 --category assignment --with-scheme

# 获取单题完整题面、样例、时空限制、预设代码（同时自动缓存 submit_token）
python oj_cli.py problem --course 138 --problem-set 4742 --problem 6969

# 获取公共题库题目（非课程题）
python oj_cli.py problem --problem 6969
```

### 3. 成绩总览与个人排名（总评、AC 率、按时率、全课程/班内位次）

```bash
# 查看自己在课程成员排行榜中的个人位次与统计（仅返回 my_summary，不输出整张主排行榜）
python oj_cli.py rank --course 138
python oj_cli.py --json rank --course 138

# 查看自己在某课程下的成绩总览（自动关联每个题集名称与 stats_deadline）
python oj_cli.py score --course 138 --mine

# 以 JSON 输出完整成绩表（适合脚本或 AI 分析哪些作业拉低了等级）
python oj_cli.py --json score --course 138 --mine
```

### 4. 提交代码与轮询评测结果

支持 `--file`（文件）、`--code`（行内字符串）或 `--stdin`（标准输入）三种方式传入代码：

```bash
# 提交课程作业并自动等待最终评测结果
python oj_cli.py submit \
  --course 138 \
  --problem-set 4742 \
  --problem 6969 \
  --lang c++17 \
  --file solution.cpp

# 仅入队不等待，立即返回 submission id
python oj_cli.py submit \
  --course 138 \
  --problem-set 4742 \
  --problem 6969 \
  --lang python3 \
  --file solution.py \
  --no-wait

# 从 stdin 提交并输出 JSON 结果
cat solution.cpp | python oj_cli.py --json submit \
  --course 138 \
  --problem-set 4742 \
  --problem 6969 \
  --lang c++17 \
  --stdin
```

### 5. 查询提交记录

```bash
# 查询单条提交详情
python oj_cli.py submission 6596556

# 轮询单条提交直到评测完成
python oj_cli.py submission 6596556 --wait

# 列出某课程/题集下的最近提交
python oj_cli.py submissions --course 138 --problem-set 4742 --page-size 10
```

---

## 全局参数与环境变量

优先级：命令行参数 > 环境变量 > `session.json` > 内置默认值。

| 参数 | 环境变量 | 说明 |
| --- | --- | --- |
| `--json` | - | 以 JSON 格式输出（`{"ok": true, "data": ...}`） |
| `--transport` | `OJ_TRANSPORT` | `direct` 或 `bsk` |
| `--base-url` | `OJ_BASE_URL` | 默认 `https://10-14-10-45.webvpn.wzu.edu.cn` |
| `--bsk-scope` | `OJ_BSK_SCOPE` | `bsk` 会话隔离 scope，默认 `oj` |
| `--bsk-browser` | `OJ_BSK_BROWSER` | 指定 `bsk` 目标浏览器 `instance_id`、`label` 或 `browser_name`（如 `chrome`、`edge`） |
| `--cookie` | `OJ_COOKIE` | `direct` 模式使用的 WebVPN Cookie |
| `--session-file` | `OJ_SESSION_FILE` | 默认 `<工具目录>/session.json`（与 `oj_cli.py` 同目录，已加入 `.gitignore`） |

---

## 常见问题

1. **`webvpn_auth_required` 错误**：服务端返回了 HTML 登录页而不是 JSON。校外环境请切换到 `--transport bsk`，或更新 `--cookie`；校内环境可将 `--base-url` 改为内网 IP。
2. **多浏览器或 `bsk` 守护进程异常（`bsk_multiple_browsers` / `bsk_daemon_unavailable`）**：若本机同时连着 Chrome 和 Edge，`oj_cli.py` 在新建 `bsk` 会话时会返回 `bsk_multiple_browsers` 并列出候选实例，可通过 `--bsk-browser` 或 `auth config --set-bsk-browser` 指定（已打开且未过期的同 scope 会话会直接复用）；若报 `bsk_daemon_unavailable`，通常是因为 Agent 沙盒拦截了 `~/.bsk/daemon.json` 与 IPC 管道（`Access is denied`，需放行或在沙盒外运行），或 Windows Job Object 禁止后台脱离（`does not allow breakaway`，需以持久后台任务运行 `bsk daemon start --foreground`，或在不受上述限制的独立终端先运行 `bsk daemon start`）。
3. **提交时提示题目不存在（404）**：检查是否误用了 `problems` 列表中的关联记录 `id` 而不是 `problem_id`。
4. **函数模式题目（`mode: "function"`）**：部分题目只要求提交指定函数实现（无需写 `main` 函数），请以 `problem` 接口返回的 `mode` 与 `preset_code` 为准。
5. **浏览器 2 小时无操作自动登出**：OJ 前端有 `ojLastActivityAt`（2 小时）空闲自动清理 `localStorage` 的逻辑。若 `bsk` 模式隔很久后报 `auth_required`，在浏览器中重新登录一次 OJ 即可；`direct` 模式的 `refreshToken` 则在 24 小时内有效。
6. **`deadlines` 与 `score` 的时区格式差异**：`oj_cli.py` 原样透传后端返回的 ISO-8601 时间字符串。后端 `/problem-sets/`（`deadlines`、`problem-sets`、`problem-set`）返回 `+08:00`（如 `2026-12-12T00:00:00+08:00`），而 `/score/`（`score`）与 `/courses/` 返回 UTC `+00:00`（如 `2026-12-11T16:00:00+00:00`，两者为同一时刻），程序对比时间时请按带时区的 ISO-8601 解析。
7. **诚信检测说明**：平台包含 `/api/integrity/` 检测模块，部分课程可能会统计输入行为或查重，请合规使用本工具。
